from __future__ import annotations

import pandas as pd
import pytest

from ibs_trader.config import config_from_dict


def make_bars(rows, end: str | None = None, dates=None) -> pd.DataFrame:
    """rows: list of (high, low, close). Open = previous close."""
    if dates is None:
        dates = pd.bdate_range(end=end or "2026-11-27", periods=len(rows))
    hi, lo, cl = zip(*rows)
    op = [cl[0], *cl[:-1]]
    return pd.DataFrame({"Open": op, "High": hi, "Low": lo, "Close": cl}, index=pd.DatetimeIndex(dates))


class FakeData:
    """DataProvider stub: history of neutral bars + a configurable bar for each session."""

    def __init__(self, today_bars: dict[str, tuple[float, float, float]], lag_minutes: float = 1.0, history=None):
        self.today_bars = today_bars
        self.lag = lag_minutes
        self.history = history if history is not None else make_bars([(101.0, 99.0, 100.0)] * 40, end="2026-11-25")
        self.calls = 0
        self.now: pd.Timestamp | None = None

    def daily_bars(self, symbol, start=None):
        return self.history

    def live_bars(self, symbol, session, tz):
        self.calls += 1
        key = pd.Timestamp(session).date().isoformat()
        hist = self.history[self.history.index < session]
        # sessions processed earlier in a test become history
        extra = [(pd.Timestamp(k), v) for k, v in sorted(self.today_bars.items()) if pd.Timestamp(k) < session]
        if extra:
            hist = pd.concat([hist, make_bars([v for _, v in extra], dates=[k for k, _ in extra])])
        h, l, c = self.today_bars[key]
        today = pd.DataFrame({"Open": [c], "High": [h], "Low": [l], "Close": [c]}, index=pd.DatetimeIndex([session]))
        last = (self.now or pd.Timestamp.now(tz="UTC")) - pd.Timedelta(minutes=self.lag)
        return pd.concat([hist, today]), last

    def fx_rate(self, a, b):
        return 1.0 if a == b else 0.8  # USD -> GBP (GBPUSD 1.25)

    def last_price(self, symbol):
        self.price_calls = getattr(self, "price_calls", 0) + 1
        return 20_000.0


def base_cfg(**over) -> dict:
    cfg = {
        "instruments": [
            {"name": "SP500", "data_symbol": "^GSPC", "broker_symbol": "US500", "calendar": "XNYS",
             "currency": "USD", "allocation": 1.0, "quantity_decimals": 2}
        ],
        "strategy": {"rule": "classic"},
        "execution": {"mode": "paper", "minutes_before_close": 10, "order_cutoff_minutes": 2},
        "paper": {"starting_cash": 10_000, "account_currency": "USD"},
        "notify": {"daily_summary": True},
    }
    for k, v in over.items():
        if isinstance(v, dict) and isinstance(cfg.get(k), dict):
            cfg[k] = {**cfg[k], **v}
        else:
            cfg[k] = v
    return cfg


@pytest.fixture
def cfg_factory():
    return lambda **over: config_from_dict(base_cfg(**over))
