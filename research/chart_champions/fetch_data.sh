#!/usr/bin/env bash
# Downloads the data the three scripts expect into DIR (default: ./cc_data), then run e.g.
#   python3 cc_test.py cc_data ; python3 flow_test.py cc_data ; python3 intraday_test.py cc_data
set -e
D=${1:-cc_data}; mkdir -p "$D"/btc "$D"/btc5 "$D"/fund
B=https://data.binance.vision/data
for y in $(seq 2018 2026); do for m in 01 02 03 04 05 06 07 08 09 10 11 12; do
  (cd "$D"/btc && curl -sfO "$B/spot/monthly/klines/BTCUSDT/1h/BTCUSDT-1h-$y-$m.zip" && unzip -oq "BTCUSDT-1h-$y-$m.zip") || true
  [ $y -ge 2020 ] && (cd "$D"/btc5 && curl -sfO "$B/spot/monthly/klines/BTCUSDT/5m/BTCUSDT-5m-$y-$m.zip" && unzip -oq "BTCUSDT-5m-$y-$m.zip") || true
  [ $y -ge 2020 ] && (cd "$D"/fund && curl -sfO "$B/futures/um/monthly/fundingRate/BTCUSDT/BTCUSDT-fundingRate-$y-$m.zip" && unzip -oq "BTCUSDT-fundingRate-$y-$m.zip") || true
done; done
python3 - "$D" <<'PY'
import json, sys, urllib.request, pandas as pd
D = sys.argv[1]
def y(q, out):
    u = f"https://query1.finance.yahoo.com/v8/finance/chart/QQQ?{q}"
    r = json.load(urllib.request.urlopen(urllib.request.Request(u, headers={"User-Agent": "Mozilla/5.0"}), timeout=30))["chart"]["result"][0]
    k = r["indicators"]["quote"][0]
    pd.DataFrame({"o": k["open"], "h": k["high"], "l": k["low"], "c": k["close"], "v": k["volume"]},
                 index=pd.to_datetime(r["timestamp"], unit="s", utc=True).tz_convert("America/New_York")).dropna().to_pickle(f"{D}/{out}")
y("period1=631152000&period2=9999999999&interval=1d", "qqq_d.pkl")
y("range=730d&interval=1h", "qqq_h.pkl")
y("range=60d&interval=5m", "qqq_5m.pkl")
PY
