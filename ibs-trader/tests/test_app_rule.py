"""The default rule must match the IBS Assistant app (android_app core/Market.kt + Engine.kt) exactly."""
import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from ibs_trader.backtest import run_backtest
from ibs_trader.config import BacktestConfig, StrategyConfig
from ibs_trader.data import decision_bars
from ibs_trader.strategy import FLAT, LONG, add_indicators, decide, rsi_live

from .conftest import make_bars

FIX = Path(__file__).parent / "fixtures"
APP = StrategyConfig()  # rule="app" is the default


def test_signal_matches_app_on_its_own_test_data():
    """Same Yahoo response the app's CoreTest uses; expected values come from that test."""
    body = json.loads((FIX / "yahoo_qqq_6mo.json").read_text())["chart"]["result"][0]
    exp = json.loads((FIX / "expected_signal.json").read_text())
    q, meta = body["indicators"]["quote"][0], body["meta"]
    ny = "America/New_York"
    dates = pd.to_datetime(body["timestamp"], unit="s", utc=True).tz_convert(ny).normalize().tz_localize(None)
    bars = pd.DataFrame({"Open": q["open"], "High": q["high"], "Low": q["low"], "Close": q["close"]}, index=dates)
    bars = bars.dropna(subset=["High", "Low", "Close"])
    bars = bars[bars.High > bars.Low]
    today = pd.Timestamp(meta["regularMarketTime"], unit="s", tz="UTC").tz_convert(ny).normalize().tz_localize(None)
    past = bars[bars.index < today]
    live = pd.DataFrame({"Open": [np.nan], "High": [meta["regularMarketDayHigh"]], "Low": [meta["regularMarketDayLow"]],
                         "Close": [meta["regularMarketPrice"]]}, index=pd.DatetimeIndex([today]))
    row = add_indicators(pd.concat([past, live]), APP).iloc[-1]

    assert today.date().isoformat() == exp["today"]
    assert len(past) == exp["n_past"]
    assert row["ibs"] == pytest.approx(exp["ibs_today"], abs=6e-4)
    assert row["ibs_prev"] == pytest.approx(exp["ibs_yesterday"], abs=6e-4)
    assert row["rsi2"] == pytest.approx(exp["rsi2"], abs=0.06)
    # IBS 0.109 (not < 0.10), yesterday 0.48, RSI 10.8 (not < 10): no signal that day
    assert decide(row, FLAT, 0, APP).target == FLAT


def test_rsi_live_equals_pandas_ewm_when_no_snapshot():
    c = pd.Series(np.random.default_rng(1).normal(0, 1, 200).cumsum() + 100)
    ch = c.diff()
    up = ch.clip(lower=0).ewm(alpha=0.5, adjust=True).mean()
    dn = (-ch.clip(upper=0)).ewm(alpha=0.5, adjust=True).mean()
    ref = 100 - 100 / (1 + up / dn)
    assert np.allclose(rsi_live(c, c, 0.5).iloc[1:], ref.iloc[1:])


def row(ibs, prev=0.5, rsi=50.0, weekday=1, close=100.0):
    return {"ibs": ibs, "ibs_prev": prev, "rsi2": rsi, "weekday": weekday, "Close": close}


@pytest.mark.parametrize("r,expected", [
    (row(0.25, prev=0.25), LONG),          # double IBS < 0.30
    (row(0.25, prev=0.35), FLAT),          # only today low
    (row(0.09), LONG),                     # single IBS < 0.10
    (row(0.10), FLAT),                     # strict <
    (row(0.6, rsi=9.9), LONG),             # RSI(2) < 10
    (row(0.09, weekday=4), FLAT),          # never buy on Friday
])
def test_app_entries(r, expected):
    assert decide(r, FLAT, 0, APP).target == expected


def test_app_exits():
    assert decide(row(0.5), LONG, 1, APP).target == FLAT                  # sell next close
    assert decide(row(0.05), LONG, 1, APP).target == LONG                 # fires again: keep holding
    d = decide(row(0.05, weekday=4), LONG, 1, APP)                        # Friday: always sell
    assert d.target == FLAT and "Friday" in d.summary()


def test_app_backtest_hold_while_signal_repeats_and_friday_exit():
    # Mon..Fri: Mon IBS .05 (buy), Tue .05 (hold), Wed .5 (sell); Thu .05 (buy), Fri .05 (Friday -> sell)
    neutral = [(101.0, 99.0, 100.0)] * 35
    days = [(101.0, 99.0, 99.1), (101.0, 99.0, 99.1), (101.0, 99.0, 100.0), (101.0, 99.0, 99.1), (101.0, 99.0, 99.1)]
    df = make_bars(neutral + days, dates=pd.bdate_range(end="2026-11-20", periods=40))  # ends Friday
    res = run_backtest(df, APP, BacktestConfig(start=None, cost_bps_per_side=0, long_financing_annual=0,
                                               fx_fee_on_pnl=0, exposure=None))
    t = [(x.entry_date.day_name(), x.exit_date.day_name(), x.bars_held) for x in res.trades]
    assert t == [("Monday", "Wednesday", 2), ("Thursday", "Friday", 1)]


def test_cfd_cost_model_matches_trading_analysis():
    """research/cfd_manual.py: gbp = gross - |gross|*0.5% - E*(0.01%+0.01%) - E*6.5%/365*nights."""
    df = make_bars([(101.0, 99.0, 100.0)] * 35 + [(101.0, 99.0, 99.1), (101.0, 99.0, 100.6)],
                   dates=pd.bdate_range(end="2026-11-18", periods=37))  # buy Mon, sell Tue
    res = run_backtest(df, APP, BacktestConfig(start=None))  # defaults = the CFD model, £2,000
    gross = 100.6 / 99.1 - 1
    expected = 2000 * (gross - abs(gross) * 0.005 - 0.0002 - 0.065 / 365 * 1)
    assert res.money["total"] == pytest.approx(expected)


def _minutes(day: str, path: list[tuple[str, float]]) -> pd.DataFrame:
    """Build 1-minute bars for one NY day by linear interpolation between (HH:MM, price) points."""
    tz = "America/New_York"
    idx = pd.date_range(f"{day} 09:30", f"{day} 15:59", freq="1min", tz=tz)
    knots = pd.Series({pd.Timestamp(f"{day} {t}", tz=tz): p for t, p in path})
    px = knots.reindex(knots.index.union(idx)).interpolate("time").reindex(idx)
    return pd.DataFrame({"Open": px, "High": px + 0.01, "Low": px - 0.01, "Close": px}).tz_convert("UTC")


def test_decision_bars_use_prices_up_to_the_decision_time():
    m = _minutes("2026-11-30", [("09:30", 100), ("12:00", 90), ("15:50", 92), ("15:59", 99)])
    full, snap = decision_bars(m, "XNYS", 10)
    assert full.Close.iloc[0] == pytest.approx(99.0, abs=0.02)   # 15:59 bar close
    assert snap.Close.iloc[0] == pytest.approx(92.0, abs=0.05)   # close of the 15:49 bar
    assert snap.High.iloc[0] == pytest.approx(100.01) and snap.Low.iloc[0] == pytest.approx(89.99)
    ibs_snap = (snap.Close - snap.Low) / (snap.High - snap.Low)
    ibs_full = (full.Close - full.Low) / (full.High - full.Low)
    assert ibs_snap.iloc[0] < 0.3 < ibs_full.iloc[0]               # the late rally hides the signal at 16:00


def test_half_day_decision_time():
    tz = "America/New_York"
    idx = pd.date_range("2026-11-27 09:30", "2026-11-27 12:59", freq="1min", tz=tz)  # 13:00 close
    m = pd.DataFrame({"Open": 1.0, "High": 2.0, "Low": 0.5, "Close": np.linspace(1, 2, len(idx))}, index=idx).tz_convert("UTC")
    full, snap = decision_bars(m, "XNYS", 10)
    assert snap.Close.iloc[0] == pytest.approx(m.Close.iloc[-11])  # 12:49 bar
