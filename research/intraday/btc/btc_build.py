import glob, zipfile, io, numpy as np, pandas as pd
parts = []
for f in sorted(glob.glob("btc/raw/*.zip")):
    z = zipfile.ZipFile(f); b = z.read(z.namelist()[0])
    d = pd.read_csv(io.BytesIO(b), header=None, usecols=range(6), names=["t", "Open", "High", "Low", "Close", "Volume"])
    d = d[pd.to_numeric(d.t, errors="coerce").notna()].astype(float)
    d["dt"] = pd.to_datetime(np.where(d.t > 1e14, d.t // 1000, d.t).astype("int64"), unit="ms", utc=True)
    parts.append(d)
d = pd.concat(parts).drop_duplicates("dt").set_index("dt").sort_index()
d.index = d.index.tz_convert("America/New_York"); d.index.name = "Datetime"
d[["Open", "High", "Low", "Close", "Volume"]].to_csv("btc/BTC_5m_raw.csv")
# scale so price ~10,000 (1 point = 0.01%) using a slow 30-day EMA: percentage moves preserved, costs become constant in points
f = d.Close.ewm(span=30 * 288).mean() / 10000
s = d[["Open", "High", "Low", "Close"]].div(f, axis=0); s["Volume"] = 0
s.round(3).to_csv("btc/BTC_5m_scaled.csv"); print(len(s), s.index[0], s.index[-1]); print(s.describe().round(1))
