# Chart Champions-style methods, order flow and lower timeframes (November 2026)

These are plain-English results. Scripts are in `research/chart_champions/`; run `fetch_data.sh` first to download the data.

## Short version

- I found no public evidence that Chart Champions' traders make money. Chart Champions is a paid education and community business, and the only evidence is member testimonials.
- Their best-known ideas were tested with fixed rules, costs and a luck benchmark:
  - fading fake breakouts of a range (range deviation);
  - naked POCs as magnets;
  - order-flow delta;
  - funding rates.
- **None beat chance after costs** on QQQ or BTC, on daily or intraday bars.
- Two effects are statistically real but much smaller than trading costs.
- The one hint worth watching is fading fake breakouts of QQQ's opening 30-minute range. It rests on only 53 trades and should be paper-traded, not used with money.
- **The IBS rule remains the only system with evidence behind it.** Nothing from this research goes into the app.

## Method

- The rules were written before seeing any results and never tuned.
- Costs per round trip:
  - QQQ: 0.02%;
  - BTC: 0.10% taker, and also 0.04% maker for intraday tests.
- If the stop and target are both hit in the same bar, the stop counts first.
- Luck benchmarks:
  - the same trades, with the same stop, target and holding time, placed at random times;
  - or the same trade aimed at a "mirror" level: the same distance from price, on the other side.
- Data:
  - QQQ daily, 1999–2026 (Yahoo);
  - QQQ hourly, 2024–26 (Yahoo);
  - QQQ 5-minute, last 60 days only (Yahoo);
  - BTCUSDT hourly, 2018–26, and 5-minute, 2020–26, both with taker-buy volume (Binance public data);
  - BTC perpetual funding, 2020–26.
- Caveat: POCs were computed from hourly or 5-minute bars, not ticks, so they are approximate.

### What Chart Champions publicly teaches

Their published module list covers VWAP, Fibonacci, volume and market structure. The typical rules in this style are:

- range high/low deviations;
- the 0.618–0.65 "golden pocket";
- naked POCs;
- anchored VWAP;
- Monday and weekly levels;
- confluence of several of these.

This is the same toolkit found in hundreds of crypto courses. Anything discretionary can't be tested.

## 1. Daily bars (`cc_test.py`)

### Monday range deviation

Rule:

- A later day in the week goes outside Monday's range and closes back inside.
- Trade back to the middle of Monday's range.
- The stop goes at the extreme of that day, and the trade exits at the end of the week.

Results:

| | Trades | Win | Avg/trade | Total | vs random |
|---|---|---|---|---|---|
| QQQ 1999–2026 | 537 | 49% | −0.24% | −130% | worse than 95% of random runs |
| BTC 2018–2026 | 229 | 47% | −0.31% | −70% | average (p=0.30) |

The stop averaged twice the distance of the target, so the rule needs about a 67% win rate to break even. It wins about half the time.

### Naked POC magnet

**Revisited within 20 days:**

| | Naked POC | Control level, same distance |
|---|---|---|
| QQQ | 48.5% | 54.0% |
| BTC | 43.3% | 48.6% |

Naked POCs are revisited *less* often than an ordinary level. Price left them because it was trending, and trends tend to continue a little.

**Trading towards the nearest naked POC** (1:1 stop, 10-day cap):

| | POC trade | Same trade towards the control level |
|---|---|---|
| QQQ | −18% (160 trades) | +6% |
| BTC | −291% (543 trades) | +155% |

The control-level side doing better is only a weak sign of short-term trend-following, and it isn't significant.

## 2. Order flow on daily bars (`flow_test.py`, BTC)

| Test | Claim | Result |
|---|---|---|
| Daily taker delta → next day | Heavy buying means up tomorrow | No signal (rank correlation −0.002) |
| "Trapped traders" filter on Monday deviations | Fake breakouts on heavy delta reverse best | Worse: −0.51% per trade and a 38% win rate, against −0.31% unfiltered |
| Funding extremes (top/bottom 10%) | Crowded positions reverse | The opposite: after the highest funding, BTC was +1.4% over 3 days, against +0.3% normally. The sample is small and overlapping, so this is not tradeable |
| Delta filter on naked-POC trades | Only trade when flow points towards the POC | Less bad (−0.24%) but still losing |

## 3. Lower timeframes (`intraday_test.py`)

### Intraday range deviation

Results before costs, then after:

| Setup | Gross | Net | vs random |
|---|---|---|---|
| BTC, Asia range (first 4h), 5m | −0.002% | −0.04 to −0.10% | no better |
| BTC, first hour of the day, 5m | +0.003% | −0.04 to −0.10% | no better |
| BTC, first hour of each 4h block, 5m (12,473 trades) | +0.003% | −0.037% at best | beats random (p<0.01), but the edge is a tenth of costs |
| BTC, Asia range, 15m | −0.017% | −0.06 to −0.12% | no better |
| **QQQ, opening 30 minutes, 5m (60 days)** | +0.066% | **+0.046%** | p=0.02, **only 53 trades** |
| QQQ, opening hour, 1h bars (2 years) | −0.016% | −0.036% | no better |

The trapped-traders delta filter made results worse in every case.

### Intraday naked POC

- **The magnet idea failed in every version.** For example, within one 4h session, BTC naked POCs were revisited 16.0% of the time, against 18.2% for the control level.
- **Trade results flipped sign between versions:**
  - with 4h sessions, trading towards the POC lost and the control-level trade won;
  - with daily POCs from 5m bars, it was the reverse.
- **The delta filter also flipped:** it helped on 4h sessions and badly hurt on daily ones.
- Inconsistent signs like these mean noise.

### Order-flow delta → next bar (BTC 2020–26, over 700,000 bars)

| Bar | Rank correlation | Gap between top and bottom quintile, next bar |
|---|---|---|
| 5m | −0.028 | −0.005% |
| 15m | −0.034 | −0.005% |
| 1h | −0.039 | −0.013% |
| 4h | −0.035 | −0.027% |

This effect is consistent in both halves of the data, so it's real. But it's the *opposite* of "follow the flow": heavy buying is followed by slightly weaker prices. It's also far smaller than the cheapest cost of 0.04%.

## Conclusions

1. These course-style methods don't beat chance, on daily or intraday bars.
2. Order-flow data doesn't fix them. At retail timeframes and costs, the order-flow edge is already gone.
3. Lower timeframes make it worse, because costs are a larger share of each move.
4. **The one open item** is to paper-trade fading fake breakouts of QQQ's opening 30-minute range for a few months. It came from 1 of 13 tests and has only 53 trades, and the 2-year hourly version lost money.
5. Don't re-run these hoping for a different answer.
