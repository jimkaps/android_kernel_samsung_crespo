import numpy as np
import pandas as pd
import pytest

from ibs_trader.backtest import format_metrics, run_backtest
from ibs_trader.config import BacktestConfig as _BC
from ibs_trader.config import StrategyConfig as _SC

from .conftest import make_bars


def StrategyConfig(**kw):  # noqa: N802 - classic rule, no-cost defaults for these mechanics tests
    return _SC(rule="classic", **kw)


def BacktestConfig(**kw):  # noqa: N802
    base = dict(start=None, long_financing_annual=0.0, fx_fee_on_pnl=0.0, exposure=None)
    return _BC(**{**base, **kw})


def test_single_trade_round_trip():
    df = make_bars([
        (10.0, 9.0, 9.5),   # IBS .5
        (10.0, 9.0, 9.1),   # IBS .1 -> buy at 9.1
        (9.8, 9.0, 9.7),    # IBS .875 -> sell at 9.7
        (9.8, 9.6, 9.7),
    ])
    res = run_backtest(df, StrategyConfig(), BacktestConfig(start=None, cost_bps_per_side=0))
    assert len(res.trades) == 1
    t = res.trades[0]
    assert (t.entry_price, t.exit_price, t.bars_held) == (9.1, 9.7, 1)
    assert t.gross_return == pytest.approx(9.7 / 9.1 - 1)
    assert res.equity.iloc[-1] == pytest.approx(9.7 / 9.1)
    assert res.position.tolist() == [0, 1, 0, 0]


def test_costs_and_weekend_financing():
    dates = pd.to_datetime(["2026-11-19", "2026-11-20", "2026-11-23", "2026-11-24"])  # Thu Fri Mon Tue
    df = make_bars([(10, 9, 9.5), (10, 9, 9.1), (9.8, 9.0, 9.7), (9.8, 9.6, 9.7)], dates=dates)
    b = BacktestConfig(start=None, cost_bps_per_side=10, long_financing_annual=0.0365)
    res = run_backtest(df, StrategyConfig(), b)
    gross = 9.7 / 9.1 - 1
    # entry cost on Fri, then Fri->Mon (3 nights financing) and exit cost on Mon
    expected = (1 - 0.001) * (1 + gross - 0.001 - 0.0365 * 3 / 365)
    assert res.equity.iloc[-1] == pytest.approx(expected)


def test_random_walk_runs_and_reports():
    rng = np.random.default_rng(0)
    n = 1500
    close = 100 * np.exp(np.cumsum(rng.normal(0, 0.01, n)))
    high = close * (1 + rng.uniform(0, 0.01, n))
    low = close * (1 - rng.uniform(0, 0.01, n))
    df = pd.DataFrame({"Open": close, "High": high, "Low": low, "Close": close},
                      index=pd.bdate_range("2015-01-01", periods=n))
    res = run_backtest(df, StrategyConfig(allow_short=True, trend_sma=50), BacktestConfig(start="2015-06-01"))
    m = res.metrics
    assert m["trades"] > 10
    assert 0 <= m["exposure"] <= 1
    assert m["max_drawdown"] <= 0
    assert "Sharpe" in format_metrics(m)
    assert set(np.unique(res.position)) <= {-1.0, 0.0, 1.0}
