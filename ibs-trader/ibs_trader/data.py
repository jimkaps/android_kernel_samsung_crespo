"""Market data: daily history for backtests, plus today's in-progress bar for live trading.

Trading 212's API does not serve price history, so prices come from a separate feed.
`YahooData` (via yfinance) is the free default. Yahoo is fine for US symbols, but
many non-US exchanges (e.g. LSE) are delayed ~15 min there. The runner refuses to
trade on stale data (`execution.max_data_staleness_minutes`). For production, implement
the same two methods against a real-time feed.
"""
from __future__ import annotations

import logging
from pathlib import Path
from typing import Protocol

import numpy as np
import pandas as pd

log = logging.getLogger(__name__)

OHLC = ["Open", "High", "Low", "Close"]


class DataError(RuntimeError):
    pass


class DataProvider(Protocol):
    def daily_bars(self, symbol: str, start: str | None = None) -> pd.DataFrame: ...

    def live_bars(self, symbol: str, session: pd.Timestamp, tz: str) -> tuple[pd.DataFrame, pd.Timestamp]:
        """Daily bars up to and including `session` (today), the last one built from intraday
        data so far. Returns (bars, UTC timestamp of the latest intraday print)."""
        ...

    def fx_rate(self, from_ccy: str, to_ccy: str) -> float: ...

    def last_price(self, symbol: str) -> float:
        """Latest price, e.g. the US Tech 100 level (^NDX) used to size the CFD."""
        ...


def load_minutes(path: str | Path) -> pd.DataFrame:
    """1-minute bars (parquet or CSV) -> UTC-indexed Open/High/Low/Close.

    Works with the files written by trading-analysis/fetch_data.py (Dukascopy USATECHIDXUSD)."""
    p = Path(path)
    if p.suffix == ".parquet":
        df = pd.read_parquet(p)
    else:
        df = pd.read_csv(p)
        lower = {c.lower(): c for c in df.columns}
        tcol = next((lower[k] for k in ("timestamp", "datetime", "date", "time") if k in lower), None)
        if tcol is None:
            raise DataError("minute CSV needs a timestamp column")
        df.index = pd.to_datetime(df[tcol], utc=True)
    df = df.rename(columns={c: c.capitalize() for c in df.columns if c.lower() in ("open", "high", "low", "close")})
    idx = pd.DatetimeIndex(df.index)
    df.index = idx.tz_localize("UTC") if idx.tz is None else idx.tz_convert("UTC")
    df = df[~df.index.duplicated(keep="last")].sort_index()
    return df[OHLC].astype(float)


def decision_bars(
    minutes: pd.DataFrame,
    calendar: str = "XNYS",
    minutes_before_close: int = 10,
    min_coverage: float = 0.8,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Build (full, snapshot) daily bars from 1-minute bars over each exchange session.

    full: the regular session (open -> close). snapshot: open -> close - minutes_before_close,
    i.e. exactly what the live bot sees when it decides (half days included). Sessions with
    less than `min_coverage` of their minutes present are dropped."""
    from .calendars import get_calendar

    cal = get_calendar(calendar)
    tz = str(cal.tz)
    idx = minutes.index
    first = max(pd.Timestamp(idx[0].tz_convert(tz).date()), cal.first_session)
    last = min(pd.Timestamp(idx[-1].tz_convert(tz).date()), cal.last_session)
    sched = cal.schedule.loc[first:last]
    t = idx.as_unit("ns").asi8  # pandas 3 may store us/s resolution; Timestamp.value is always ns
    o, h, l, c = (minutes[k].to_numpy() for k in OHLC)
    full_rows, snap_rows, dates = [], [], []
    for session, row in sched.iterrows():
        op, cl = row["open"], row["close"]
        dt = cl - pd.Timedelta(minutes=minutes_before_close)
        i0, i1, i2 = (int(np.searchsorted(t, x.value)) for x in (op, cl, dt))
        expected = (cl - op).total_seconds() / 60
        if i1 - i0 < min_coverage * expected or i2 <= i0:
            continue
        full_rows.append((o[i0], h[i0:i1].max(), l[i0:i1].min(), c[i1 - 1]))
        snap_rows.append((o[i0], h[i0:i2].max(), l[i0:i2].min(), c[i2 - 1]))
        dates.append(pd.Timestamp(session).tz_localize(None) if pd.Timestamp(session).tzinfo else pd.Timestamp(session))
    index = pd.DatetimeIndex(dates)
    full = pd.DataFrame(full_rows, columns=OHLC, index=index)
    snap = pd.DataFrame(snap_rows, columns=OHLC, index=index)
    if full.empty:
        raise DataError("no complete sessions in the minute data")
    return full, snap


def normalize_daily(df: pd.DataFrame) -> pd.DataFrame:
    if df is None or df.empty:
        raise DataError("no data returned")
    if isinstance(df.columns, pd.MultiIndex):
        df = df.droplevel(-1, axis=1) if df.columns.nlevels > 1 else df
    missing = [c for c in OHLC if c not in df.columns]
    if missing:
        raise DataError(f"data is missing columns {missing}")
    out = df[OHLC].astype(float).copy()
    idx = pd.DatetimeIndex(out.index)
    if idx.tz is not None:
        idx = idx.tz_localize(None)  # keep the exchange-local calendar date
    out.index = idx.normalize()
    out = out[~out.index.duplicated(keep="last")].sort_index()
    return out.dropna()


def load_csv(path: str | Path) -> pd.DataFrame:
    """CSV with a date column (Date/date/timestamp) and Open, High, Low, Close."""
    df = pd.read_csv(path)
    lower = {c.lower(): c for c in df.columns}
    date_col = next((lower[k] for k in ("date", "datetime", "timestamp", "time") if k in lower), None)
    if date_col is None:
        raise DataError("CSV needs a Date column")
    df = df.rename(columns={lower[k]: k.capitalize() for k in ("open", "high", "low", "close") if k in lower})
    df.index = pd.to_datetime(df[date_col])
    return normalize_daily(df)


def _ccy_scale(ccy: str) -> tuple[str, float]:
    """Pence-quoted currencies -> (major currency, factor)."""
    c = ccy.upper()
    if ccy in ("GBX", "GBp") or c == "GBX":
        return "GBP", 0.01
    if c == "ZAC":
        return "ZAR", 0.01
    if c == "ILA":
        return "ILS", 0.01
    return c, 1.0


class YahooData:
    def __init__(self) -> None:
        import yfinance  # imported lazily so tests don't need network libs

        self._yf = yfinance
        self._fx_cache: dict[tuple[str, str], float] = {}

    def daily_bars(self, symbol: str, start: str | None = None, auto_adjust: bool = True) -> pd.DataFrame:
        t = self._yf.Ticker(symbol)
        if start:
            raw = t.history(start=start, interval="1d", auto_adjust=auto_adjust, actions=False)
        else:
            raw = t.history(period="max", interval="1d", auto_adjust=auto_adjust, actions=False)
        try:
            return normalize_daily(raw)
        except DataError as e:
            raise DataError(f"{symbol}: {e}") from None

    def live_bars(self, symbol: str, session: pd.Timestamp, tz: str) -> tuple[pd.DataFrame, pd.Timestamp]:
        session = pd.Timestamp(session).normalize()
        start = (session - pd.Timedelta(days=500)).date().isoformat()
        # unadjusted (split-adjusted only) so history is on the same scale as today's live prints
        hist = self.daily_bars(symbol, start=start, auto_adjust=False)
        hist = hist[hist.index < session]

        intraday = self._yf.Ticker(symbol).history(period="1d", interval="1m", prepost=False, auto_adjust=False)
        if intraday is None or intraday.empty:
            raise DataError(f"{symbol}: no intraday data for today")
        idx = pd.DatetimeIndex(intraday.index)
        if idx.tz is None:
            idx = idx.tz_localize("UTC")
        local = idx.tz_convert(tz)
        today = intraday[local.normalize().tz_localize(None) == session]
        if today.empty:
            raise DataError(f"{symbol}: intraday data has no bars for {session.date()}")
        bar = pd.DataFrame(
            {
                "Open": [float(today["Open"].iloc[0])],
                "High": [float(today["High"].max())],
                "Low": [float(today["Low"].min())],
                "Close": [float(today["Close"].iloc[-1])],
            },
            index=pd.DatetimeIndex([session]),
        )
        last_ts = pd.DatetimeIndex(today.index)[-1]
        last_ts = (last_ts.tz_convert("UTC") if last_ts.tzinfo else last_ts.tz_localize("UTC")) + pd.Timedelta(minutes=1)
        return pd.concat([hist, bar]), last_ts

    def last_price(self, symbol: str) -> float:
        t = self._yf.Ticker(symbol)
        h = t.history(period="1d", interval="1m", prepost=False, auto_adjust=False)
        if h is None or h.empty:
            h = t.history(period="5d", interval="1d", auto_adjust=False)
        if h is None or h.empty:
            raise DataError(f"no price for {symbol}")
        return float(h["Close"].dropna().iloc[-1])

    def fx_rate(self, from_ccy: str, to_ccy: str) -> float:
        f, ff = _ccy_scale(from_ccy)
        t, tf = _ccy_scale(to_ccy)
        if f == t:
            return ff / tf
        key = (f, t)
        if key not in self._fx_cache:
            hist = self._yf.Ticker(f"{f}{t}=X").history(period="5d", interval="1d")
            if hist is None or hist.empty:
                raise DataError(f"no FX rate for {f}{t}")
            self._fx_cache[key] = float(hist["Close"].dropna().iloc[-1])
        return self._fx_cache[key] * ff / tf
