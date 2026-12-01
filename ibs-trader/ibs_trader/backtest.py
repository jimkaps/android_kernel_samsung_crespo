"""Daily-bar backtester that replays the live `decide()` logic bar by bar.

Assumptions (state them when you quote results):
  * Each day's decision and fill use that day's bar. Pass `snap` (the ~15:50 snapshot of each
    day, built from 1-minute data with `data.decision_bars`) to decide and fill at the real
    decision time; without it, decisions and fills use the 16:00 close, which overstates the
    app rule's profit (by ~25% in the trading-analysis research).
  * cost_bps_per_side is charged on every unit of turnover (spread + slippage + commission).
  * CFD overnight financing is charged per calendar night held (weekends count 3x).
  * fx_fee_on_pnl is charged on each trade's absolute P&L (GBP account trading a USD CFD).
  * Trade returns are per unit of exposure (fixed size per trade, not compounding), like the
    trading-analysis reports; the equity curve compounds the daily returns.
"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from .config import BacktestConfig, StrategyConfig
from .strategy import FLAT, LONG, SHORT, add_indicators, decide

_SIGN = {FLAT: 0.0, LONG: 1.0, SHORT: -1.0}


@dataclass
class Trade:
    side: str
    entry_date: pd.Timestamp
    entry_price: float
    exit_date: pd.Timestamp | None = None
    exit_price: float | None = None
    bars_held: int = 0
    gross_return: float | None = None
    net_return: float | None = None


@dataclass
class BacktestResult:
    equity: pd.Series
    position: pd.Series
    daily_returns: pd.Series
    trades: list[Trade]
    metrics: dict = field(default_factory=dict)
    money: dict | None = None

    def trades_frame(self) -> pd.DataFrame:
        return pd.DataFrame([t.__dict__ for t in self.trades])


def run_backtest(
    df: pd.DataFrame,
    scfg: StrategyConfig,
    bcfg: BacktestConfig | None = None,
    start: str | None = None,
    end: str | None = None,
    snap: pd.DataFrame | None = None,
) -> BacktestResult:
    bcfg = bcfg or BacktestConfig(start=None)
    ind = add_indicators(df, scfg, snap)  # indicators use history before `start` as warm-up
    ind = ind.dropna(subset=["Close"])
    if start:
        ind = ind[ind.index >= pd.Timestamp(start)]
    if end:
        ind = ind[ind.index <= pd.Timestamp(end)]
    if len(ind) < 3:
        raise ValueError("not enough bars to backtest")

    rows = ind.to_dict("records")
    dates = ind.index
    close = ind["Close"].to_numpy(dtype=float)
    n = len(rows)

    pos = np.zeros(n)
    trades: list[Trade] = []
    side, entry_i = FLAT, 0
    for i, row in enumerate(rows):
        held = i - entry_i if side != FLAT else 0
        target = decide(row, side, held, scfg).target
        if target != side:
            if side != FLAT:
                t = trades[-1]
                t.exit_date, t.exit_price, t.bars_held = dates[i], close[i], i - entry_i
            if target != FLAT:
                trades.append(Trade(target, dates[i], close[i]))
                entry_i = i
            side = target
        pos[i] = _SIGN[side]

    # position decided at bar i earns the move from price i to price i+1
    price_ret = np.zeros(n)
    price_ret[1:] = close[1:] / close[:-1] - 1.0
    gross = np.zeros(n)
    gross[1:] = pos[:-1] * price_ret[1:]

    turnover = np.abs(np.diff(np.concatenate([[0.0], pos])))
    cost = turnover * bcfg.cost_bps_per_side / 1e4

    gap_days = np.zeros(n)
    gap_days[1:] = (dates[1:] - dates[:-1]).days
    held_prev = pos[:-1]
    fin_rate = np.where(held_prev > 0, bcfg.long_financing_annual,
                        np.where(held_prev < 0, bcfg.short_financing_annual, 0.0))
    financing = np.zeros(n)
    financing[1:] = fin_rate * gap_days[1:] / 365.0

    net = gross - cost - financing

    idx = {d: k for k, d in enumerate(dates)}
    side_cost = bcfg.cost_bps_per_side / 1e4
    for t in trades:
        i0 = idx[t.entry_date]
        i1 = idx[t.exit_date] if t.exit_date is not None else n - 1
        t.bars_held = i1 - i0
        g = _SIGN[t.side] * (close[i1] / t.entry_price - 1.0)
        nights = (dates[i1] - dates[i0]).days
        rate = bcfg.long_financing_annual if t.side == LONG else bcfg.short_financing_annual
        fx = abs(g) * bcfg.fx_fee_on_pnl
        t.gross_return = g
        t.net_return = g - fx - 2 * side_cost - rate * nights / 365.0
        if t.exit_date is not None:
            net[i1] -= fx

    equity = pd.Series(np.cumprod(1.0 + net), index=dates, name="equity")
    res = BacktestResult(
        equity=equity,
        position=pd.Series(pos, index=dates, name="position"),
        daily_returns=pd.Series(net, index=dates, name="ret"),
        trades=trades,
    )
    res.metrics = compute_metrics(res, close)
    if bcfg.exposure:
        res.money = money_report(res, bcfg.exposure)
    return res


def compute_metrics(res: BacktestResult, close: np.ndarray) -> dict:
    eq, r = res.equity, res.daily_returns
    years = max((eq.index[-1] - eq.index[0]).days / 365.25, 1e-9)
    total = float(eq.iloc[-1] - 1.0)
    cagr = float(eq.iloc[-1] ** (1 / years) - 1.0) if eq.iloc[-1] > 0 else -1.0
    std = float(r.std(ddof=0))
    sharpe = float(r.mean() / std * np.sqrt(252)) if std > 0 else 0.0
    dd = eq / eq.cummax() - 1.0
    closed = [t for t in res.trades if t.exit_date is not None]
    rets = np.array([t.net_return for t in closed]) if closed else np.array([])
    wins, losses = rets[rets > 0], rets[rets <= 0]
    bh_total = close[-1] / close[0]
    t_stat = float(rets.mean() / rets.std(ddof=1) * np.sqrt(len(rets))) if len(rets) > 2 and rets.std(ddof=1) > 0 else 0.0
    return {
        "start": eq.index[0].date().isoformat(),
        "end": eq.index[-1].date().isoformat(),
        "years": round(years, 2),
        "total_return": total,
        "cagr": cagr,
        "annual_vol": std * np.sqrt(252),
        "sharpe": sharpe,
        "max_drawdown": float(dd.min()),
        "exposure": float((res.position != 0).mean()),
        "trades": len(closed),
        "trades_per_year": len(closed) / years,
        "win_rate": float(len(wins) / len(rets)) if len(rets) else 0.0,
        "avg_trade": float(rets.mean()) if len(rets) else 0.0,
        "t_stat": t_stat,
        "avg_bars_held": float(np.mean([t.bars_held for t in closed])) if closed else 0.0,
        "profit_factor": float(wins.sum() / -losses.sum()) if len(losses) and losses.sum() < 0 else float("inf"),
        "buy_hold_cagr": float(bh_total ** (1 / years) - 1.0),
    }


def money_report(res: BacktestResult, exposure: float) -> dict:
    """P&L in account currency at a fixed position value per trade (no compounding)."""
    closed = [t for t in res.trades if t.exit_date is not None]
    if not closed:
        return {"exposure": exposure, "per_year": pd.Series(dtype=float), "total": 0.0, "per_year_avg": 0.0,
                "max_drawdown": 0.0, "worst_trade": 0.0, "best_trade": 0.0, "years_positive": "0/0"}
    pnl = pd.Series([exposure * t.net_return for t in closed], index=pd.DatetimeIndex([t.exit_date for t in closed]))
    eq = pd.concat([pd.Series([0.0]), pnl.reset_index(drop=True)]).cumsum()
    per_year = pnl.groupby(pnl.index.year).sum()
    years = res.metrics["years"]
    return {
        "exposure": exposure,
        "per_year": per_year,
        "total": float(pnl.sum()),
        "per_year_avg": float(pnl.sum() / years),
        "max_drawdown": float((eq - eq.cummax()).min()),
        "worst_trade": float(pnl.min()),
        "best_trade": float(pnl.max()),
        "years_positive": f"{int((per_year > 0).sum())}/{len(per_year)}",
    }


def format_metrics(m: dict, money: dict | None = None, currency: str = "£") -> str:
    pct = lambda x: f"{x * 100:6.2f}%"  # noqa: E731
    lines = [
        f"Period          {m['start']} -> {m['end']} ({m['years']} yrs)",
        f"Trades          {m['trades']:6d}   ({m['trades_per_year']:.0f} a year, avg {m['avg_bars_held']:.2f} days held)",
        f"Win rate        {pct(m['win_rate'])}",
        f"Avg trade (net) {pct(m['avg_trade'])}   t-stat {m['t_stat']:.1f}",
        f"Profit factor   {m['profit_factor']:6.2f}",
        f"Time in market  {pct(m['exposure'])}",
    ]
    if money:
        e = money["exposure"]
        lines += [
            f"At {currency}{e:,.0f} a trade:",
            f"  per year      {currency}{money['per_year_avg']:,.0f}   (total {currency}{money['total']:,.0f})",
            f"  worst drawdown {currency}{money['max_drawdown']:,.0f}   worst trade {currency}{money['worst_trade']:,.0f}",
            f"  years positive {money['years_positive']}",
            "  by year: " + ", ".join(f"{y} {currency}{v:,.0f}" for y, v in money["per_year"].round().items()),
        ]
    lines += [
        "Fully invested (compounding):",
        f"  CAGR {pct(m['cagr']).strip()} (buy & hold {pct(m['buy_hold_cagr']).strip()}), "
        f"max drawdown {pct(m['max_drawdown']).strip()}, Sharpe {m['sharpe']:.2f}",
    ]
    return "\n".join(lines)
