import math

import pandas as pd
import pytest

from ibs_trader.config import ConfigError, config_from_dict
from ibs_trader.config import StrategyConfig as _SC
from ibs_trader.strategy import FLAT, LONG, SHORT, add_indicators, compute_ibs, decide

from .conftest import base_cfg, make_bars


def StrategyConfig(**kw):  # noqa: N802 - these tests cover the classic rule
    return _SC(rule="classic", **kw)


def test_compute_ibs_basic_and_zero_range():
    df = make_bars([(10, 0, 2), (10, 0, 10), (5, 5, 5)])
    assert compute_ibs(df).tolist() == pytest.approx([0.2, 1.0, 0.5])


def row(ibs, close=100.0, prev_high=101.0, prev_low=99.0, **kw):
    return {"ibs": ibs, "Close": close, "prev_high": prev_high, "prev_low": prev_low, **kw}


def test_long_entry_and_flat():
    cfg = StrategyConfig()
    assert decide(row(0.1), FLAT, 0, cfg).target == LONG
    assert decide(row(0.2), FLAT, 0, cfg).target == FLAT  # strict <
    assert decide(row(0.9), FLAT, 0, cfg).target == FLAT  # no shorts by default


def test_long_exit_rules():
    cfg = StrategyConfig()
    assert decide(row(0.5), LONG, 1, cfg).target == LONG
    assert decide(row(0.85), LONG, 1, cfg).target == FLAT
    d = decide(row(0.5, close=102, prev_high=101), LONG, 1, cfg)
    assert d.target == FLAT and "previous high" in d.summary()
    cfg2 = StrategyConfig(exit_on_close_above_prev_high=False)
    assert decide(row(0.5, close=102, prev_high=101), LONG, 1, cfg2).target == LONG


def test_max_hold():
    cfg = StrategyConfig(max_hold_days=3)
    assert decide(row(0.5), LONG, 2, cfg).target == LONG
    assert decide(row(0.5), LONG, 3, cfg).target == FLAT


def test_trend_filter_blocks_entries_below_sma():
    cfg = StrategyConfig(trend_sma=200)
    assert decide(row(0.1, close=100, sma=110), FLAT, 0, cfg).target == FLAT
    assert decide(row(0.1, close=100, sma=90), FLAT, 0, cfg).target == LONG
    assert decide(row(0.1, close=100, sma=math.nan), FLAT, 0, cfg).target == FLAT  # warm-up


def test_band_filter():
    cfg = StrategyConfig(band_filter=True)
    assert decide(row(0.1, close=100, band_lower=99), FLAT, 0, cfg).target == FLAT
    assert decide(row(0.1, close=98, band_lower=99), FLAT, 0, cfg).target == LONG


def test_short_side_and_reversal():
    cfg = StrategyConfig(allow_short=True)
    assert decide(row(0.9), FLAT, 0, cfg).target == SHORT
    assert decide(row(0.5), SHORT, 1, cfg).target == SHORT
    assert decide(row(0.1), SHORT, 1, cfg).target == LONG  # exit short + enter long
    assert decide(row(0.5, close=98, prev_low=99), SHORT, 1, cfg).target == FLAT
    assert decide(row(0.9), LONG, 1, cfg).target == SHORT  # exit long + enter short


def test_indicators_columns():
    df = make_bars([(101, 99, 100)] * 30)
    ind = add_indicators(df, StrategyConfig(trend_sma=5, band_filter=True))
    for col in ("ibs", "prev_high", "prev_low", "sma", "band_lower", "band_upper"):
        assert col in ind
    assert ind["band_lower"].iloc[-1] == pytest.approx(101 - 2.5 * 2)


def test_config_validation():
    with pytest.raises(ConfigError, match="allow_short"):
        config_from_dict(base_cfg(execution={"mode": "trading212"}, strategy={"rule": "classic", "allow_short": True}))
    with pytest.raises(ConfigError, match="long only"):
        config_from_dict(base_cfg(strategy={"rule": "app", "allow_short": True}))
    with pytest.raises(ConfigError, match="unknown key"):
        config_from_dict(base_cfg(strategy={"entry_ibs": 0.1}))
    with pytest.raises(ConfigError):
        config_from_dict(base_cfg(strategy={"entry_ibs_below": 0.9, "exit_ibs_above": 0.5}))
