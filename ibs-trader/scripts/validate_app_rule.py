"""Checks behind the README table: QQQ daily vs the trading-analysis numbers, 15:50 decision-time
results by period, and a random-entry luck benchmark.

Usage: python scripts/validate_app_rule.py ndx_1m.parquet   (from trading-analysis/fetch_data.py)
"""
import sys
import warnings, logging; warnings.filterwarnings("ignore"); logging.disable(logging.WARNING)
import numpy as np, pandas as pd
from dataclasses import replace
from ibs_trader.config import StrategyConfig, BacktestConfig
from ibs_trader.data import YahooData, decision_bars, load_minutes
from ibs_trader.backtest import run_backtest
S, B = StrategyConfig(), BacktestConfig(start=None)

def line(label, r):
    m, g = r.metrics, r.money
    print(f"{label:44s} trades {m['trades']:4d}  win {m['win_rate']*100:3.0f}%  net/trade {m['avg_trade']*100:5.2f}%  t {m['t_stat']:4.1f}  "
          f"£/yr {g['per_year_avg']:5.0f}  worst DD £{g['max_drawdown']:5.0f}  yrs+ {g['years_positive']}")

# 1) daily QQQ (Yahoo), decide at the close, 2010-2026: HANDOFF says +£184/yr, DD -£235 at £2k
q = YahooData().daily_bars("QQQ", auto_adjust=False)
line("QQQ daily, at the close, 2010-26", run_backtest(q, S, B, start="2010-01-01"))
line("QQQ daily, at the close, 2001-14 (train)", run_backtest(q, S, B, start="2001-01-01", end="2014-12-31"))
line("QQQ daily, at the close, 2015-26 (test)", run_backtest(q, S, B, start="2015-01-01"))

# 2) Nasdaq-100 1-minute, decide at 15:50
full, snap = decision_bars(load_minutes(sys.argv[1]), "XNYS", 10)
for a, b in [("2013-06-01", "2014-12-31"), ("2015-01-01", None), ("2013-06-01", "2019-12-31"), ("2020-01-01", None)]:
    line(f"NDX 15:50, {a[:4]}-{(b or '2026')[:4]}", run_backtest(full, S, B, start=a, end=b, snap=snap))

# 3) luck benchmark: same number of trades, random non-Friday entry days, same holding periods
res = run_backtest(full, S, B, start="2013-06-01", snap=snap)
c = snap["Close"]; c = c[c.index >= "2013-06-01"]
holds = [t.bars_held for t in res.trades if t.exit_date is not None]
eligible = np.where(np.asarray(c.index.dayofweek) < 4)[0]
eligible = eligible[eligible < len(c) - 4]
rng = np.random.default_rng(42); vals = c.to_numpy(); dates = c.index
avg = []
for _ in range(2000):
    ent = rng.choice(eligible, size=len(holds), replace=False)
    r = []
    for e, h in zip(ent, holds):
        x = min(e + h, len(vals) - 1)
        if dates[x].dayofweek < dates[e].dayofweek or (dates[x] - dates[e]).days > 4:  # crossed a weekend: exit by Friday
            x = e + max(1, 4 - dates[e].dayofweek)
        g = vals[x] / vals[e] - 1
        r.append(g - abs(g) * 0.005 - 0.0002 - 0.065 / 365 * (dates[x] - dates[e]).days)
    avg.append(np.mean(r))
avg = np.array(avg); real = res.metrics["avg_trade"]
print(f"\nLuck test (2,000 sets of random entries, same count and holding periods): random avg {avg.mean()*100:.3f}%/trade, "
      f"95th pct {np.percentile(avg, 95)*100:.3f}%; rule {real*100:.3f}% -> beaten by {np.mean(avg >= real)*100:.2f}% of random sets")
