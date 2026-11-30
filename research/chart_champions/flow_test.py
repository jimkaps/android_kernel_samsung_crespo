"""Does order-flow data add edge? BTC only (free taker-buy volume + funding from Binance).
Pre-registered tests (all reported):
 A. Daily taker delta -> next-day return (standalone, quintiles + extremes)
 B. 'Trapped traders' filter on Monday deviation: short a high-deviation only if that day's delta > 0
    (buyers trapped), long a low-deviation only if delta < 0.
 C. Funding extremes (top/bottom 10%, trailing-1y percentile) -> contrarian next-3-day return
 D. POC trade filter: only take naked-POC trades where the last day's delta points toward the POC
"""
import glob, sys, numpy as np, pandas as pd
sys.argv = [sys.argv[0], sys.argv[1]]
S = sys.argv[1]
import importlib.util
spec = importlib.util.spec_from_file_location("cc", f"{S}/cc_test.py"); cc = importlib.util.module_from_spec(spec); spec.loader.exec_module(cc)
rng = np.random.default_rng(11)

# taker buy volume per hour (col 9)
fr = []
for f in sorted(glob.glob(f"{S}/btc/*.csv")):
    x = pd.read_csv(f, header=None, usecols=[0, 5, 9]); x.columns = ["t", "v", "tb"]
    x.index = pd.to_datetime(x.t, unit="us" if x.t.iloc[0] > 1e14 else "ms", utc=True); fr.append(x)
h = pd.concat(fr).sort_index()
g = h.groupby(h.index.date)
delta = ((2 * g.tb.sum() - g.v.sum()) / g.v.sum()); delta.index = pd.to_datetime(delta.index)
d = cc.bd.copy(); d["delta"] = delta; d["ret1"] = d.c.shift(-1) / d.c - 1; d["ret3"] = d.c.shift(-3) / d.c - 1
C = cc.COST["BTC"]

def boot_ci(x, n=2000):
    x = np.asarray(x); b = [rng.choice(x, len(x)).mean() for _ in range(n)]
    return np.percentile(b, 2.5), np.percentile(b, 97.5)

print("=== A. Daily taker delta -> next-day BTC return (2018–2026) ===")
dd = d.dropna(subset=["delta", "ret1"])
dd["q"] = pd.qcut(dd.delta, 5, labels=["Q1 most selling", "Q2", "Q3", "Q4", "Q5 most buying"])
for q, x in dd.groupby("q", observed=True).ret1: print(f"  {q:16} n={len(x):4} next day avg {x.mean():+.3%}  up {(x>0).mean():.1%}")
print(f"  all days avg {dd.ret1.mean():+.3%}   rank corr {dd.delta.rank().corr(dd.ret1.rank()):+.3f}")
half = len(dd)//2
for lab, part in [("first half", dd.iloc[:half]), ("second half", dd.iloc[half:])]:
    print(f"  {lab}: rank corr {part.delta.rank().corr(part.ret1.rank()):+.3f}")

print("\n=== B. Monday deviation + 'trapped traders' delta filter ===")
t = cc.week_trades(cc.bd, None); t["delta"] = d.delta.reindex(t.date).values; t["net"] = t.ret - C
keep = ((t.side < 0) & (t.delta > 0)) | ((t.side > 0) & (t.delta < 0))
for lab, x in [("all deviation trades", t.net), ("trapped (delta against trade dir. of breakout)", t.net[keep]), ("the rest", t.net[~keep])]:
    lo, hi = boot_ci(x); print(f"  {lab:48} n={len(x):3} win {(x>0).mean():.1%} avg {x.mean():+.3%}  (95% CI {lo:+.2%} to {hi:+.2%})")

print("\n=== C. Funding extremes -> contrarian next 3 days ===")
ff = pd.concat(pd.read_csv(f) for f in sorted(glob.glob(f"{S}/fund/*.csv")))
ff.index = pd.to_datetime(ff.calc_time, unit="ms", utc=True)
fd = ff.last_funding_rate.groupby(ff.index.date).mean(); fd.index = pd.to_datetime(fd.index)
d["fund"] = fd
pct = d.fund.rolling(365, min_periods=180).apply(lambda w: (w[:-1] < w[-1]).mean(), raw=True)
d["fpct"] = pct
x = d.dropna(subset=["fpct", "ret3"])
hiF, loF, mid = x.ret3[x.fpct >= .9], x.ret3[x.fpct <= .1], x.ret3[(x.fpct > .1) & (x.fpct < .9)]
for lab, y in [("funding top 10% (crowded longs) -> next 3d", hiF), ("funding bottom 10% (crowded shorts) -> next 3d", loF), ("everything else", mid)]:
    lo, hi = boot_ci(y); print(f"  {lab:48} n={len(y):4} avg {y.mean():+.3%} up {(y>0).mean():.1%}  (95% CI {lo:+.2%} to {hi:+.2%})")
print("  (overlapping 3-day windows: CIs are optimistic)")

print("\n=== D. Naked-POC trades with delta filter ===")
import contextlib, io
with contextlib.redirect_stdout(io.StringIO()):
    hits, pt, mirror = cc.poc_test("BTC", cc.bd, cc.daily_poc(cc.bh))
pt["delta"] = d.delta.reindex(pt.date).values
agree = np.sign(pt.delta) == pt.side
for lab, y in [("all POC trades", pt.ret), ("delta points toward POC", pt.ret[agree]), ("delta points away", pt.ret[~agree])]:
    lo, hi = boot_ci(y); print(f"  {lab:28} n={len(y):3} win {(y>0).mean():.1%} avg {y.mean():+.3%}  (95% CI {lo:+.2%} to {hi:+.2%})")
