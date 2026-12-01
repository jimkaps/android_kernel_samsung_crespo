"""IBS (Internal Bar Strength) mean-reversion rules.

    IBS = (Close - Low) / (High - Low)          0 = closed on the low, 1 = closed on the high

Liquid equity indices tend to bounce the day after closing near their low (low IBS) and to
give back gains after closing near their high (high IBS). The classic rule set is:

    * buy at the close when IBS < 0.2
    * sell at the close when IBS > 0.8, or when the close is above yesterday's high

Everything in this module is pure and works on one daily bar at a time, so the backtester
and the live runner call exactly the same `decide()` function.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Mapping

import pandas as pd

from .config import StrategyConfig

FLAT, LONG, SHORT = "flat", "long", "short"


def compute_ibs(df: pd.DataFrame) -> pd.Series:
    rng = df["High"] - df["Low"]
    ibs = (df["Close"] - df["Low"]) / rng.where(rng > 0)
    return ibs.fillna(0.5).clip(0.0, 1.0)  # zero-range bar -> neutral


def add_indicators(df: pd.DataFrame, cfg: StrategyConfig) -> pd.DataFrame:
    out = df.copy()
    out["ibs"] = compute_ibs(out)
    out["prev_high"] = out["High"].shift(1)
    out["prev_low"] = out["Low"].shift(1)
    if cfg.trend_sma:
        out["sma"] = out["Close"].rolling(cfg.trend_sma).mean()
    if cfg.band_filter:
        avg_range = (out["High"] - out["Low"]).rolling(cfg.band_range_lookback).mean()
        out["band_lower"] = out["High"].rolling(cfg.band_high_lookback).max() - cfg.band_mult * avg_range
        out["band_upper"] = out["Low"].rolling(cfg.band_high_lookback).min() + cfg.band_mult * avg_range
    return out


def warmup_bars(cfg: StrategyConfig) -> int:
    n = 2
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


def decide(row: Mapping, side: str, bars_held: int, cfg: StrategyConfig) -> Decision:
    """Decide the position to hold after the close of `row` (a bar with indicators).

    `bars_held` is the number of bars since entry (0 on the entry bar itself).
    """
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
