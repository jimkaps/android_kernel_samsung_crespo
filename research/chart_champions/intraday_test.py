"""Lower-timeframe versions of the same ideas. Rules fixed before running; every result printed.
BTC: Binance 5m bars 2020-01..2026-10 (with taker-buy volume).  QQQ: 1h (2y) and 5m (60d) from Yahoo.
"""
import glob, sys, numpy as np, pandas as pd
S = sys.argv[1]; rng = np.random.default_rng(3)

def load_btc5():
    fr = []
    for f in sorted(glob.glob(f"{S}/btc5/*.csv")):
        x = pd.read_csv(f, header=None, usecols=[0, 1, 2, 3, 4, 5, 9]); x.columns = ["t", "o", "h", "l", "c", "v", "tb"]
        x.index = pd.to_datetime(x.t, unit="us" if x.t.iloc[0] > 1e14 else "ms", utc=True); fr.append(x.drop(columns="t"))
    b = pd.concat(fr).sort_index(); b = b[~b.index.duplicated()]
    b["delta"] = (2 * b.tb - b.v) / b.v.replace(0, np.nan); return b

def ci(x, n=1000):
    x = np.asarray(x); bs = [rng.choice(x, len(x)).mean() for _ in range(n)]; return np.percentile(bs, [2.5, 97.5])

def fmt(name, r, costs):
    r = np.asarray(r)
    s = f"  {name:44} n={len(r):5} gross avg {r.mean():+.3%} win {(r>0).mean():.1%}"
    for lab, c in costs: s += f" | {lab} {r.mean()-c:+.3%}"
    return s

# ---------------- range deviation ----------------
def deviation(b, period_key, k):
    """Range = first k bars of each period. First later bar that pokes outside and closes back inside -> fade.
    Target range midpoint, stop at that bar's extreme, exit at period end. Stop wins ties."""
    H, L, Cc = b.h.values, b.l.values, b.c.values
    D = b.delta.values if "delta" in b else np.zeros(len(b))
    keys = period_key.values if hasattr(period_key, "values") else np.asarray(period_key)
    starts = np.r_[0, np.flatnonzero(keys[1:] != keys[:-1]) + 1, len(b)]
    out = []
    for a, z in zip(starts[:-1], starts[1:]):
        if z - a < k + 2: continue
        rh, rl = H[a:a + k].max(), L[a:a + k].min(); mid = (rh + rl) / 2
        for i in range(a + k, z - 1):
            side = -1 if (H[i] > rh and rl < Cc[i] < rh) else (1 if (L[i] < rl and rl < Cc[i] < rh) else 0)
            if not side: continue
            e = Cc[i]; stop = H[i] if side < 0 else L[i]
            if (mid - e) * side <= 0: break
            res = Cc[z - 1]
            for j in range(i + 1, z):
                if (H[j] >= stop) if side < 0 else (L[j] <= stop): res = stop; break
                if (L[j] <= mid) if side < 0 else (H[j] >= mid): res = mid; break
            out.append((i, side, side * (res / e - 1), abs(stop / e - 1), abs(mid / e - 1), z - 1 - i, D[i]))
            break
    return pd.DataFrame(out, columns=["i", "side", "ret", "sp", "tp", "hold", "delta"])

def geom(b, i, side, sp, tp, hold):
    H, L, Cc = b.h.values, b.l.values, b.c.values
    e = Cc[i]; stop = e * (1 + sp) if side < 0 else e * (1 - sp); tgt = e * (1 - tp) if side < 0 else e * (1 + tp)
    last = min(i + hold, len(b) - 1)
    hs = np.flatnonzero(H[i + 1:last + 1] >= stop if side < 0 else L[i + 1:last + 1] <= stop)
    ht = np.flatnonzero(L[i + 1:last + 1] <= tgt if side < 0 else H[i + 1:last + 1] >= tgt)
    js = hs[0] if len(hs) else 10**9; jt = ht[0] if len(ht) else 10**9
    if js == jt == 10**9: return side * (Cc[last] / e - 1)
    return side * ((stop if js <= jt else tgt) / e - 1)

def run_dev(label, b, key, k, costs, runs=100):
    t = deviation(b, key, k)
    print(fmt(label, t.ret, costs))
    sims = []
    for _ in range(runs):
        idx = rng.integers(0, len(b) - 2, len(t))
        sims.append(np.mean([geom(b, i, r.side, r.sp, r.tp, r.hold) for i, r in zip(idx, t.itertuples())]))
    sims = np.array(sims); p = (sims >= t.ret.mean()).mean()
    print(f"      luck benchmark (same trades at random times, {runs} runs): gross avg {sims.mean():+.3%}  p={p:.2f}")
    if t.delta.abs().sum() > 0:
        trap = ((t.side < 0) & (t.delta > 0)) | ((t.side > 0) & (t.delta < 0))
        print(fmt("    + trapped-traders delta filter", t.ret[trap], costs))
        print(fmt("    + opposite of filter", t.ret[~trap], costs))
    return t

# ---------------- naked POC ----------------
def period_pocs(b, key):
    keys = key.values if hasattr(key, "values") else np.asarray(key)
    starts = np.r_[0, np.flatnonzero(keys[1:] != keys[:-1]) + 1, len(b)]
    H, L, V, Cc = b.h.values, b.l.values, b.v.values, b.c.values
    D = b.delta.values if "delta" in b else np.zeros(len(b))
    P = []
    for a, z in zip(starts[:-1], starts[1:]):
        step = Cc[a] * 0.0005; lo = np.floor(L[a:z].min() / step); n = int(np.ceil(H[a:z].max() / step) - lo) + 1
        bins = np.zeros(n)
        for j in range(a, z):
            x = int(np.floor(L[j] / step) - lo); y = int(np.ceil(H[j] / step) - lo); bins[x:y + 1] += V[j] / (y - x + 1)
        P.append((a, z, (lo + bins.argmax() + .5) * step, H[a:z].max(), L[a:z].min(), Cc[z - 1], np.nanmean(D[a:z])))
    return pd.DataFrame(P, columns=["a", "z", "poc", "ph", "pl", "pc", "delta"])

def run_poc(label, b, key, costs, lookback=6, horizons=(1, 3, 6), min_bars=6):
    P = period_pocs(b, key); P = P[(P.z - P.a) >= min_bars].reset_index(drop=True)
    ph, pl, pc, poc = P.ph.values, P.pl.values, P.pc.values, P.poc.values
    rngp = pd.Series(ph - pl).rolling(14).mean().values
    H, L, Cc = b.h.values, b.l.values, b.c.values
    hits = {k: [0, 0, 0] for k in horizons}; tr, mi, flt = [], [], []; busy = -1
    for t in range(15, len(P) - max(horizons)):
        naked = [poc[s] for s in range(t - lookback, t) if not ((pl[s + 1:t + 1] <= poc[s]) & (ph[s + 1:t + 1] >= poc[s])).any()]
        for p in naked:
            m = 2 * pc[t] - p
            for k in horizons:
                hits[k][0] += ((pl[t + 1:t + 1 + k] <= p) & (ph[t + 1:t + 1 + k] >= p)).any()
                hits[k][1] += ((pl[t + 1:t + 1 + k] <= m) & (ph[t + 1:t + 1 + k] >= m)).any(); hits[k][2] += 1
        if t <= busy: continue
        cand = [p for p in naked if 0.5 * rngp[t] <= abs(p - pc[t]) <= 3 * rngp[t]]
        if not cand: continue
        p = min(cand, key=lambda x: abs(x - pc[t])); e = pc[t]; i0 = P.z[t] - 1; i1 = min(P.z[min(t + 6, len(P) - 1)] - 1, len(b) - 1)
        def go(level):
            side = 1 if level > e else -1; stop = e - side * abs(level - e)
            for j in range(i0 + 1, i1 + 1):
                if (L[j] <= stop) if side > 0 else (H[j] >= stop): return side * (stop / e - 1), j
                if (H[j] >= level) if side > 0 else (L[j] <= level): return side * (level / e - 1), j
            return side * (Cc[i1] / e - 1), i1
        r, j = go(p); rm, _ = go(2 * e - p)
        tr.append(r); mi.append(rm); flt.append(np.sign(P.delta[t]) == (1 if p > e else -1))
        busy = int(np.searchsorted(P.z.values, j + 1))
    print(f"  {label}")
    for k in horizons:
        a, m, n = hits[k]; print(f"      revisited within {k} periods: naked POC {a/n:.1%} vs mirror level {m/n:.1%}  (n={n})")
    tr, mi, flt = np.array(tr), np.array(mi), np.array(flt)
    print(fmt("    trade toward naked POC (1:1)", tr, costs))
    print(fmt("    same trade toward mirror level", mi, costs))
    if "delta" in b:
        print(fmt("    POC trade, delta points toward POC", tr[flt], costs))
        print(fmt("    POC trade, delta points away", tr[~flt], costs))

# ---------------- delta predictability ----------------
def run_delta(b):
    print("\n=== C. BTC order-flow delta -> next return ===")
    for rule, lab in [("5min", "5-min"), ("15min", "15-min"), ("1h", "1-hour"), ("4h", "4-hour")]:
        x = b.resample(rule).agg({"c": "last", "v": "sum", "tb": "sum"}).dropna()
        x["d"] = (2 * x.tb - x.v) / x.v; x["nr"] = x.c.shift(-1) / x.c - 1; x = x.dropna()
        rc = x.d.rank().corr(x.nr.rank())
        q = pd.qcut(x.d, 5, labels=False); g = x.nr.groupby(q).mean()
        h = len(x) // 2; r1 = x.d[:h].rank().corr(x.nr[:h].rank()); r2 = x.d[h:].rank().corr(x.nr[h:].rank())
        print(f"  {lab:7} bars n={len(x):6}  rank corr {rc:+.3f} (halves {r1:+.3f} / {r2:+.3f})  "
              f"next-bar avg: most selling {g.iloc[0]:+.4%}  most buying {g.iloc[-1]:+.4%}  "
              f"spread {g.iloc[-1]-g.iloc[0]:+.4%}")

if __name__ == "__main__":
    BC = [("maker 0.04%", 0.0004), ("taker 0.10%", 0.0010)]; QC = [("cost 0.02%", 0.0002)]
    b = load_btc5(); print(f"BTC 5m bars: {len(b)}  {b.index[0]:%Y-%m} .. {b.index[-1]:%Y-%m}")
    q5 = pd.read_pickle(f"{S}/qqq_5m.pkl"); q5 = q5.between_time("09:30", "15:55")
    qh = pd.read_pickle(f"{S}/qqq_h.pkl"); qh = qh.between_time("09:30", "15:59")
    print("\n=== A. Range deviation, intraday ===")
    day = pd.Series(b.index.date, index=b.index); blk = pd.Series(b.index.floor("4h"), index=b.index)
    run_dev("BTC: day range = first 4h (Asia), 5m bars", b, day, 48, BC)
    run_dev("BTC: day range = first 1h, 5m bars", b, day, 12, BC)
    run_dev("BTC: 4h block range = first 1h, 5m bars", b, blk, 12, BC)
    b15 = b.resample("15min").agg({"o": "first", "h": "max", "l": "min", "c": "last", "v": "sum", "tb": "sum"}).dropna()
    b15["delta"] = (2 * b15.tb - b15.v) / b15.v
    run_dev("BTC: day range = first 4h, 15m bars", b15, pd.Series(b15.index.date, index=b15.index), 16, BC)
    run_dev("QQQ: opening 30-min range, 5m bars (60 days)", q5, pd.Series(q5.index.date, index=q5.index), 6, QC)
    run_dev("QQQ: opening 1h range, 1h bars (2 years)", qh, pd.Series(qh.index.date, index=qh.index), 1, QC)
    print("\n=== B. Naked POC, intraday ===")
    run_poc("BTC: 4h-session POCs from 5m bars (period = 4h)", b, blk, BC)
    run_poc("BTC: daily POCs from 5m bars (period = day, finer than the hourly version)", b, day, BC, min_bars=200)
    run_poc("QQQ: daily POCs from 5m bars (60 days)", q5, pd.Series(q5.index.date, index=q5.index), QC, min_bars=40)
    run_delta(b)
