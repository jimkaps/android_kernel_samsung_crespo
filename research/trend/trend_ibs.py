"""Trend-following as a second system alongside IBS.  Rules fixed before running (standard textbook versions).

IBS sleeve : current rule on QQQ, £2,000 per trade, Trading 212 CFD costs (same model as ibs_v2/improve2.py).
Trend sleeve (£2,000 notional, checked at each month end, trade next close):
  T1 QQQ 10-month SMA     : hold QQQ if month-end close > 10-month average, else cash
  T2 Dual momentum        : hold whichever of QQQ / TLT / GLD has the best 12-month return, if > 0, else cash
  T3 Diversified TSMOM    : 1/3 each in QQQ, TLT, GLD, each only while its own 12-month return > 0
Benchmarks: buy & hold QQQ; buy & hold 1/3 each QQQ/TLT/GLD.
Two cost models for the trend sleeve:
  ISA/Invest : 0.15% FX + 0.02% spread per side on turnover (UCITS equivalents: EQQQ, IDTL, SGLN)
  CFD        : 0.02% spread per side + overnight financing 6.5%/yr on the held notional
Split: TRAIN 2006-2014 | TEST 2015-2026.  Score = £/yr per £1,000 of worst drawdown.
Usage: python3 trend_ibs.py etfs.pkl   (etfs.pkl = dict of Yahoo daily OHLC + Adj for QQQ, SPY, TLT, IEF, GLD)
"""
import sys, numpy as np, pandas as pd
E = 2000.0
D = pd.read_pickle(sys.argv[1])
START, MID, END = "2006-01-01", "2015-01-01", "2026-11-28"

# ---------- IBS sleeve (copied cost model from ibs_v2/improve2.py) ----------
RT, FIN, FX = 0.0002, 0.065 / 365, 0.005
def ibs_daily(d):
    d = d[d.High > d.Low].copy(); d["ibs"] = (d.Close - d.Low) / (d.High - d.Low); d["ibs1"] = d.ibs.shift(1)
    ch = d.Close.diff(); up = ch.clip(lower=0).ewm(alpha=.5).mean(); dn = (-ch.clip(upper=0)).ewm(alpha=.5).mean()
    d["rsi2"] = 100 - 100 / (1 + up / dn)
    sig = ((((d.ibs < .3) & (d.ibs1 < .3)) | (d.ibs < .1) | (d.rsi2 < 10)) & (d.index.dayofweek != 4)).values
    C = d.Close.values; idx = d.index; pnl = pd.Series(0.0, index=idx); held = pd.Series(0.0, index=idx); i = 0; n = len(d)
    while i < n - 1:
        if not sig[i]: i += 1; continue
        j = i + 1
        while j < n - 1 and sig[j]: j += 1
        r = C[j] / C[i] - 1; nights = (idx[j] - idx[i]).days
        pnl.iloc[j] += r * E - abs(r * E) * FX - E * RT - E * FIN * nights
        held.iloc[i + 1:j + 1] = 1; i = j + 1
    return pnl, held

# ---------- trend sleeve ----------
px = pd.DataFrame({k: D[k].Adj for k in ["QQQ", "TLT", "GLD"]}).dropna()
ret = px.pct_change().fillna(0)
me = px.groupby(px.index.to_period("M")).tail(1).index          # month-end dates
def weights(kind):
    m = px.loc[me]; w = pd.DataFrame(0.0, index=me, columns=px.columns)
    mom = m / m.shift(12) - 1; sma = m.rolling(10).mean()
    for t in me:
        if kind == "T1": w.loc[t, "QQQ"] = float(m.loc[t, "QQQ"] > sma.loc[t, "QQQ"])
        elif kind == "T2":
            r = mom.loc[t]
            if r.notna().all() and r.max() > 0: w.loc[t, r.idxmax()] = 1.0
        elif kind == "T3": w.loc[t] = (mom.loc[t] > 0).astype(float) / 3
        elif kind == "BH_QQQ": w.loc[t, "QQQ"] = 1.0
        elif kind == "BH_3": w.loc[t] = 1 / 3
    # decided at month-end close, traded at the NEXT close -> effective from day after next
    wd = w.reindex(px.index).ffill().shift(2).fillna(0)
    return wd
def sleeve(kind, cost):
    w = weights(kind)
    gross = (w * ret).sum(axis=1) * E
    turn = w.diff().abs().sum(axis=1).fillna(0) * E
    if cost == "ISA": c = turn * (0.0015 + 0.0002)
    else:
        days = pd.Series(px.index, index=px.index).diff().dt.days.fillna(1)
        c = turn * 0.0002 + w.sum(axis=1) * E * 0.065 / 365 * days
    return gross - c, w

def stats(p, a, b):
    p = p[(p.index >= a) & (p.index < b)]; yrs = (pd.Timestamp(b) - pd.Timestamp(a)).days / 365.25
    eq = p.cumsum(); dd = (eq - eq.cummax()).min(); py = p.sum() / yrs
    return py, dd, (py / -dd * 1000 if dd < 0 else np.nan)

ibs_p, ibs_held = ibs_daily(D["QQQ"])
ibs_p = ibs_p.reindex(px.index).fillna(0)
rows = []
def add(name, p):
    a = stats(p, START, MID); b = stats(p, MID, END)
    rows.append((name, *a, *b))
add("IBS alone (current rule)", ibs_p)
sleeves = {}
for cost in ["ISA", "CFD"]:
    for k, lab in [("T1", "QQQ 10-month SMA"), ("T2", "Dual momentum QQQ/TLT/GLD"), ("T3", "Diversified TSMOM 1/3 each"),
                   ("BH_QQQ", "Buy & hold QQQ"), ("BH_3", "Buy & hold 1/3 QQQ/TLT/GLD")]:
        p, w = sleeves.setdefault((k, cost), sleeve(k, cost))
        add(f"[{cost}] {lab} alone", p)
        add(f"[{cost}] IBS + {lab}", ibs_p + p)
t = pd.DataFrame(rows, columns=["system", "£/yr train", "worst DD train", "score train", "£/yr test", "worst DD test", "score test"])
pd.set_option("display.width", 220)
print("£2,000 IBS per trade + £2,000 trend notional.  TRAIN 2006-2014 | TEST 2015-Nov 2026.  score = £/yr per £1,000 worst drawdown\n")
print(t.round(0).to_string(index=False))

# correlation + crisis behaviour (ISA versions)
print("\nCorrelation of monthly P&L with IBS (2006-2026):")
mi = ibs_p.resample("ME").sum()
for k in ["T1", "T2", "T3", "BH_QQQ", "BH_3"]:
    print(f"  {k:7} {sleeves[(k, 'ISA')][0].resample('ME').sum().corr(mi):+.2f}")
print("\nP&L in crisis windows (£, ISA costs):")
win = {"2008 crash (Sep08-Mar09)": ("2008-09-01", "2009-03-31"), "2011 Aug sell-off": ("2011-07-20", "2011-10-10"),
       "2018 Q4": ("2018-10-01", "2018-12-31"), "2020 Covid (Feb-Mar)": ("2020-02-19", "2020-03-31"),
       "2022 bear (Jan-Oct)": ("2022-01-01", "2022-10-31"), "2025 tariff drop (Feb-Apr)": ("2025-02-19", "2025-04-30")}
hdr = f"  {'window':28}{'IBS':>8}" + "".join(f"{k:>9}" for k in ["T1", "T2", "T3", "BH_QQQ"]); print(hdr)
for nm, (a, b) in win.items():
    s = f"  {nm:28}{ibs_p[a:b].sum():8.0f}"
    for k in ["T1", "T2", "T3", "BH_QQQ"]: s += f"{sleeves[(k, 'ISA')][0][a:b].sum():9.0f}"
    print(s)
print("\nTime in market / trades per year (trend sleeves):")
for k in ["T1", "T2", "T3"]:
    w = sleeves[(k, "ISA")][1]; ch = (w.diff().abs().sum(axis=1) > 1e-9).sum() / ((w.index[-1] - w.index[0]).days / 365.25)
    print(f"  {k}: invested {w.sum(axis=1).mean():.0%} of the time on average, {ch:.1f} position changes/yr")
print(f"\nIBS overlap: IBS holds QQQ on {ibs_held.mean():.0%} of days")
