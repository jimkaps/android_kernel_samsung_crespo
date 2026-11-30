# Trend-following alongside IBS (November 2026)

The script is `research/trend/trend_ibs.py`, the data download is `fetch_etfs.py`, and the full output is in `results.txt`.

## Short version

- **Adding a diversified trend sleeve to IBS improved results in both test periods.** This is the first idea in the whole research project to do that.
- Profit roughly doubles while the worst drawdown rises by only about 30%.
- Simply doubling the IBS position also doubles profit, but it doubles the drawdown too.
- **The trend sleeve must be held as ETFs in an ISA or Invest account, not as CFDs.** CFD overnight financing roughly halves its returns.
- The trend sleeve needs real capital, about £2,000. IBS runs on CFD margin.

## Setup

**IBS:** the current rule on QQQ, £2,000 per trade, using the same Trading 212 CFD cost model as `ibs_v2/improve2.py`.

**Trend sleeve:** £2,000 notional, checked at each month end and traded at the next close. Three textbook versions were fixed before running:

| Version | Rule |
|---|---|
| T1 | Hold QQQ when it is above its 10-month average, otherwise cash |
| T2 | Dual momentum: hold the best 12-month performer of QQQ, TLT and GLD if it's up, otherwise cash |
| T3 | Diversified time-series momentum: a third each in QQQ, TLT and GLD, each held only while its own 12-month return is positive |

**Costs:**
- ISA/Invest: 0.15% FX plus 0.02% spread per side.
- CFD: 0.02% spread plus 6.5% a year financing on the held notional.

**Test periods:** train 2006–2014, test 2015 to November 2026.

**Score:** £ a year per £1,000 of worst drawdown.

## Results (ISA costs for the trend sleeve)

| System | £/yr train | Worst DD train | Score train | £/yr test | Worst DD test | Score test |
|---|---|---|---|---|---|---|
| IBS alone | 166 | −238 | 698 | 204 | −235 | 866 |
| **IBS + T3 diversified trend** | **364** | **−305** | **1,194** | **350** | **−319** | **1,097** |
| IBS + T1 QQQ 10-month average | 383 | −535 | 717 | 462 | −585 | 790 |
| IBS + T2 dual momentum | 440 | −711 | 619 | 411 | −849 | 484 |
| IBS + buy & hold QQQ | 439 | −1,157 | 380 | 577 | −723 | 797 |
| T3 alone | 198 | −223 | 889 | 146 | −258 | 566 |

With CFD costs instead, IBS + T3 scores 847 and 794, so most of the gain disappears.

## Why it works

- **The two systems are nearly uncorrelated.** Monthly P&L correlation with IBS is about +0.17 for T3 and +0.03 for T1.
- **IBS makes money in crashes, when buying dips pays.** IBS returns over each window:

  | Period | IBS |
  |---|---|
  | 2008 | +£625 |
  | Covid, 2020 | +£282 |
  | 2022 | +£108 |
  | 2025 | +£116 |

- **Trend-following has the opposite profile.** It earns in long steady trends and gives some back in fast crashes, such as Covid at −£27 for T3 and −£342 for T1.
- **T3 is the most diversified version.** It holds three asset types, and sits in cash about 31% of the time.

## Caveats

- **Three trend versions were tried.** The best one was the most diversified, which is also the version most supported by published research. Even so, picking it slightly flatters the result.
- **T3 alone weakened in 2015–26**, with its score falling from 889 to 566, because bonds collapsed in 2022. Its value is as a partner to IBS, not as a system on its own.
- **UK accounts can't buy US ETFs.** You'd use UCITS equivalents such as EQQQ, IDTL and SGLN. These add GBP/USD currency swings that the test didn't model.
- **Interest on idle cash wasn't counted**, which is conservative.
- **About 3 trades a year**, each one a month-end rebalance.

## Verdict

A sensible next step, though not a certainty: run IBS (CFD, £2,000 per trade) **plus** T3 in an ISA with about £2,000. Paper-track T3 for a few months-ends first, or start it at half size.
