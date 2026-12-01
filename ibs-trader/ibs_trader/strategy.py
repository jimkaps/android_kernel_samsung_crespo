"""IBS (Internal Bar Strength) mean-reversion rules.

    IBS = (Close - Low) / (High - Low)          0 = closed on the low, 1 = closed on the high

Two rule sets:

* ``app`` (default): the rule from the user's research repo (jimkaps/trading-analysis,
  STRATEGIES.md #2), identical to the IBS Assistant app (android_app core/Market.kt + Engine.kt):
    - buy ~10 min before the US close if (IBS today < 0.30 and IBS yesterday < 0.30)
      or IBS today < 0.10 or RSI(2) < 10 (Wilder, alpha 0.5, today's live price as last close);
    - never buy on a Friday, and sell a held position on Friday (no weekend holds);
    - sell at the next close unless the signal fires again that day (then keep holding);
    - long only, no stop, no target.
* ``classic``: buy IBS < 0.2, sell IBS > 0.8 or close > yesterday's high, optional filters/shorts.

Everything here is pure and works one bar at a time, so the backtester and the live runner
call exactly the same `decide()`.

Decision-time bars: live, the decision uses today's high/low/last at ~15:50 New York, but
yesterday's IBS and the RSI history use full official daily bars. `add_indicators(full, cfg,
snap=...)` reproduces that in backtests when `snap` holds the 15:50 snapshot of each day.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Mapping

import numpy as np
import pandas as pd

from .config import StrategyConfig

FLAT, LONG, SHORT = "flat", "long", "short"
FRIDAY = 4


def compute_ibs(df: pd.DataFrame) -> pd.Series:
    rng = df["High"] - df["Low"]
    ibs = (df["Close"] - df["Low"]) / rng.where(rng > 0)
    return ibs.fillna(0.5).clip(0.0, 1.0)  # zero-range bar -> neutral (same as the app)


def rsi_live(full_close: pd.Series, today_close: pd.Series, alpha: float = 0.5) -> pd.Series:
    """RSI on official closes up to yesterday plus today's (possibly intraday) price.

    Same maths as the app's Rules.rsi2 and pandas ewm(alpha, adjust=True): a weighted average
    of up/down moves with weights (1-alpha)^k. When today_close == full_close this is plain RSI.
    """
    c = full_close.to_numpy(dtype=float)
    t = today_close.reindex(full_close.index).to_numpy(dtype=float)
    out = np.full(len(c), np.nan)
    k = 1.0 - alpha
    up = dn = den = 0.0
    for i in range(1, len(c)):
        ch = t[i] - c[i - 1]
        u, d, w = up * k + max(ch, 0.0), dn * k + max(-ch, 0.0), den * k + 1.0
        out[i] = 100.0 if d == 0 else 100.0 - 100.0 / (1.0 + u / d)
        ch = c[i] - c[i - 1]
        up, dn, den = up * k + max(ch, 0.0), dn * k + max(-ch, 0.0), den * k + 1.0
    return pd.Series(out, index=full_close.index)


def _live_roll(full: pd.Series, today: pd.Series, n: int, how: str) -> pd.Series:
    """Rolling stat over the last n bars where the newest bar is today's snapshot value."""
    if n <= 1:
        return today.copy()
    past = full.rolling(n - 1)
    if how == "mean":
        return (past.sum().shift(1) + today) / n
    if how == "max":
        return np.maximum(past.max().shift(1), today)
    return np.minimum(past.min().shift(1), today)


def add_indicators(df: pd.DataFrame, cfg: StrategyConfig, snap: pd.DataFrame | None = None) -> pd.DataFrame:
    """df: full daily bars. snap: optional decision-time snapshot of each day (same index).

    The returned frame's OHLC are the snapshot's (what you see and trade at decision time)."""
    full = df
    snap = full if snap is None else snap.reindex(full.index)
    out = snap.copy()
    out["ibs"] = compute_ibs(snap)
    out["ibs_prev"] = compute_ibs(full).shift(1)
    out["prev_high"] = full["High"].shift(1)
    out["prev_low"] = full["Low"].shift(1)
    out["rsi2"] = rsi_live(full["Close"], snap["Close"], cfg.rsi_alpha)
    out["weekday"] = out.index.dayofweek
    if cfg.trend_sma:
        out["sma"] = _live_roll(full["Close"], snap["Close"], cfg.trend_sma, "mean")
    if cfg.band_filter:
        rng_full, rng_snap = full["High"] - full["Low"], snap["High"] - snap["Low"]
        avg_range = _live_roll(rng_full, rng_snap, cfg.band_range_lookback, "mean")
        hh = _live_roll(full["High"], snap["High"], cfg.band_high_lookback, "max")
        ll = _live_roll(full["Low"], snap["Low"], cfg.band_high_lookback, "min")
        out["band_lower"] = hh - cfg.band_mult * avg_range
        out["band_upper"] = ll + cfg.band_mult * avg_range
    return out


def warmup_bars(cfg: StrategyConfig) -> int:
    n = 30 if cfg.rule == "app" else 2  # the app requires 30 bars of history
    if cfg.trend_sma:
        n = max(n, cfg.trend_sma)
    if cfg.band_filter:
        n = max(n, cfg.band_high_lookback, cfg.band_range_lookback)
    return n


@dataclass
class Decision:
    target: str                     # flat | long | short: the position to hold after this close
    reasons: list[str] = field(default_factory=list)
    ibs: float = math.nan
    close: float = math.nan

    def summary(self) -> str:
        return "; ".join(self.reasons) if self.reasons else "-"


def _v(row: Mapping, key: str) -> float:
    try:
        x = row[key]
    except KeyError:
        return math.nan
    return math.nan if x is None else float(x)


def _lt(a: float, b: float) -> bool:
    return not (math.isnan(a) or math.isnan(b)) and a < b


def _gt(a: float, b: float) -> bool:
    return not (math.isnan(a) or math.isnan(b)) and a > b


# ----------------------------------------------------------------------------- app rule
def app_signal(row: Mapping, cfg: StrategyConfig) -> tuple[bool, bool, list[str]]:
    """(raw signal, signal after the Friday rule, reasons)."""
    ibs, prev, rsi = _v(row, "ibs"), _v(row, "ibs_prev"), _v(row, "rsi2")
    why = []
    if _lt(ibs, cfg.double_ibs_below) and _lt(prev, cfg.double_ibs_below):
        why.append(f"IBS {ibs:.2f} and yesterday {prev:.2f} both < {cfg.double_ibs_below:g}")
    if _lt(ibs, cfg.single_ibs_below):
        why.append(f"IBS {ibs:.2f} < {cfg.single_ibs_below:g}")
    if _lt(rsi, cfg.rsi_below):
        why.append(f"RSI(2) {rsi:.1f} < {cfg.rsi_below:g}")
    raw = bool(why)
    return raw, raw and not _is_friday(row, cfg), why


def _is_friday(row: Mapping, cfg: StrategyConfig) -> bool:
    wd = _v(row, "weekday")
    return cfg.no_friday and not math.isnan(wd) and int(wd) == FRIDAY


def _decide_app(row: Mapping, side: str, cfg: StrategyConfig) -> Decision:
    ibs, close = _v(row, "ibs"), _v(row, "Close")
    raw, sig, why = app_signal(row, cfg)
    friday = raw and not sig
    info = f"IBS {ibs:.2f}, yesterday {_v(row, 'ibs_prev'):.2f}, RSI(2) {_v(row, 'rsi2'):.1f}"

    if side != FLAT:
        if sig:
            return Decision(side, ["signal fired again, keep holding: " + ", ".join(why)], ibs, close)
        why_sell = "Friday, no weekend holds: sell" if _is_friday(row, cfg) else "sell at the close"
        return Decision(FLAT, [f"{why_sell} ({info})"], ibs, close)
    if sig:
        return Decision(LONG, ["buy: " + ", ".join(why)], ibs, close)
    if friday:
        return Decision(FLAT, ["buy signal, but it's Friday (no weekend holds): " + ", ".join(why)], ibs, close)
    return Decision(FLAT, [f"no signal ({info})"], ibs, close)


# ----------------------------------------------------------------------------- classic rule
def _long_entry(row: Mapping, cfg: StrategyConfig) -> list[str] | None:
    ibs, close = _v(row, "ibs"), _v(row, "Close")
    if not _lt(ibs, cfg.entry_ibs_below):
        return None
    why = [f"IBS {ibs:.2f} < {cfg.entry_ibs_below}"]
    if cfg.trend_sma:
        sma = _v(row, "sma")
        if not _gt(close, sma):
            return None
        why.append(f"close > SMA{cfg.trend_sma}")
    if cfg.band_filter:
        band = _v(row, "band_lower")
        if not _lt(close, band):
            return None
        why.append(f"close {close:.2f} < lower band {band:.2f}")
    return why


def _short_entry(row: Mapping, cfg: StrategyConfig) -> list[str] | None:
    ibs, close = _v(row, "ibs"), _v(row, "Close")
    if not _gt(ibs, cfg.short_entry_ibs_above):
        return None
    why = [f"IBS {ibs:.2f} > {cfg.short_entry_ibs_above}"]
    if cfg.trend_sma:
        if not _lt(close, _v(row, "sma")):
            return None
        why.append(f"close < SMA{cfg.trend_sma}")
    if cfg.band_filter:
        band = _v(row, "band_upper")
        if not _gt(close, band):
            return None
        why.append(f"close {close:.2f} > upper band {band:.2f}")
    return why


def _long_exit(row: Mapping, bars_held: int, cfg: StrategyConfig) -> list[str]:
    ibs, close = _v(row, "ibs"), _v(row, "Close")
    why = []
    if _gt(ibs, cfg.exit_ibs_above):
        why.append(f"IBS {ibs:.2f} > {cfg.exit_ibs_above}")
    if cfg.exit_on_close_above_prev_high and _gt(close, _v(row, "prev_high")):
        why.append("close > previous high")
    if cfg.max_hold_days and bars_held >= cfg.max_hold_days:
        why.append(f"held {bars_held} bars (max {cfg.max_hold_days})")
    return why


def _short_exit(row: Mapping, bars_held: int, cfg: StrategyConfig) -> list[str]:
    ibs, close = _v(row, "ibs"), _v(row, "Close")
    why = []
    if _lt(ibs, cfg.short_exit_ibs_below):
        why.append(f"IBS {ibs:.2f} < {cfg.short_exit_ibs_below}")
    if cfg.short_exit_on_close_below_prev_low and _lt(close, _v(row, "prev_low")):
        why.append("close < previous low")
    if cfg.max_hold_days and bars_held >= cfg.max_hold_days:
        why.append(f"held {bars_held} bars (max {cfg.max_hold_days})")
    return why


def _decide_classic(row: Mapping, side: str, bars_held: int, cfg: StrategyConfig) -> Decision:
    ibs, close = _v(row, "ibs"), _v(row, "Close")

    def d(target: str, reasons: list[str]) -> Decision:
        return Decision(target, reasons, ibs, close)

    if side == LONG:
        exit_why = _long_exit(row, bars_held, cfg)
        if not exit_why:
            return d(LONG, [f"hold long (IBS {ibs:.2f}, {bars_held} bars)"])
        if cfg.allow_short and (why := _short_entry(row, cfg)):
            return d(SHORT, ["exit long: " + ", ".join(exit_why), "enter short: " + ", ".join(why)])
        return d(FLAT, ["exit long: " + ", ".join(exit_why)])

    if side == SHORT:
        exit_why = _short_exit(row, bars_held, cfg)
        if not exit_why:
            return d(SHORT, [f"hold short (IBS {ibs:.2f}, {bars_held} bars)"])
        if why := _long_entry(row, cfg):
            return d(LONG, ["exit short: " + ", ".join(exit_why), "enter long: " + ", ".join(why)])
        return d(FLAT, ["exit short: " + ", ".join(exit_why)])

    if why := _long_entry(row, cfg):
        return d(LONG, ["enter long: " + ", ".join(why)])
    if cfg.allow_short and (why := _short_entry(row, cfg)):
        return d(SHORT, ["enter short: " + ", ".join(why)])
    return d(FLAT, [f"stay flat (IBS {ibs:.2f})"])


def decide(row: Mapping, side: str, bars_held: int, cfg: StrategyConfig) -> Decision:
    """Decide the position to hold after the decision on `row` (a bar with indicators).

    `bars_held` is the number of bars since entry (0 on the entry bar itself).
    """
    if cfg.rule == "app":
        return _decide_app(row, side, cfg)
    return _decide_classic(row, side, bars_held, cfg)
