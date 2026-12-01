# ibs-trader

Automated **IBS (Internal Bar Strength)** mean-reversion trading for Trading 212.

```
IBS = (Close - Low) / (High - Low)        0 = closed on the day's low, 1 = closed on the high
```

Rules (all configurable):

* **Buy** a few minutes before the close when IBS < 0.2
* **Sell** at a later close when IBS > 0.8, or when the close is above the previous day's high
* Optional: time stop, 200-day trend filter, "band" filter, and a mirrored **short** side (CFD only)

## Important: CFD accounts and the Trading 212 API

Trading 212's public API (beta) **only supports Invest and Stocks ISA accounts. CFD accounts
are not available through it**, so no software can place CFD orders through official channels.
This project gives you three modes:

| mode | account | what happens at the close | shorts |
|---|---|---|---|
| `manual` | **CFD** | The bot computes the signal and sizes the trade. It pushes an **ACTION REQUIRED** alert (Telegram/ntfy) with the exact order, e.g. `BUY 0.6 US500 (open long)`. You place it in the app, which takes about 10 seconds. | yes |
| `trading212` | Invest / Stocks ISA | Fully automatic market orders through the official API | no |
| `paper` | simulated | Fills recorded in `state/paper_account.json` | yes |

Driving the CFD web app with a browser robot is deliberately **not** included. It breaks
whenever the UI changes, a silent failure with real money is costly, and it may breach
Trading 212's terms. If you want fully automated CFDs, a broker with a CFD API (e.g. IG's
REST API) can be added as another `brokers/` adapter. Everything else stays the same.

## Backtest (daily data, 2000 to Nov 2026, default rules)

Costs: 1 bp per side, 6%/yr overnight financing on longs, filled at the close.

| variant | index | CAGR | Sharpe | Max DD | time in market | trades | win rate | buy & hold* |
|---|---|---|---|---|---|---|---|---|
| classic long | S&P 500 | 7.7% | 0.63 | -36.9% | 34% | 908 | 67% | 6.2% |
| classic long, since 2015 | S&P 500 | 9.9% | 0.87 | -16.9% | 32% | 386 | 68% | 11.3% |
| classic long | Nasdaq 100 | 13.8% | 0.77 | -47.3% | 35% | 922 | 70% | 7.6% |
| classic long, since 2015 | Nasdaq 100 | 16.8% | 1.13 | -16.2% | 32% | 398 | 71% | 16.9% |
| + SMA200 filter | S&P 500 | 3.3% | 0.49 | -15.2% | 22% | 590 | 67% | 6.2% |
| band filter (IBS<0.3) | S&P 500 | 6.8% | 0.67 | -22.9% | 16% | 421 | 70% | 6.2% |
| long + short | S&P 500 | 8.2% | 0.52 | -48.6% | 89% | 1905 | 73% | 6.2% |

\* price index, excluding dividends.

What this suggests: the edge is real but modest. A 200-day trend filter hurts, because IBS
reversion works best in volatile, falling markets. The short side adds lots of exposure and
drawdown for little extra return. **Treat these as optimistic:** index prices aren't
directly tradable, the backtest fills at the exact close (live trades about 10 minutes
earlier, so a borderline IBS can flip by the bell), and there is no slippage.

Reproduce: `ibs-trader -c config.yaml backtest --out results/`

## Install

```bash
cd ibs-trader
python3 -m venv .venv && . .venv/bin/activate
pip install -e .            # add '.[dev]' and run 'pytest' to run the tests
cp config.example.yaml config.yaml
cp .env.example .env        # then fill in secrets
```

## Setup

### CFD account (`execution.mode: manual`)

1. In `config.yaml`, set `broker_symbol` to the CFD's name in Trading 212 (e.g. `US500`, `US100`),
   `data_symbol` to a real-time Yahoo symbol on the same price scale (`^GSPC`, `^NDX`), and
   `manual.account_equity` / `account_currency` to your CFD account. Sizing uses these.
2. Set up alerts:
   * **Telegram:** message `@BotFather`, send `/newbot`, and copy the token. Send your new bot any
     message, then open `https://api.telegram.org/bot<TOKEN>/getUpdates` and copy `chat.id`.
     Put both in `.env`.
   * **or ntfy:** install the ntfy app, subscribe to a long random topic, and set `notify.ntfy_topic_url`.
3. `ibs-trader notify-test` to confirm the alert reaches your phone.
4. When an alert arrives, place the order. If you skip or change it, tell the bot:
   `ibs-trader position set SP500 0` (or the quantity you actually hold, negative for a short).

### Invest / ISA account (`execution.mode: trading212`)

1. In Trading 212, go to Settings → API (Beta) → generate a key (and secret) on the **practice
   (demo)** account first. Grant account data, portfolio, metadata and orders (read +
   execute). Restrict it to your server's IP if you can. Put it in `.env` as `T212_API_KEY` /
   `T212_API_SECRET`.
2. Find the API ticker: `ibs-trader t212-search apple` → `AAPL_US_EQ`. Set `broker_symbol`
   to it and `data_symbol` to the same instrument on Yahoo (`AAPL`).
   UK/EU accounts generally can't buy US-listed ETFs (SPY/QQQ). Use US stocks, or a
   UCITS ETF with its own exchange calendar (e.g. `calendar: XLON`). Yahoo's LSE data is
   delayed about 15 minutes, which the staleness guard blocks; plug in a real-time feed
   (implement `live_bars` in `data.py`).
3. `ibs-trader check` verifies the key, account currency, ticker and data feed.
4. Run on demo for a while. To go live: `trading212.environment: live` **and** pass `--live`.

## Running it

The bot must run on a machine that's on at the US close (21:00 UK time, apart from a
couple of weeks a year when US and UK clocks change on different dates; the bot always
uses the exchange's own time).

**cron (simplest):** fire every 5 minutes on weekdays. The bot does nothing outside its
pre-close window (8 minutes by default) and trades at most once per session, so this is safe:

```cron
*/5 * * * 1-5  cd /home/you/ibs-trader && .venv/bin/ibs-trader -c config.yaml run >> state/cron.log 2>&1
```

**daemon:** `ibs-trader -c config.yaml daemon` sleeps until each window. Holidays and early
closes come from the exchange calendar. A systemd unit is in `deploy/`.

## Commands

| command | does |
|---|---|
| `backtest [--start --end --csv --out]` | backtest the configured rules |
| `signal` | today's IBS and what the bot would do (no orders, no state change) |
| `run [--dry-run] [--force] [--live]` | one pass (for cron) |
| `daemon [--dry-run] [--live]` | run forever |
| `check` | test broker connection, tickers, data |
| `position show` / `position set NAME QTY` | view / correct positions (manual mode) |
| `t212-search QUERY` | find Trading 212 API tickers |
| `notify-test` | send a test alert |

## Safety features

* Trades only inside `[close - 10 min, close - 2 min]`, at most once per instrument per session.
* Re-reads the real position from the broker every run (the broker is the source of truth).
* Won't send an order while one is pending for that ticker. Never resends an order whose
  outcome is unknown (the T212 API is not idempotent). Instead it stops for the day and alerts you.
* Refuses to trade on prices older than `max_data_staleness_minutes`.
* `max_order_value` caps each order. Long orders are capped by free cash minus `cash_buffer`.
* Live Trading 212 trading requires both the config setting and the `--live` flag.
* Logs go to `state/ibs-trader.log`. Errors are pushed as alerts.

## Caveats

* Not financial advice. CFDs are leveraged and most retail CFD accounts lose money. Run in
  `paper` / `--dry-run` / demo until you trust it.
* The Trading 212 API is in beta and changes without notice. Endpoint paths are kept together
  in `ibs_trader/brokers/trading212.py` (`PATHS`) in case they move.
* CFD prices (US500) track index futures and differ slightly from the cash index used for
  the signal. Your fill is the CFD's price at the moment you place the trade.
