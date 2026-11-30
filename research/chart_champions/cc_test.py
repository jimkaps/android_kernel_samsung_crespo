"""Backtests of two 'Chart Champions'-style ideas, with rules fixed BEFORE looking at results.

1. Monday range deviation: a later day in the week pokes outside Monday's range and closes back
   inside -> fade it. Target = Monday midpoint, stop = the deviation extreme, exit at week end.
2. Naked POC magnet: (a) are untouched daily points-of-control revisited more often than a control
   level at the same distance on the other side of price? (b) trade toward the nearest naked POC
   with a 1:1 stop, vs the same trade toward the mirror level.
Luck benchmark: identical trade geometry placed on random days (Monday test) / mirror levels (POC).
"""
import glob, numpy as np, pandas as pd, sys
rng = np.random.default_rng(7)
S = sys.argv[1]

# ---------- data ----------
def btc_hourly():
    fr = []
    for f in sorted(glob.glob(f"{S}/btc/*.csv")):
        x = pd.read_csv(f, header=None, usecols=[0, 1, 2, 3, 4, 5])
        x.columns = ["t", "o", "h", "l", "c", "v"]
        unit = "us" if x.t.iloc[0] > 1e14 else "ms"
        x.index = pd.to_datetime(x.t, unit=unit, utc=True); fr.append(x.drop(columns="t"))
    return pd.concat(fr).sort_index()

def to_daily(h):
    g = h.groupby(h.index.date)
    d = pd.DataFrame({"o": g.o.first(), "h": g.h.max(), "l": g.l.min(), "c": g.c.last(), "v": g.v.sum()})
    d.index = pd.to_datetime(d.index); return d

bh = btc_hourly(); bd = to_daily(bh)
qd = pd.read_pickle(f"{S}/qqq_d.pkl"); qd.index = pd.to_datetime(qd.index.date)
qh = pd.read_pickle(f"{S}/qqq_h.pkl")
COST = {"BTC": 0.0010, "QQQ": 0.0002}   # round-trip

# ---------- 1. Monday range deviation (daily bars; stop assumed first if both hit same day) ----------
def week_trades(d, lastday, entry_days=None):
    """entry_days: optional set of dates to force entries at (random benchmark uses geometry list instead)."""
    out = []
    d = d.copy(); d["wk"] = d.index.to_period("W-SUN")
    for wk, w in d.groupby("wk"):
        if w.index[0].weekday() != 0 or len(w) < 3: continue
        mh, ml = w.h.iloc[0], w.l.iloc[0]; mid = (mh + ml) / 2
        if mh <= ml: continue
        rest = w.iloc[1:]
        for i in range(len(rest) - 1):              # need at least one day after entry
            r = rest.iloc[i]
            side = 0
            if r.h > mh and ml < r.c < mh: side, stop = -1, r.h
            elif r.l < ml and ml < r.c < mh: side, stop = 1, r.l
            if not side: continue
            entry = r.c; tgt = mid
            if (tgt - entry) * side <= 0: break       # already past target
            res = None
            for j in range(i + 1, len(rest)):
                b = rest.iloc[j]
                hit_stop = b.h >= stop if side < 0 else b.l <= stop
                hit_tgt = b.l <= tgt if side < 0 else b.h >= tgt
                if hit_stop: res = stop; break
                if hit_tgt: res = tgt; break
            if res is None: res = rest.c.iloc[-1]
            out.append(dict(date=rest.index[i], side=side, ret=side * (res / entry - 1),
                            stop_pct=abs(stop / entry - 1), tgt_pct=abs(tgt / entry - 1),
                            days_left=len(rest) - 1 - i, dow=rest.index[i].weekday()))
            break                                     # first signal of the week only
    return pd.DataFrame(out)

def geometry_on(d, date_idx, side, stop_pct, tgt_pct, days_left):
    """Apply the same stop/target % and max holding to an entry at close of d.iloc[date_idx]."""
    e = d.c.iloc[date_idx]
    stop = e * (1 + stop_pct) if side < 0 else e * (1 - stop_pct)
    tgt = e * (1 - tgt_pct) if side < 0 else e * (1 + tgt_pct)
    last = min(date_idx + days_left, len(d) - 1)
    for j in range(date_idx + 1, last + 1):
        b = d.iloc[j]
        if (b.h >= stop) if side < 0 else (b.l <= stop): return side * (stop / e - 1)
        if (b.l <= tgt) if side < 0 else (b.h >= tgt): return side * (tgt / e - 1)
    return side * (d.c.iloc[last] / e - 1)

def monday_test(name, d):
    t = week_trades(d, None)
    c = COST[name]; net = t.ret - c
    print(f"\n=== 1. Monday range deviation — {name} ({t.date.min():%Y}–{t.date.max():%Y}) ===")
    print(f"trades {len(t)}  ({(t.side>0).sum()} long / {(t.side<0).sum()} short)   win rate {(net>0).mean():.1%}")
    print(f"avg net per trade {net.mean():+.3%}   total (simple sum) {net.sum():+.1%}   "
          f"avg stop dist {t.stop_pct.mean():.2%}  avg target dist {t.tgt_pct.mean():.2%}")
    half = len(t) // 2
    print(f"first half avg {net.iloc[:half].mean():+.3%}   second half avg {net.iloc[half:].mean():+.3%}")
    for s, lab in [(1, "longs"), (-1, "shorts")]:
        x = net[t.side == s]; print(f"  {lab:6}: n={len(x)} avg {x.mean():+.3%} win {(x>0).mean():.1%}")
    # luck benchmark: same side, stop%, target%, holding cap — on a random day in the sample
    sims = []
    valid = np.arange(5, len(d) - 6)
    for _ in range(300):
        rs = [geometry_on(d, rng.choice(valid), r.side, r.stop_pct, r.tgt_pct, r.days_left) for r in t.itertuples()]
        sims.append(np.mean(rs) - c)
    sims = np.array(sims)
    p = (sims >= net.mean()).mean()
    print(f"luck benchmark (same trades on random days, 300 runs): avg {sims.mean():+.3%}, "
          f"95th pct {np.percentile(sims,95):+.3%}  -> strategy beats {100*(1-p):.0f}% of random runs (p={p:.2f})")
    return t, net, sims

# ---------- 2. Naked POC ----------
def daily_poc(h, session_filter=None):
    """POC per day from hourly bars: spread each bar's volume evenly over its high-low range in 0.1% bins."""
    pocs = {}
    for day, g in h.groupby(h.index.date):
        if session_filter is not None: g = session_filter(g)
        if len(g) < 4: continue
        ref = g.c.iloc[0]; step = ref * 0.001
        lo = np.floor(g.l.min() / step); hi = np.ceil(g.h.max() / step)
        bins = np.zeros(int(hi - lo) + 1)
        for r in g.itertuples():
            a = int(np.floor(r.l / step) - lo); b = int(np.ceil(r.h / step) - lo)
            bins[a:b + 1] += r.v / (b - a + 1)
        pocs[pd.Timestamp(day)] = (lo + bins.argmax() + 0.5) * step
    return pd.Series(pocs)

def poc_test(name, d, pocs, lookback=20, horizons=(5, 10, 20)):
    d = d.loc[pocs.index.min():].copy(); pocs = pocs.reindex(d.index).dropna()
    idx = {t: i for i, t in enumerate(d.index)}
    H, L, C = d.h.values, d.l.values, d.c.values
    tr = np.maximum(H[1:] - L[1:], np.maximum(abs(H[1:] - C[:-1]), abs(L[1:] - C[:-1])))
    atr = pd.Series(np.r_[np.nan, tr]).rolling(14).mean().values
    c = COST[name]
    # (a) magnet test: at each day close, every naked POC (from last `lookback` days) vs its mirror level
    hits = {k: [0, 0, 0] for k in horizons}   # poc hits, mirror hits, count
    trades, mirror = [], []
    busy_until = -1
    for t in range(15, len(d) - max(horizons) - 1):
        naked = []
        for s in range(max(0, t - lookback), t):
            p = pocs.get(d.index[s]);
            if p is None or np.isnan(p): continue
            if ((L[s + 1:t + 1] <= p) & (H[s + 1:t + 1] >= p)).any(): continue   # already revisited
            naked.append(p)
        for p in naked:
            m = 2 * C[t] - p                          # same distance, other side of price
            for k in horizons:
                hp = ((L[t + 1:t + 1 + k] <= p) & (H[t + 1:t + 1 + k] >= p)).any()
                hm = ((L[t + 1:t + 1 + k] <= m) & (H[t + 1:t + 1 + k] >= m)).any()
                hits[k][0] += hp; hits[k][1] += hm; hits[k][2] += 1
        # (b) trade: nearest naked POC between 0.5 and 3 ATR away; 1:1 stop; exit after 10 days
        if t <= busy_until or np.isnan(atr[t]): continue
        cand = [p for p in naked if 0.5 * atr[t] <= abs(p - C[t]) <= 3 * atr[t]]
        if not cand: continue
        p = min(cand, key=lambda x: abs(x - C[t]))
        def run(level):
            side = 1 if level > C[t] else -1; dist = abs(level - C[t]); stop = C[t] - side * dist
            for j in range(t + 1, min(t + 11, len(d))):
                if (L[j] <= stop) if side > 0 else (H[j] >= stop): return side * (stop / C[t] - 1), j
                if (H[j] >= level) if side > 0 else (L[j] <= level): return side * (level / C[t] - 1), j
            j = min(t + 10, len(d) - 1); return side * (C[j] / C[t] - 1), j
        r, j = run(p); rm, _ = run(2 * C[t] - p)
        trades.append(dict(date=d.index[t], ret=r - c, side=1 if p > C[t] else -1)); mirror.append(rm - c)
        busy_until = j
    print(f"\n=== 2. Naked POC magnet — {name} ({d.index[0]:%Y-%m}–{d.index[-1]:%Y-%m}, POC from hourly bars) ===")
    for k in horizons:
        ph, mh, n = hits[k]
        print(f"revisited within {k:2} days: naked POC {ph/n:.1%}   mirror level (same distance, other side) {mh/n:.1%}   (n={n} level-days)")
    t = pd.DataFrame(trades); mirror = np.array(mirror)
    if len(t):
        print(f"trade toward nearest naked POC (1:1 stop, 10-day cap): n={len(t)}  win {(t.ret>0).mean():.1%}  "
              f"avg net {t.ret.mean():+.3%}  sum {t.ret.sum():+.1%}")
        print(f"same trade toward the mirror level instead:            n={len(mirror)}  win {(mirror>0).mean():.1%}  "
              f"avg net {mirror.mean():+.3%}  sum {mirror.sum():+.1%}")
        diff = t.ret.values - mirror
        bs = [rng.choice(diff, len(diff)).mean() for _ in range(2000)]
        print(f"POC minus mirror per trade: {diff.mean():+.3%}  (95% bootstrap range {np.percentile(bs,2.5):+.3%} to {np.percentile(bs,97.5):+.3%})")
        for s, lab in [(1, "POC above (long)"), (-1, "POC below (short)")]:
            x = t.ret[t.side == s]; print(f"  {lab}: n={len(x)} win {(x>0).mean():.1%} avg {x.mean():+.3%}")
    return hits, t, mirror

if __name__ == "__main__":
    monday_test("QQQ", qd)
    monday_test("BTC", bd)
    rth = lambda g: g.between_time("09:30", "15:59")
    qh_ = qh.copy()
    poc_test("QQQ", qd, daily_poc(qh_, rth))
    bh_utc = bh.copy()
    poc_test("BTC", bd, daily_poc(bh_utc))
