# ibs-trader

Runs **your IBS rule** (from `jimkaps/trading-analysis`, STRATEGIES.md #2, the same rule as the
IBS Assistant app) on Trading 212, with a backtester that uses the app's real 15:50 decision time.

## The rule

IBS = (close − low) / (high − low) of QQQ's regular session (09:30–16:00 New York).

* **Buy** 10 minutes before the US close if any of these is true:
  * IBS today < 0.30 **and** IBS yesterday < 0.30
  * IBS today < 0.10
  * RSI(2) < 10 (Wilder, alpha 0.5, with today's live price as the last close)
* **Never buy on a Friday**, and sell any held position on Friday (no weekend holds).
* **Sell** at the next day's close, unless the buy signal fires again that day (then keep holding).
* Long only. No stop, no target.
* **Size:** units = £ exposure × GBPUSD ÷ US Tech 100 level, rounded to 0.01. Use £500 a trade
  for the 30-day trial, then £2,000 if real costs are ≤ 0.05% a trade.

The signal is checked against the app's own test data
(`tests/fixtures`, from `android_app/.../CoreTest.kt`): same IBS today, IBS yesterday and RSI(2).

## Backtest (£2,000 a trade, after Trading 212 CFD costs)

Costs: 0.02% a round trip (2-pt spread + manual slippage), 6.5%/yr overnight fee per night held,
0.5% FX on each trade's P&L.

| Test | Trades a year | Win % | Net per trade | t-stat | £ a year | Worst drop | Years up |
|---|---|---|---|---|---|---|---|
| **Nasdaq-100 1-min, decide at 15:50** (what the bot does), Jun 2013 – Nov 2026 | 26 | 66% | 0.35% | 3.9 | **£182** | −£180 | 13 of 14 |
| Same data, decide at the 16:00 close | 27 | 66% | 0.36% | 3.7 | £195 | −£200 | 14 of 14 |
| QQQ daily, 2001–14 (period the rule was chosen on) | 31 | 63% | 0.34% | 3.1 | £208 | −£255 | 12 of 14 |
| QQQ daily, 2015–26 (later, untouched period) | 26 | 66% | 0.39% | 3.5 | £204 | −£235 | 11 of 12 |
| Luck test: random entry days, same count and holding periods | | | 0.02% | | | | |

* The QQQ daily runs reproduce your research numbers (2001–14 £208/yr, worst drop −£255;
  2010–26 £177/yr vs £184, worst drop −£235).
* At 15:50 by year: 2013 £40, 2014 £203, 2015 £35, 2016 £12, 2017 £223, 2018 £162, 2019 £203,
  2020 £387, 2021 £41, 2022 £562, 2023 £224, 2024 £61, 2025 £355, **2026 −£50**.
* None of 2,000 random-entry sets matched the rule's profit per trade.
* Your 1 Dec 2026 note says the 15:50 timing cut profit per trade from 0.39% to 0.32%. Here the
  drop is smaller (£195 → £182 a year). The script behind that note isn't in any repo, so the two
  can't be compared line by line.

Reproduce:

```bash
python /path/to/trading-analysis/fetch_data.py 2012-12-01 2026-11-30 ndx_1m.parquet   # Dukascopy 1-min
ibs-trader -c config.yaml backtest --minute-data ndx_1m.parquet --start 2013-06-01
ibs-trader -c config.yaml backtest                     # daily QQQ from Yahoo, decide at the close
```

## Trading 212 CFD: what can and can't be automated

Trading 212's public API **only supports Invest and Stocks ISA accounts, not CFD accounts**, so no
tool can place your US Tech 100 CFD orders through official channels. The options:

| mode | account | what happens at 15:50 New York |
|---|---|---|
| `manual` | **CFD** | Works out the trade and size and writes an instruction, e.g. `BUY 0.03 US Tech 100 (open long)`, to the log and, if set, to ntfy. You place it. |
| `paper` | none | Records the trades in `state/paper_account.json`: a forward test. |
| `trading212` | Invest / ISA | Places market orders through the API. Your research found the 0.15% FX fee each way turns +9.7%/yr into −1.3%/yr in a GBP account, so only use it if the account can hold USD. |

**For your CFD account, keep using the IBS Assistant app.** It gives the same signal and also
logs fills and fees, runs the £500 trial and sends exit reminders, which this tool doesn't.
This tool adds the backtester and the API route for an Invest/ISA account. For fully automated CFD
trading you'd need a broker with a CFD or spread-bet API (e.g. IG). That would be a new
`brokers/` adapter; the rule and runner stay the same.

## Install

```bash
cd ibs-trader
python3 -m venv .venv && . .venv/bin/activate
pip install -e .            # add '.[dev]' and run 'pytest' for the tests
cp config.example.yaml config.yaml
cp env.example .env        # only for trading212 mode: your API key
```

## Commands

| command | does |
|---|---|
| `backtest [--minute-data FILE] [--start --end --csv --out]` | backtest the rule |
| `signal` | today's IBS, RSI(2) and what the bot would do (no orders, no state change) |
| `run [--dry-run] [--force] [--live]` | one pass (for cron) |
| `daemon [--dry-run] [--live]` | run forever, waking 10 min before each close |
| `check` | test broker connection, tickers, data |
| `position show` / `position set NAME QTY` | view / correct the recorded position (manual mode) |
| `t212-search QUERY` | find Trading 212 API tickers (Invest/ISA) |
| `notify-test` | send a test notification |

## Running it on a schedule

The machine must be on at the US close (21:00 UK most of the year). With cron, fire every 5 minutes
on weekdays. The bot does nothing outside its pre-close window and acts at most once a session:

```cron
*/5 * * * 1-5  cd /home/you/ibs-trader && .venv/bin/ibs-trader -c config.yaml run >> state/cron.log 2>&1
```

Or run `ibs-trader -c config.yaml daemon` (a systemd unit is in `deploy/`). Holidays, half days
and the weeks when UK and US clocks change on different dates come from the exchange calendar.

## Safety features

* Acts only inside `[close − 10 min, close − 2 min]`, at most once per session.
* Re-reads the real position from the broker every run (API modes).
* Won't add an order while one is pending, and never resends an order whose outcome is unknown
  (the T212 API is not idempotent). Instead it stops for the day and alerts you.
* Refuses to trade on prices older than 15 minutes. `max_order_value` caps every order.
* Live Trading 212 trading needs both `environment: live` and the `--live` flag.

## Caveats

* Not financial advice. CFDs are leveraged; your research suggests about £180/yr at £2,000 a trade,
  with a worst backtest drop of about £180–255.
* The Nasdaq-100 index (Dukascopy) and QQQ stand in for the CFD price; real fills, spread and the
  overnight fee will differ a little. Compare the first 30 trades with the backtest.
* The Trading 212 API is in beta. Endpoint paths are kept together in `ibs_trader/brokers/trading212.py` (`PATHS`).
