import numpy as np, pandas as pd
r = pd.read_csv("btc/BTC_5m_raw.csv", index_col=0); r.index = pd.to_datetime(r.index, utc=True)
res = []
for nm, tz in [("UTC midnight close", "UTC"), ("New York 16:00 close", "America/New_York")]:
    x = r.copy(); x.index = x.index.tz_convert(tz)
    if tz != "UTC": x.index = x.index + pd.Timedelta(hours=8)   # day ends 16:00 NY
    d = x.resample("D").agg({"Open": "first", "High": "max", "Low": "min", "Close": "last"}).dropna()
    d["ibs"] = (d.Close - d.Low) / (d.High - d.Low); ch = d.Close.diff()
    up = ch.clip(lower=0).ewm(alpha=.5).mean(); dn = (-ch.clip(upper=0)).ewm(alpha=.5).mean(); d["rsi2"] = 100 - 100 / (1 + up / dn)
    sig = (((d.ibs < .3) & (d.ibs.shift(1) < .3)) | (d.ibs < .1) | (d.rsi2 < 10)).values; C = d.Close.values
    for cost in [0.001, 0.003]:
        out = []; i = 0
        while i < len(d) - 1:
            if not sig[i]: i += 1; continue
            j = i + 1
            while j < len(d) - 1 and sig[j]: j += 1
            out.append((d.index[i], C[j] / C[i] - 1 - cost)); i = j + 1
        t = pd.DataFrame(out, columns=["date", "r"]); a, b = t[t.date.dt.year < 2024], t[t.date.dt.year >= 2024]
        ts = lambda y: y.mean() / y.std() * np.sqrt(len(y))
        res.append((nm, f"{cost:.1%}", len(t) / 6.8, (t.r > 0).mean(), a.r.mean() * 100, ts(a.r), b.r.mean() * 100, ts(b.r)))
print(pd.DataFrame(res, columns=["day close", "cost", "trades/yr", "win", "avg % 2020-23", "t", "avg % 2024-26", "t"]).round(2).to_string(index=False))
