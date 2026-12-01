"""Daily-bar backtester that replays the live `decide()` logic bar by bar.

Assumptions (state them when you quote results):
  * signals are computed on the full daily bar and filled at that bar's close. Live, the
    bot trades a few minutes before the close, so real fills differ slightly.
  * cost_bps_per_side is charged on every unit of turnover (spread + commission).
  * CFD overnight financing is charged per calendar day held (weekends count, as on most
    CFD platforms), using the annual rates in BacktestConfig.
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

    def trades_frame(self) -> pd.DataFrame:
        return pd.DataFrame([t.__dict__ for t in self.trades])


def run_backtest(
    df: pd.DataFrame,
    scfg: StrategyConfig,
    bcfg: BacktestConfig | None = None,
    start: str | None = None,
    end: str | None = None,
) -> BacktestResult:
    bcfg = bcfg or BacktestConfig(start=None)
    ind = add_indicators(df, scfg)  # indicators use history before `start` as warm-up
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

    # position decided at close i earns the move from close i to close i+1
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
    equity = pd.Series(np.cumprod(1.0 + net), index=dates, name="equity")

    # per-trade returns (net compounds the strategy's daily net returns over the holding window)
    idx = {d: k for k, d in enumerate(dates)}
    for t in trades:
        i0 = idx[t.entry_date]
        i1 = idx[t.exit_date] if t.exit_date is not None else n - 1
        t.bars_held = i1 - i0
        last = close[i1]
        t.gross_return = _SIGN[t.side] * (last / t.entry_price - 1.0)
        t.net_return = float(np.prod(1.0 + net[i0:i1 + 1]) - 1.0)

    res = BacktestResult(
        equity=equity,
        position=pd.Series(pos, index=dates, name="position"),
        daily_returns=pd.Series(net, index=dates, name="ret"),
        trades=trades,
    )
    res.metrics = compute_metrics(res, close)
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
        "win_rate": float(len(wins) / len(rets)) if len(rets) else 0.0,
        "avg_trade": float(rets.mean()) if len(rets) else 0.0,
        "avg_bars_held": float(np.mean([t.bars_held for t in closed])) if closed else 0.0,
        "profit_factor": float(wins.sum() / -losses.sum()) if len(losses) and losses.sum() < 0 else float("inf"),
        "buy_hold_cagr": float(bh_total ** (1 / years) - 1.0),
    }


def format_metrics(m: dict) -> str:
    pct = lambda x: f"{x * 100:6.2f}%"  # noqa: E731
    lines = [
        f"Period          {m['start']} -> {m['end']} ({m['years']} yrs)",
        f"Total return    {pct(m['total_return'])}",
        f"CAGR            {pct(m['cagr'])}    (buy & hold {pct(m['buy_hold_cagr']).strip()})",
        f"Annual vol      {pct(m['annual_vol'])}",
        f"Sharpe (rf=0)   {m['sharpe']:6.2f}",
        f"Max drawdown    {pct(m['max_drawdown'])}",
        f"Time in market  {pct(m['exposure'])}",
        f"Trades          {m['trades']:6d}",
        f"Win rate        {pct(m['win_rate'])}",
        f"Avg trade (net) {pct(m['avg_trade'])}",
        f"Avg bars held   {m['avg_bars_held']:6.2f}",
        f"Profit factor   {m['profit_factor']:6.2f}",
    ]
    return "\n".join(lines)
