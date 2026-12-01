"""Configuration: a single YAML file mapped onto typed dataclasses."""
from __future__ import annotations

from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import Any

import yaml

MODES = ("paper", "manual", "trading212")


class ConfigError(ValueError):
    pass


RULES = ("app", "classic")


@dataclass
class StrategyConfig:
    # "app": the phone-app rule from trading-analysis (STRATEGIES.md #2, IBS Assistant):
    #        buy if (IBS < 0.30 today and yesterday) or IBS < 0.10 or RSI(2) < 10, never on a
    #        Friday; sell at the next close unless the signal fires again. Long only, no stop.
    # "classic": textbook IBS (buy IBS < 0.2, sell IBS > 0.8 or close > yesterday's high).
    rule: str = "app"
    # --- app rule ----------------------------------------------------------
    double_ibs_below: float = 0.30        # IBS today AND yesterday below this
    single_ibs_below: float = 0.10        # or IBS today below this
    rsi_below: float = 10.0               # or RSI(2) below this
    rsi_alpha: float = 0.5                # Wilder smoothing for RSI(2), as in the app
    no_friday: bool = True                # never buy on Friday, sell any position on Friday
    # --- classic rule: long side -------------------------------------------
    entry_ibs_below: float = 0.2          # buy at the close when IBS < this
    exit_ibs_above: float = 0.8           # sell at the close when IBS > this
    exit_on_close_above_prev_high: bool = True  # ...or when close > yesterday's high
    max_hold_days: int = 0                # force exit after N bars (0 = off)
    # --- optional entry filters -----------------------------------------
    trend_sma: int = 0                    # longs need close > SMA(n), shorts close < SMA(n); 0 = off
    band_filter: bool = False             # longs need close < highest_high(h) - mult * avg_range(r)
    band_high_lookback: int = 10
    band_range_lookback: int = 25
    band_mult: float = 2.5
    # --- short side (CFD / paper only) ----------------------------------
    allow_short: bool = False
    short_entry_ibs_above: float = 0.8
    short_exit_ibs_below: float = 0.2
    short_exit_on_close_below_prev_low: bool = True


@dataclass
class InstrumentConfig:
    name: str                             # your label, used in logs/state
    data_symbol: str                      # Yahoo Finance symbol used to compute IBS, e.g. "^GSPC", "SPY"
    broker_symbol: str                    # T212 API ticker (e.g. "AAPL_US_EQ") or CFD name for manual mode (e.g. "US500")
    price_symbol: str | None = None       # Yahoo symbol for the traded instrument's price (e.g. "^NDX" for the
                                          # US Tech 100 CFD) when it differs from data_symbol; used for sizing/fills
    calendar: str = "XNYS"                # exchange_calendars code whose close we trade into
    currency: str | None = None           # instrument price currency; None = ask the broker / assume account ccy
    exposure: float | None = None         # fixed position value per trade in account currency (e.g. 500 GBP);
                                          # units = exposure x FX / price, rounded to quantity_decimals (min 1 step)
    allocation: float = 1.0               # otherwise: notional as a fraction of account equity
    fixed_quantity: float | None = None   # overrides allocation sizing when set
    quantity_decimals: int = 2            # quantity is rounded DOWN to this many decimals
    max_order_value: float | None = None  # safety cap per order, in account currency


@dataclass
class ExecutionConfig:
    mode: str = "paper"                   # paper | manual | trading212
    minutes_before_close: int = 10        # trading window opens this long before the close...
    order_cutoff_minutes: int = 2         # ...and shuts this long before the close
    max_data_staleness_minutes: float = 15
    state_dir: str = "state"
    cash_buffer: float = 0.02             # keep this fraction of free cash unused (fees, FX, slippage)


@dataclass
class Trading212Config:
    environment: str = "demo"             # demo | live
    api_key_env: str = "T212_API_KEY"
    api_secret_env: str = "T212_API_SECRET"
    order_fill_timeout_seconds: float = 60


@dataclass
class ManualConfig:
    account_equity: float = 10_000.0      # used for sizing CFD instructions
    account_currency: str = "GBP"


@dataclass
class PaperConfig:
    starting_cash: float = 10_000.0
    account_currency: str = "USD"


@dataclass
class NotifyConfig:
    telegram: bool = False
    telegram_bot_token_env: str = "TELEGRAM_BOT_TOKEN"
    telegram_chat_id_env: str = "TELEGRAM_CHAT_ID"
    ntfy_topic_url: str | None = None
    daily_summary: bool = True            # also notify on days with no trade


@dataclass
class BacktestConfig:
    # Defaults = the Trading 212 US Tech 100 CFD cost model from trading-analysis
    # (backtest-standards.md / research/cfd_manual.py): 2-pt spread + manual slippage ~0.02% a
    # round trip, ~6.5%/yr overnight financing per calendar night, 0.5% FX fee on the P&L.
    start: str | None = "2000-01-01"
    end: str | None = None
    cost_bps_per_side: float = 1.0        # half-spread + slippage + commission, per side, in basis points
    long_financing_annual: float = 0.065  # CFD overnight funding charged on longs (6.5%/yr), per calendar night
    short_financing_annual: float = 0.0   # funding on shorts (negative = you are paid)
    fx_fee_on_pnl: float = 0.005          # currency-conversion fee on each trade's P&L (GBP account, USD CFD)
    exposure: float | None = 2000.0       # fixed position value per trade for the money report (account ccy)


@dataclass
class Config:
    instruments: list[InstrumentConfig]
    strategy: StrategyConfig = field(default_factory=StrategyConfig)
    execution: ExecutionConfig = field(default_factory=ExecutionConfig)
    trading212: Trading212Config = field(default_factory=Trading212Config)
    manual: ManualConfig = field(default_factory=ManualConfig)
    paper: PaperConfig = field(default_factory=PaperConfig)
    notify: NotifyConfig = field(default_factory=NotifyConfig)
    backtest: BacktestConfig = field(default_factory=BacktestConfig)

    def instrument(self, name: str) -> InstrumentConfig:
        for inst in self.instruments:
            if inst.name == name:
                return inst
        raise ConfigError(f"no instrument named {name!r}")


def _build(cls, data: Any, section: str):
    if data is None:
        data = {}
    if not isinstance(data, dict):
        raise ConfigError(f"section '{section}' must be a mapping")
    known = {f.name for f in fields(cls)}
    unknown = set(data) - known
    if unknown:
        raise ConfigError(f"unknown key(s) in '{section}': {sorted(unknown)}")
    try:
        return cls(**data)
    except TypeError as e:  # missing required keys
        raise ConfigError(f"section '{section}': {e}") from None


def config_from_dict(raw: dict) -> Config:
    raw = dict(raw or {})
    insts = raw.pop("instruments", None)
    if not insts:
        raise ConfigError("config needs at least one entry under 'instruments'")
    sections = {
        "strategy": StrategyConfig,
        "execution": ExecutionConfig,
        "trading212": Trading212Config,
        "manual": ManualConfig,
        "paper": PaperConfig,
        "notify": NotifyConfig,
        "backtest": BacktestConfig,
    }
    unknown = set(raw) - set(sections)
    if unknown:
        raise ConfigError(f"unknown top-level section(s): {sorted(unknown)}")
    cfg = Config(
        instruments=[_build(InstrumentConfig, i, f"instruments[{n}]") for n, i in enumerate(insts)],
        **{k: _build(cls, raw.get(k), k) for k, cls in sections.items()},
    )
    validate(cfg)
    return cfg


def load_config(path: str | Path) -> Config:
    p = Path(path)
    if not p.exists():
        raise ConfigError(f"config file not found: {p}")
    return config_from_dict(yaml.safe_load(p.read_text()) or {})


def validate(cfg: Config) -> None:
    s, e = cfg.strategy, cfg.execution
    if e.mode not in MODES:
        raise ConfigError(f"execution.mode must be one of {MODES}, got {e.mode!r}")
    if s.rule not in RULES:
        raise ConfigError(f"strategy.rule must be one of {RULES}, got {s.rule!r}")
    for name in ("entry_ibs_below", "exit_ibs_above", "short_entry_ibs_above", "short_exit_ibs_below",
                 "double_ibs_below", "single_ibs_below"):
        v = getattr(s, name)
        if not 0.0 <= v <= 1.0:
            raise ConfigError(f"strategy.{name} must be between 0 and 1, got {v}")
    if not 0.0 < s.rsi_alpha <= 1.0:
        raise ConfigError("strategy.rsi_alpha must be in (0, 1]")
    if s.entry_ibs_below >= s.exit_ibs_above:
        raise ConfigError("strategy.entry_ibs_below must be below strategy.exit_ibs_above")
    if s.max_hold_days < 0 or s.trend_sma < 0:
        raise ConfigError("strategy.max_hold_days and strategy.trend_sma must be >= 0")
    if s.allow_short and s.rule != "classic":
        raise ConfigError("strategy.allow_short only applies to rule: classic (the app rule is long only)")
    if s.allow_short and e.mode == "trading212":
        raise ConfigError(
            "strategy.allow_short is not possible in trading212 mode: the Trading 212 API only "
            "covers Invest/ISA accounts, which cannot short. Use manual (CFD) or paper mode."
        )
    if e.order_cutoff_minutes >= e.minutes_before_close:
        raise ConfigError("execution.order_cutoff_minutes must be smaller than minutes_before_close")
    if cfg.trading212.environment not in ("demo", "live"):
        raise ConfigError("trading212.environment must be 'demo' or 'live'")
    names = [i.name for i in cfg.instruments]
    if len(set(names)) != len(names):
        raise ConfigError("instrument names must be unique")
    for i in cfg.instruments:
        if i.fixed_quantity is None and i.allocation <= 0:
            raise ConfigError(f"instrument {i.name}: allocation must be > 0")
        if i.fixed_quantity is not None and i.fixed_quantity <= 0:
            raise ConfigError(f"instrument {i.name}: fixed_quantity must be > 0")
        if i.exposure is not None and i.exposure <= 0:
            raise ConfigError(f"instrument {i.name}: exposure must be > 0")
        if i.quantity_decimals < 0:
            raise ConfigError(f"instrument {i.name}: quantity_decimals must be >= 0")
