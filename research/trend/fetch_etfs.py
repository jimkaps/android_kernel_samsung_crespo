"""Download Yahoo daily OHLC + adjusted close for the ETFs used by trend_ibs.py -> etfs.pkl"""
import json, urllib.request, pandas as pd
out = {}
for s in ["QQQ", "SPY", "TLT", "IEF", "GLD"]:
    u = f"https://query1.finance.yahoo.com/v8/finance/chart/{s}?period1=631152000&period2=9999999999&interval=1d&events=div,split"
    r = json.load(urllib.request.urlopen(urllib.request.Request(u, headers={"User-Agent": "Mozilla/5.0"}), timeout=30))["chart"]["result"][0]
    q = r["indicators"]["quote"][0]; a = r["indicators"]["adjclose"][0]["adjclose"]
    idx = pd.to_datetime(pd.to_datetime(r["timestamp"], unit="s", utc=True).tz_convert("America/New_York").date)
    out[s] = pd.DataFrame({"Open": q["open"], "High": q["high"], "Low": q["low"], "Close": q["close"], "Adj": a}, index=idx).dropna()
pd.to_pickle(out, "etfs.pkl")
