import pandas as pd
import pytest

from ibs_trader.brokers import ManualBroker, OrderResult, PaperBroker
from ibs_trader.brokers.base import Broker
from ibs_trader.notify import Notifier
from ibs_trader.runner import Runner, next_window_start, session_window
from ibs_trader.scheduler import run_daemon
from ibs_trader.state import StateStore

from .conftest import FakeData

LOW = (101.0, 99.0, 99.2)    # IBS 0.10
HIGH = (101.0, 99.0, 100.8)  # IBS 0.90
MID = (100.6, 99.6, 100.1)   # IBS 0.50, close below prev high

MON = "2026-11-30"
TUE = "2026-12-01"


def ts(s):
    return pd.Timestamp(s, tz="UTC")


class Env:
    def __init__(self, tmp_path, cfg, broker=None, data=None):
        self.cfg = cfg
        self.data = data or FakeData({MON: LOW, TUE: HIGH})
        self.state = StateStore(tmp_path / "state.json")
        self.broker = broker or PaperBroker(tmp_path / "paper.json", 10_000, "USD")
        self.notifier = Notifier(cfg.notify, enabled=False)
        self.now = ts(f"{MON} 20:52")

    def runner(self, dry_run=False):
        def clock():
            self.data.now = self.now
            return self.now
        return Runner(self.cfg, self.broker, self.data, self.notifier, self.state, clock=clock, dry_run=dry_run)

    def run(self, **kw):
        dry = kw.pop("dry_run", False)
        (r,) = self.runner(dry_run=dry).run(**kw)
        return r


def test_window_regular_holiday_and_half_day(cfg_factory):
    cfg = cfg_factory()
    inst, ecfg = cfg.instruments[0], cfg.execution
    w = session_window(inst, ecfg, ts(f"{MON} 15:00"))
    assert (w.start, w.end, w.close) == (ts(f"{MON} 20:50"), ts(f"{MON} 20:58"), ts(f"{MON} 21:00"))
    assert session_window(inst, ecfg, ts("2026-11-26 20:52")) is None  # Thanksgiving
    half = session_window(inst, ecfg, ts("2026-11-27 15:00"))       # 13:00 ET close
    assert half.close == ts("2026-11-27 18:00")
    assert next_window_start(inst, ecfg, ts("2026-11-26 12:00")) == ts("2026-11-27 17:50")
    assert next_window_start(inst, ecfg, ts(f"{MON} 20:52")) == ts(f"{TUE} 20:50")


def test_enter_then_idempotent_then_exit(tmp_path, cfg_factory):
    env = Env(tmp_path, cfg_factory())
    r = env.run()
    assert r.status == "traded", r.message
    assert env.broker.position("US500") == pytest.approx(100.8)  # floor(10000 / 99.2, 2dp)
    st = env.state.get("SP500")
    assert st["side"] == "long" and st["entry_date"] == MON and st["last_session"] == MON

    calls = env.data.calls
    r = env.run()
    assert r.status == "skipped" and "already processed" in r.message
    assert env.data.calls == calls

    env.now = ts(f"{TUE} 20:55")
    r = env.run()
    assert r.status == "traded" and "SELL 100.8 US500 (close long)" in r.message
    assert env.broker.position("US500") == 0
    assert "entry_date" not in env.state.get("SP500")


def test_outside_window_does_not_touch_data_or_broker(tmp_path, cfg_factory):
    env = Env(tmp_path, cfg_factory())
    env.now = ts(f"{MON} 20:30")
    r = env.run()
    assert r.status == "skipped" and "outside trading window" in r.message
    assert env.data.calls == 0
    env.now = ts(f"{MON} 20:59")  # inside the 2-minute cutoff
    assert env.run().status == "skipped"


def test_no_action_day_records_session(tmp_path, cfg_factory):
    env = Env(tmp_path, cfg_factory(), data=FakeData({MON: MID}))
    r = env.run()
    assert r.status == "no_action"
    assert env.state.get("SP500")["last_session"] == MON


def test_stale_data_blocks_trading(tmp_path, cfg_factory):
    env = Env(tmp_path, cfg_factory(), data=FakeData({MON: LOW}, lag_minutes=30))
    r = env.run()
    assert r.status == "error" and "stale" in r.message
    assert env.broker.position("US500") == 0
    assert "last_session" not in env.state.get("SP500")  # allowed to retry


def test_dry_run_changes_nothing(tmp_path, cfg_factory):
    env = Env(tmp_path, cfg_factory())
    r = env.run(dry_run=True)
    assert r.status == "dry_run" and "would BUY" in r.message
    assert env.broker.position("US500") == 0
    assert env.state.get("SP500") == {}


def test_manual_mode_sends_cfd_instruction(tmp_path, cfg_factory):
    cfg = cfg_factory(execution={"mode": "manual"}, manual={"account_equity": 8000, "account_currency": "GBP"})
    broker = ManualBroker(tmp_path / "manual.json", 8000, "GBP")
    env = Env(tmp_path, cfg, broker=broker)
    r = env.run()
    assert r.status == "traded"
    msg = env.notifier.sent[0]
    assert msg.startswith("ACTION REQUIRED")
    # 8000 GBP / (99.2 USD * 0.8 GBP/USD) = 100.80 units
    assert "BUY 100.8 US500 (open long)" in msg
    assert broker.position("US500") == pytest.approx(100.8)


def test_short_reversal_in_manual_mode(tmp_path, cfg_factory):
    cfg = cfg_factory(execution={"mode": "manual"}, strategy={"allow_short": True},
                      manual={"account_equity": 9920, "account_currency": "USD"})
    broker = ManualBroker(tmp_path / "manual.json", 9920, "USD")
    env = Env(tmp_path, cfg, broker=broker)
    assert env.run().status == "traded"            # Monday: long 100
    env.now = ts(f"{TUE} 20:52")
    r = env.run()                                   # Tuesday IBS .9: close long + open short
    assert "SELL 100 US500 (close long)" in r.message and "(open short)" in r.message
    assert broker.position("US500") < 0
    assert env.state.get("SP500")["side"] == "short"


class StubBroker(Broker):
    name = "stub"
    cash_limited = True

    def __init__(self, result: OrderResult, free=500.0):
        self.result, self.free, self.orders = result, free, []

    def account_currency(self): return "USD"
    def account_equity(self): return 10_000.0
    def buying_power(self): return self.free
    def position(self, symbol): return 0.0
    def market_order(self, symbol, quantity, ref_price):
        self.orders.append(quantity)
        return self.result


def test_cash_cap_and_ambiguous_order_stops_for_the_day(tmp_path, cfg_factory):
    broker = StubBroker(OrderResult(False, "timeout", ambiguous=True), free=500.0)
    env = Env(tmp_path, cfg_factory(), broker=broker)
    r = env.run()
    assert r.status == "error"
    assert broker.orders == [pytest.approx(4.93)]  # 500 * 0.98 / 99.2 = 4.9395, floored
    assert env.state.get("SP500")["last_session"] == MON
    assert env.run().status == "skipped"           # no second attempt -> no duplicate


def test_rejected_order_can_retry(tmp_path, cfg_factory):
    broker = StubBroker(OrderResult(False, "rejected"))
    env = Env(tmp_path, cfg_factory(), broker=broker)
    assert env.run().status == "error"
    assert "last_session" not in env.state.get("SP500")


def test_daemon_runs_once_per_window(tmp_path, cfg_factory):
    env = Env(tmp_path, cfg_factory(), data=FakeData({MON: MID}))
    clock = {"t": ts(f"{MON} 20:40")}
    sleeps = []

    def sleep(s):
        sleeps.append(s)
        clock["t"] += pd.Timedelta(seconds=s)

    def make():
        env.now = clock["t"]
        return env.runner()

    run_daemon(env.cfg, make, clock=lambda: clock["t"], sleep=sleep, max_loops=4)
    assert env.data.calls == 1
    assert env.state.get("SP500")["last_session"] == MON
    assert sleeps[0] == pytest.approx(600)  # 20:40 -> 20:50 window start


def test_latest_session_window_before_open_uses_previous_session(cfg_factory):
    from ibs_trader.runner import latest_session_window

    cfg = cfg_factory()
    inst, ecfg = cfg.instruments[0], cfg.execution
    assert latest_session_window(inst, ecfg, ts(f"{TUE} 07:44")).session == pd.Timestamp(MON)
    assert latest_session_window(inst, ecfg, ts(f"{TUE} 15:00")).session == pd.Timestamp(TUE)
    assert latest_session_window(inst, ecfg, ts("2026-11-26 18:00")).session == pd.Timestamp("2026-11-25")


def test_app_rule_sizes_cfd_like_the_ibs_assistant(tmp_path, cfg_factory):
    """units = exposure_gbp x GBPUSD / index level, rounded to 0.01 (Engine.unitsFor)."""
    from .conftest import make_bars

    hist = make_bars([(101.0, 99.0, 100.0)] * 40, end="2026-11-27")
    cfg = cfg_factory(
        strategy={"rule": "app"},
        execution={"mode": "manual"},
        manual={"account_equity": 2000, "account_currency": "GBP"},
        instruments=[{"name": "US100", "data_symbol": "QQQ", "broker_symbol": "US Tech 100", "price_symbol": "^NDX",
                      "currency": "USD", "exposure": 500, "quantity_decimals": 2}],
    )
    broker = ManualBroker(tmp_path / "manual.json", 2000, "GBP")
    env = Env(tmp_path, cfg, broker=broker, data=FakeData({MON: (101.0, 99.0, 99.15)}, history=hist))  # IBS .075
    r = env.run()
    assert r.status == "traded", r.message
    msg = env.notifier.sent[0]
    # 500 * 1.25 / 20,000 = 0.03125 -> 0.03 units
    assert "BUY 0.03 US Tech 100 (open long)" in msg and "No stop, no target" in msg
    assert "^NDX 20,000.0" in msg
    assert broker.position("US Tech 100") == pytest.approx(0.03)

    env.data.today_bars[TUE] = (101.0, 99.0, 100.0)  # IBS .5, RSI high -> sell at the close
    env.now = ts(f"{TUE} 20:52")
    r = env.run()
    assert "SELL 0.03 US Tech 100 (close long)" in r.message
