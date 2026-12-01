"""Command line entry point: `ibs-trader <command> -c config.yaml`."""
from __future__ import annotations

import argparse
import logging
import logging.handlers
import os
import sys
from pathlib import Path

import pandas as pd

from .config import Config, ConfigError, load_config

log = logging.getLogger("ibs_trader")


# ---------------------------------------------------------------- helpers
def load_dotenv(*paths: Path) -> None:
    """Minimal .env loader (KEY=VALUE lines). Existing environment variables win."""
    for p in paths:
        if not p.is_file():
            continue
        for line in p.read_text().splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            k = k.strip().removeprefix("export ").strip()
            os.environ.setdefault(k, v.strip().strip("'\""))


def state_dir(cfg: Config, config_path: Path) -> Path:
    d = Path(cfg.execution.state_dir)
    return d if d.is_absolute() else (config_path.parent / d).resolve()


def setup_logging(sdir: Path | None, verbose: bool) -> None:
    root = logging.getLogger()
    root.setLevel(logging.DEBUG if verbose else logging.INFO)
    fmt = logging.Formatter("%(asctime)s %(levelname)-7s %(name)s: %(message)s")
    sh = logging.StreamHandler(sys.stdout)
    sh.setFormatter(fmt)
    root.addHandler(sh)
    if sdir is not None:
        sdir.mkdir(parents=True, exist_ok=True)
        fh = logging.handlers.RotatingFileHandler(sdir / "ibs-trader.log", maxBytes=2_000_000, backupCount=5)
        fh.setFormatter(fmt)
        root.addHandler(fh)
    for noisy in ("urllib3", "yfinance", "peewee"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


def build_broker(cfg: Config, sdir: Path, live_confirmed: bool, trading: bool):
    from .brokers import ManualBroker, PaperBroker, Trading212Broker, Trading212Client

    mode = cfg.execution.mode
    if mode == "paper":
        return PaperBroker(sdir / "paper_account.json", cfg.paper.starting_cash, cfg.paper.account_currency)
    if mode == "manual":
        return ManualBroker(sdir / "manual_positions.json", cfg.manual.account_equity, cfg.manual.account_currency)
    t = cfg.trading212
    if trading and t.environment == "live" and not live_confirmed:
        raise SystemExit("config targets the LIVE (real money) Trading 212 account. "
                         "Re-run with --live to confirm.")
    key = os.environ.get(t.api_key_env)
    if not key:
        raise SystemExit(f"environment variable {t.api_key_env} is not set (Trading 212 API key)")
    client = Trading212Client(key, os.environ.get(t.api_secret_env) or None, t.environment)
    return Trading212Broker(client, fill_timeout=t.order_fill_timeout_seconds)


def make_runner(cfg: Config, sdir: Path, args, dry_run: bool, notify: bool = True, trading: bool = True):
    from .data import YahooData
    from .notify import Notifier
    from .runner import Runner
    from .state import StateStore

    broker = build_broker(cfg, sdir, getattr(args, "live", False), trading=trading and not dry_run)
    return Runner(cfg, broker, YahooData(), Notifier(cfg.notify, enabled=notify),
                  StateStore(sdir / "runner_state.json"), dry_run=dry_run)


# ---------------------------------------------------------------- commands
def cmd_backtest(cfg: Config, sdir: Path, args) -> int:
    from .backtest import format_metrics, run_backtest
    from .data import YahooData, decision_bars, load_csv, load_minutes

    inst = cfg.instrument(args.instrument) if args.instrument else cfg.instruments[0]
    start = args.start or cfg.backtest.start
    end = args.end or cfg.backtest.end
    ccy = {"GBP": "£", "USD": "$", "EUR": "€"}.get(cfg.manual.account_currency, cfg.manual.account_currency + " ")
    b = cfg.backtest
    s = cfg.strategy
    rule = ("app rule: (IBS < %g today and yesterday) or IBS < %g or RSI(2) < %g, no Fridays, "
            "sell next close unless it fires again" % (s.double_ibs_below, s.single_ibs_below, s.rsi_below)
            if s.rule == "app" else "classic rule: IBS < %g / > %g" % (s.entry_ibs_below, s.exit_ibs_above))
    print(f"IBS backtest - {inst.name}, {rule}")
    print(f"costs: {b.cost_bps_per_side:g} bp a side, financing {b.long_financing_annual:.1%}/yr a night held, "
          f"{b.fx_fee_on_pnl:.1%} FX on P&L")

    runs: list[tuple[str, object, object]] = []
    if args.minute_data:
        mins = args.decision_minutes if args.decision_minutes is not None else cfg.execution.minutes_before_close
        full, snap = decision_bars(load_minutes(args.minute_data), inst.calendar, mins)
        runs.append((f"decide and fill {mins} min before the close (what the bot does)", full, snap))
        runs.append(("decide and fill at the close (optimistic)", full, None))
        src = args.minute_data
    elif args.csv:
        runs.append(("decide and fill at the close", load_csv(args.csv), None))
        src = args.csv
    else:
        runs.append(("decide and fill at the close", YahooData().daily_bars(inst.data_symbol), None))
        src = f"Yahoo {inst.data_symbol}"
    print(f"data: {src}")

    res = None
    for label, full, snap in runs:
        r = run_backtest(full, s, b, start=start, end=end, snap=snap)
        res = res or r
        print(f"\n== {label} ==")
        print(format_metrics(r.metrics, r.money, ccy))
    if args.out:
        out = Path(args.out)
        out.mkdir(parents=True, exist_ok=True)
        pd.DataFrame({"equity": res.equity, "position": res.position}).to_csv(out / "equity.csv")
        res.trades_frame().to_csv(out / "trades.csv", index=False)
        print(f"\nwrote {out / 'equity.csv'} and {out / 'trades.csv'} (first run above)")
    return 0


def cmd_signal(cfg: Config, sdir: Path, args) -> int:
    runner = make_runner(cfg, sdir, args, dry_run=True, notify=False)
    for r in runner.run(force=True):
        print(r.message)
    return 0


def cmd_run(cfg: Config, sdir: Path, args) -> int:
    runner = make_runner(cfg, sdir, args, dry_run=args.dry_run)
    results = runner.run(force=args.force)
    for r in results:
        print(f"[{r.status}] {r.name}: {r.message}")
    return 1 if any(r.status == "error" for r in results) else 0


def cmd_daemon(cfg: Config, sdir: Path, args) -> int:
    from .scheduler import run_daemon

    make_runner(cfg, sdir, args, dry_run=args.dry_run)  # fail fast on bad credentials / --live
    log.info("daemon started (mode=%s%s)", cfg.execution.mode, ", DRY RUN" if args.dry_run else "")
    run_daemon(cfg, lambda: make_runner(cfg, sdir, args, dry_run=args.dry_run))
    return 0


def cmd_check(cfg: Config, sdir: Path, args) -> int:
    from .data import YahooData

    broker = build_broker(cfg, sdir, args.live, trading=False)
    ccy = broker.account_currency()
    print(f"broker: {broker.name}  account currency: {ccy}")
    print(f"equity: {broker.account_equity():,.2f}  buying power: {broker.buying_power():,.2f}")
    data = YahooData()
    ok = True
    for inst in cfg.instruments:
        line = f"- {inst.name}: broker symbol {inst.broker_symbol}, position {broker.position(inst.broker_symbol):g}"
        if broker.name == "trading212":
            meta = broker.instrument(inst.broker_symbol)
            if meta is None:
                ok = False
                line += "  !! ticker NOT FOUND in Trading 212 instruments (try: ibs-trader t212-search ...)"
            else:
                line += f"  [{meta.get('name')}, {meta.get('currencyCode')}]"
        try:
            last = data.daily_bars(inst.data_symbol, start=(pd.Timestamp.now() - pd.Timedelta(days=10)).date().isoformat())
            line += f"; data {inst.data_symbol} last bar {last.index[-1].date()} close {last['Close'].iloc[-1]:,.2f}"
        except Exception as e:  # noqa: BLE001
            ok = False
            line += f"; data {inst.data_symbol} FAILED: {e}"
        print(line)
    return 0 if ok else 1


def cmd_position(cfg: Config, sdir: Path, args) -> int:
    from .brokers import ManualBroker
    from .state import StateStore

    state = StateStore(sdir / "runner_state.json")
    if args.action == "show":
        broker = build_broker(cfg, sdir, False, trading=False)
        for inst in cfg.instruments:
            print(f"{inst.name}: {broker.position(inst.broker_symbol):g} {inst.broker_symbol}  state={state.get(inst.name)}")
        return 0
    if cfg.execution.mode != "manual":
        raise SystemExit("'position set' only applies to manual (CFD) mode; other modes read the real position")
    inst = cfg.instrument(args.name)
    broker = ManualBroker(sdir / "manual_positions.json", cfg.manual.account_equity, cfg.manual.account_currency)
    broker.set_position(inst.broker_symbol, args.quantity)
    if args.quantity == 0:
        state.update(inst.name, side=None, entry_date=None, entry_price=None)
    else:
        side = "long" if args.quantity > 0 else "short"
        state.update(inst.name, side=side, entry_date=args.entry_date or pd.Timestamp.now().date().isoformat())
    print(f"{inst.name}: recorded {args.quantity:g} {inst.broker_symbol}")
    return 0


def cmd_t212_search(cfg: Config, sdir: Path, args) -> int:
    from .brokers import Trading212Broker

    if cfg.execution.mode != "trading212":
        raise SystemExit("set execution.mode: trading212 (and your API key) to search Trading 212 instruments")
    broker = build_broker(cfg, sdir, args.live, trading=False)
    assert isinstance(broker, Trading212Broker)
    q = args.query.lower()
    hits = [i for i in broker.client.instruments()
            if any(q in str(i.get(k, "")).lower() for k in ("ticker", "name", "shortName", "isin"))]
    for i in hits[:50]:
        print(f"{i.get('ticker'):<16} {i.get('currencyCode', ''):<4} {i.get('type', ''):<6} {i.get('name', '')}")
    print(f"{len(hits)} match(es)")
    return 0


def cmd_notify_test(cfg: Config, sdir: Path, args) -> int:
    from .notify import Notifier

    Notifier(cfg.notify).send("Test notification from ibs-trader", important=True)
    print("sent (check the log above for errors)")
    return 0


# ---------------------------------------------------------------- main
def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="ibs-trader", description="IBS mean-reversion trader for Trading 212")
    p.add_argument("-c", "--config", default="config.yaml", help="path to config YAML (default: config.yaml)")
    p.add_argument("-v", "--verbose", action="store_true")
    sub = p.add_subparsers(dest="command", required=True)

    b = sub.add_parser("backtest", help="backtest the configured rules on daily data")
    b.add_argument("--instrument", help="instrument name (default: first)")
    b.add_argument("--csv", help="use a CSV of daily OHLC instead of Yahoo")
    b.add_argument("--minute-data", help="1-minute bars (parquet/CSV, e.g. from trading-analysis/fetch_data.py) "
                                         "to decide at the real decision time instead of the close")
    b.add_argument("--decision-minutes", type=int, help="minutes before the close to decide (default: config)")
    b.add_argument("--start")
    b.add_argument("--end")
    b.add_argument("--out", help="directory to write equity.csv and trades.csv")

    sub.add_parser("signal", help="show today's IBS and what the bot would do (no orders, no state change)")

    r = sub.add_parser("run", help="one pass: trade if inside the pre-close window (use from cron)")
    r.add_argument("--dry-run", action="store_true", help="decide and notify, but place no orders")
    r.add_argument("--force", action="store_true", help="ignore the time window and the once-per-day guard")
    r.add_argument("--live", action="store_true", help="confirm real-money trading when trading212.environment is live")

    d = sub.add_parser("daemon", help="run forever, waking up before each close")
    d.add_argument("--dry-run", action="store_true")
    d.add_argument("--live", action="store_true")

    c = sub.add_parser("check", help="check broker connection, tickers and data feed")
    c.add_argument("--live", action="store_true")

    pos = sub.add_parser("position", help="show positions, or correct the recorded CFD position (manual mode)")
    pos_sub = pos.add_subparsers(dest="action", required=True)
    pos_sub.add_parser("show")
    ps = pos_sub.add_parser("set")
    ps.add_argument("name", help="instrument name from the config")
    ps.add_argument("quantity", type=float, help="signed quantity you actually hold (0 = flat, negative = short)")
    ps.add_argument("--entry-date", help="YYYY-MM-DD the position was opened (default today)")

    s = sub.add_parser("t212-search", help="find Trading 212 API tickers")
    s.add_argument("query")
    s.add_argument("--live", action="store_true", help="search the live environment (default: as configured)")

    sub.add_parser("notify-test", help="send a test notification")
    return p


COMMANDS = {
    "backtest": cmd_backtest,
    "signal": cmd_signal,
    "run": cmd_run,
    "daemon": cmd_daemon,
    "check": cmd_check,
    "position": cmd_position,
    "t212-search": cmd_t212_search,
    "notify-test": cmd_notify_test,
}


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    config_path = Path(args.config).resolve()
    load_dotenv(config_path.parent / ".env", Path.cwd() / ".env")
    try:
        cfg = load_config(config_path)
    except ConfigError as e:
        print(f"config error: {e}", file=sys.stderr)
        return 2
    sdir = state_dir(cfg, config_path)
    setup_logging(sdir if args.command in ("run", "daemon") else None, args.verbose)
    return COMMANDS[args.command](cfg, sdir, args)


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
