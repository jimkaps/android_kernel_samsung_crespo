"""Live runner: once per trading session, a few minutes before the close, it builds today's
bar, applies the IBS rules and brings the position in line.

Safety properties:
  * does nothing outside [close - minutes_before_close, close - order_cutoff_minutes]
  * at most one round of orders per instrument per session (state file `last_session`)
  * the broker's reported position is the source of truth, re-read every run
  * refuses to add an order while one is pending, and refuses to trade on stale prices
  * an order whose outcome is unknown (e.g. timeout on submit) stops the bot for the day
    and sends an alert, rather than being resent and possibly duplicated
"""
from __future__ import annotations

import logging
import math
from dataclasses import dataclass
from typing import Callable

import pandas as pd

from .brokers.base import Broker
from .calendars import get_calendar
from .config import Config, ExecutionConfig, InstrumentConfig
from .data import DataError, DataProvider
from .notify import Notifier
from .state import StateStore
from .strategy import FLAT, LONG, SHORT, Decision, add_indicators, decide, warmup_bars

log = logging.getLogger(__name__)
EPS = 1e-9


@dataclass
class Window:
    session: pd.Timestamp  # exchange-local date (naive)
    start: pd.Timestamp    # UTC
    end: pd.Timestamp      # UTC
    close: pd.Timestamp    # UTC
    tz: str


def session_window(inst: InstrumentConfig, ecfg: ExecutionConfig, now: pd.Timestamp) -> Window | None:
    cal = get_calendar(inst.calendar)
    tz = str(cal.tz)
    session = pd.Timestamp(now.tz_convert(tz).date())
    if not cal.is_session(session):
        return None
    close = cal.session_close(session)
    return Window(
        session=session,
        start=close - pd.Timedelta(minutes=ecfg.minutes_before_close),
        end=close - pd.Timedelta(minutes=ecfg.order_cutoff_minutes),
        close=close,
        tz=tz,
    )


def latest_session_window(inst: InstrumentConfig, ecfg: ExecutionConfig, now: pd.Timestamp) -> Window:
    """Window of the session in progress, or of the last completed one (for inspection)."""
    cal = get_calendar(inst.calendar)
    session = cal.date_to_session(pd.Timestamp(now.tz_convert(str(cal.tz)).date()), direction="previous")
    if cal.session_open(session) > now:
        session = cal.previous_session(session)
    close = cal.session_close(session)
    return Window(session, close - pd.Timedelta(minutes=ecfg.minutes_before_close),
                  close - pd.Timedelta(minutes=ecfg.order_cutoff_minutes), close, str(cal.tz))


def next_window_start(inst: InstrumentConfig, ecfg: ExecutionConfig, now: pd.Timestamp) -> pd.Timestamp:
    """First trading-window start strictly after `now` (handles weekends, holidays, half days)."""
    cal = get_calendar(inst.calendar)
    session = cal.date_to_session(pd.Timestamp(now.tz_convert(str(cal.tz)).date()), direction="next")
    for _ in range(20):
        start = cal.session_close(session) - pd.Timedelta(minutes=ecfg.minutes_before_close)
        if start > now:
            return start
        session = cal.next_session(session)
    raise RuntimeError(f"no upcoming session found for {inst.calendar}")


@dataclass
class InstrumentRun:
    name: str
    status: str            # skipped | no_action | traded | dry_run | error
    message: str
    decision: Decision | None = None


def _hm(ts: pd.Timestamp) -> str:
    return ts.strftime("%H:%M")


class Runner:
    def __init__(
        self,
        cfg: Config,
        broker: Broker,
        data: DataProvider,
        notifier: Notifier,
        state: StateStore,
        clock: Callable[[], pd.Timestamp] | None = None,
        dry_run: bool = False,
    ):
        self.cfg = cfg
        self.broker = broker
        self.data = data
        self.notifier = notifier
        self.state = state
        self.clock = clock or (lambda: pd.Timestamp.now(tz="UTC"))
        self.dry_run = dry_run

    def run(self, force: bool = False, only: set[str] | None = None) -> list[InstrumentRun]:
        now = self.clock()
        results = []
        for inst in self.cfg.instruments:
            if only is not None and inst.name not in only:
                continue
            try:
                r = self._run_one(inst, now, force)
            except Exception as e:  # never let one instrument kill the loop
                log.exception("%s failed", inst.name)
                msg = f"{inst.name}: ERROR {type(e).__name__}: {e}"
                self.notifier.send(msg, important=True)
                r = InstrumentRun(inst.name, "error", msg)
            log.info("%s -> %s: %s", inst.name, r.status, r.message)
            results.append(r)
        return results

    # ------------------------------------------------------------------
    def _run_one(self, inst: InstrumentConfig, now: pd.Timestamp, force: bool) -> InstrumentRun:
        ecfg, scfg = self.cfg.execution, self.cfg.strategy
        win = session_window(inst, ecfg, now)
        if force and self.dry_run:  # inspection (`signal`): use today's bar so far, or the last full one
            win = latest_session_window(inst, ecfg, now)
        if win is None:
            return InstrumentRun(inst.name, "skipped", "market closed today")
        if not force and not (win.start <= now <= win.end):
            return InstrumentRun(inst.name, "skipped",
                                 f"outside trading window {_hm(win.start)}-{_hm(win.end)} UTC")
        session_key = win.session.date().isoformat()
        st = self.state.get(inst.name)
        if not force and st.get("last_session") == session_key:
            return InstrumentRun(inst.name, "skipped", "already processed this session")

        # ---- data & signal ------------------------------------------------
        bars, last_ts = self.data.live_bars(inst.data_symbol, win.session, win.tz)
        if bars.index[-1] != win.session:
            raise DataError(f"latest bar is {bars.index[-1].date()}, expected {session_key}")
        age = (now - last_ts).total_seconds() / 60
        if age > ecfg.max_data_staleness_minutes:
            text = f"latest {inst.data_symbol} price is {age:.0f} min old (limit {ecfg.max_data_staleness_minutes:g})"
            if not self.dry_run:
                raise DataError(text + " - not trading on stale data")
            log.warning(text)
        ind = add_indicators(bars, scfg)
        if len(ind) < warmup_bars(scfg) + 1:
            raise DataError(f"only {len(ind)} bars of history, need {warmup_bars(scfg) + 1}")
        row = ind.iloc[-1]
        price = float(row["Close"])  # signal instrument (e.g. QQQ)
        # the traded instrument's price (e.g. the US Tech 100 level for the CFD), used for sizing and fills
        inst_price = self.data.last_price(inst.price_symbol) if inst.price_symbol else price

        symbol = inst.broker_symbol
        self.broker.mark(symbol, inst_price)
        qty = self.broker.position(symbol)
        side = LONG if qty > EPS else SHORT if qty < -EPS else FLAT

        # ---- reconcile local record with the broker -------------------------
        entry = st.get("entry_date") if (side != FLAT and st.get("side") == side) else None
        if side != FLAT and entry is None:
            log.warning("%s: broker shows %s %g but no entry on record; counting holding period from today",
                        inst.name, side, qty)
            entry = session_key
            if not self.dry_run:
                self.state.update(inst.name, side=side, entry_date=entry)
        bars_held = int((ind.index > pd.Timestamp(entry)).sum()) if entry else 0

        decision = decide(row, side, bars_held, scfg)
        if decision.target == SHORT and not self.broker.can_short:
            decision = Decision(FLAT, decision.reasons + ["(shorting unavailable on this broker)"],
                                decision.ibs, decision.close)
        head = f"{inst.name} {session_key}: {inst.data_symbol} {price:,.2f}, IBS {decision.ibs:.2f}"
        if inst.price_symbol:
            head += f", {inst.price_symbol} {inst_price:,.1f}"

        if decision.target == side:
            msg = f"{head} -> no action ({decision.summary()})"
            if not self.dry_run:
                if side == FLAT:
                    self.state.update(inst.name, last_session=session_key, side=None, entry_date=None, entry_price=None)
                else:
                    self.state.update(inst.name, last_session=session_key)
                if self.cfg.notify.daily_summary:
                    self.notifier.send(msg)
            return InstrumentRun(inst.name, "no_action", msg, decision)

        # ---- plan orders --------------------------------------------------
        if self.broker.has_pending_order(symbol):
            raise RuntimeError(f"{symbol} already has a pending order at the broker; not sending another")
        planned: list[tuple[str, float]] = []
        if side != FLAT:
            planned.append(("close", -qty))
        if decision.target != FLAT:
            open_qty = self._size(inst, decision.target, inst_price)
            if abs(open_qty) < EPS:
                log.warning("%s: position size rounds to zero - entry skipped", inst.name)
            else:
                planned.append(("open", open_qty))
        if not planned:
            msg = f"{head} -> wanted {decision.target} but size rounds to 0 ({decision.summary()})"
            self.notifier.send(msg, important=True)
            return InstrumentRun(inst.name, "error", msg, decision)

        lines = [self._describe(kind, q, side, decision.target, symbol) for kind, q in planned]
        if self.dry_run:
            msg = f"[DRY RUN] {head} -> would " + "; ".join(lines) + f" ({decision.summary()})"
            self.notifier.send(msg)
            return InstrumentRun(inst.name, "dry_run", msg, decision)

        if self.broker.is_manual:
            self.notifier.send(self._manual_instruction(inst, head, lines, decision, win, planned, qty, inst_price),
                               important=True)

        # ---- execute ------------------------------------------------------
        done = []
        for kind, q in planned:
            res = self.broker.market_order(symbol, q, inst_price)
            log.info("%s %s %+g %s: %s", inst.name, kind, q, symbol, res.message)
            if not res.ok:
                if res.ambiguous:
                    self.state.update(inst.name, last_session=session_key)  # stop for today, don't risk a duplicate
                msg = (f"{head}: {kind} order {q:+g} {symbol} FAILED: {res.message}"
                       + (f" (already done: {'; '.join(done)})" if done else ""))
                self.notifier.send(msg, important=True)
                return InstrumentRun(inst.name, "error", msg, decision)
            done.append(self._describe(kind, q, side, decision.target, symbol))
            if kind == "close":
                self.state.update(inst.name, side=None, entry_date=None, entry_price=None)
            else:
                self.state.update(inst.name, side=decision.target, entry_date=session_key, entry_price=inst_price)
        self.state.update(inst.name, last_session=session_key)

        msg = f"{head} -> " + "; ".join(done) + f" ({decision.summary()})"
        if not self.broker.is_manual:
            expected = qty + sum(q for _, q in planned)
            actual = self.broker.position(symbol)
            if abs(actual - expected) > max(1e-6, abs(expected) * 1e-3):
                msg += f"\nWARNING: broker now reports {actual:g} {symbol}, expected {expected:g}"
            self.notifier.send(msg, important=True)
        return InstrumentRun(inst.name, "traded", msg, decision)

    # ------------------------------------------------------------------
    def _unit_value(self, inst: InstrumentConfig, price: float) -> float:
        """Value of one unit in account currency."""
        acct = self.broker.account_currency()
        instr_ccy = inst.currency or self.broker.instrument_currency(inst.broker_symbol) or acct
        unit_value = price * self.data.fx_rate(instr_ccy, acct)
        if unit_value <= 0:
            raise DataError(f"bad price {price} for {inst.name}")
        return unit_value

    def _size(self, inst: InstrumentConfig, target: str, price: float) -> float:
        unit_value = self._unit_value(inst, price)
        if inst.fixed_quantity is not None:
            q = inst.fixed_quantity
        elif inst.exposure is not None:
            q = inst.exposure / unit_value
        else:
            q = self.broker.account_equity() * inst.allocation / unit_value
        wanted = q
        if inst.max_order_value:
            q = min(q, inst.max_order_value / unit_value)
        if self.broker.cash_limited and target == LONG:
            q = min(q, self.broker.buying_power() * (1 - self.cfg.execution.cash_buffer) / unit_value)
        scale = 10 ** inst.quantity_decimals
        if inst.exposure is not None and inst.fixed_quantity is None and q >= wanted:
            # same as the IBS Assistant: nearest step, at least one step (units = exposure x FX / level)
            q = max(1 / scale, round(q * scale) / scale)
        else:
            q = math.floor(max(q, 0.0) * scale + 1e-9) / scale
        return q if target == LONG else -q

    @staticmethod
    def _describe(kind: str, q: float, side: str, target: str, symbol: str) -> str:
        verb = "BUY" if q > 0 else "SELL"
        what = f"close {side}" if kind == "close" else f"open {target}"
        return f"{verb} {abs(q):g} {symbol} ({what})"

    def _manual_instruction(self, inst, head, lines, decision, win, planned, qty, inst_price) -> str:
        final = qty + sum(q for _, q in planned)
        ccy = self.broker.account_currency()
        value = abs(final) * self._unit_value(inst, inst_price) if final else 0.0
        size = f"Position after this: {final:g} units ≈ {ccy} {value:,.0f}" if final else "Position after this: none"
        return "\n".join(
            [
                "ACTION REQUIRED - Trading 212 CFD account",
                f"Place now, before the close ({_hm(win.close)} UTC):",
                *[f"  - {ln}" for ln in lines],
                size + ". No stop, no target." if final > 0 and self.cfg.strategy.rule == "app" else size,
                head,
                f"Why: {decision.summary()}",
                f"The bot now assumes you hold {final:g} {inst.broker_symbol}. If you don't, run:",
                f"  ibs-trader position set {inst.name} <quantity>",
            ]
        )
