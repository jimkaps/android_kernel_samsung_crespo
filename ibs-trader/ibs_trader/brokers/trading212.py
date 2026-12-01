"""Trading 212 Public API (v0) client and broker adapter.

IMPORTANT: Trading 212's public API only supports **Invest** and **Stocks ISA** accounts.
It does not expose CFD accounts. For a CFD account, use `execution.mode: manual`.

Endpoint paths and rate limits below follow docs.trading212.com (API v0, beta). The API
is in beta and changes without notice, so check the docs if a call starts failing; the
paths are kept together in `PATHS` to make that easy.

Auth: keys issued with a secret use HTTP Basic (key:secret). Older single keys are sent
as the raw `Authorization` header value. Both are supported.
"""
from __future__ import annotations

import base64
import logging
import time
from typing import Any, Callable

import requests

from .base import Broker, OrderResult

log = logging.getLogger(__name__)

BASE_URLS = {
    "live": "https://live.trading212.com/api/v0",
    "demo": "https://demo.trading212.com/api/v0",
}

PATHS = {
    "cash": "/equity/account/cash",
    "info": "/equity/account/info",
    "portfolio": "/equity/portfolio",
    "instruments": "/equity/metadata/instruments",
    "orders": "/equity/orders",
    "order": "/equity/orders/{id}",
    "market_order": "/equity/orders/market",
}

# minimum seconds between calls, per endpoint (from the documented rate limits)
MIN_INTERVAL = {
    "cash": 2.0,
    "info": 30.0,
    "portfolio": 5.0,
    "instruments": 50.0,
    "orders": 5.0,
    "order": 1.0,
    "market_order": 1.2,   # 50 / minute
}

TERMINAL_OK = {"FILLED"}
TERMINAL_BAD = {"REJECTED", "CANCELLED"}


class Trading212Error(RuntimeError):
    def __init__(self, status: int, body: str, path: str):
        super().__init__(f"Trading 212 API {status} on {path}: {body[:300]}")
        self.status = status
        self.body = body
        self.path = path


class Trading212Client:
    def __init__(
        self,
        api_key: str,
        api_secret: str | None = None,
        environment: str = "demo",
        session: requests.Session | None = None,
        timeout: float = 15.0,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
        max_429_retries: int = 3,
    ):
        if not api_key:
            raise ValueError("Trading 212 API key is empty")
        if environment not in BASE_URLS:
            raise ValueError("environment must be 'demo' or 'live'")
        self.environment = environment
        self.base_url = BASE_URLS[environment]
        self.session = session or requests.Session()
        self.timeout = timeout
        self._sleep = sleep
        self._clock = clock
        self._last_call: dict[str, float] = {}
        self.max_429_retries = max_429_retries
        if api_secret:
            token = base64.b64encode(f"{api_key}:{api_secret}".encode()).decode()
            self._auth = f"Basic {token}"
        else:
            self._auth = api_key

    # -- plumbing ------------------------------------------------------
    def _throttle(self, key: str) -> None:
        gap = MIN_INTERVAL.get(key, 1.0)
        last = self._last_call.get(key)
        if last is not None:
            wait = gap - (self._clock() - last)
            if wait > 0:
                self._sleep(wait)
        self._last_call[key] = self._clock()

    def _request(self, method: str, key: str, path: str, **kw: Any) -> Any:
        url = self.base_url + path
        headers = {"Authorization": self._auth, "Accept": "application/json"}
        for attempt in range(self.max_429_retries + 1):
            self._throttle(key)
            resp = self.session.request(method, url, headers=headers, timeout=self.timeout, **kw)
            if resp.status_code == 429 and attempt < self.max_429_retries:
                # 429 means the request was refused before processing, so retrying is safe even for orders
                wait = _retry_after(resp, default=MIN_INTERVAL.get(key, 1.0) * (attempt + 1))
                log.warning("T212 rate limited on %s, retrying in %.1fs", path, wait)
                self._sleep(wait)
                continue
            if resp.status_code >= 400:
                raise Trading212Error(resp.status_code, resp.text, path)
            if not resp.content:
                return None
            return resp.json()
        raise Trading212Error(429, "rate limited", path)  # pragma: no cover

    # -- endpoints -----------------------------------------------------
    def account_cash(self) -> dict:
        return self._request("GET", "cash", PATHS["cash"])

    def account_info(self) -> dict:
        return self._request("GET", "info", PATHS["info"])

    def portfolio(self) -> list[dict]:
        return self._request("GET", "portfolio", PATHS["portfolio"]) or []

    def instruments(self) -> list[dict]:
        return self._request("GET", "instruments", PATHS["instruments"]) or []

    def pending_orders(self) -> list[dict]:
        return self._request("GET", "orders", PATHS["orders"]) or []

    def get_order(self, order_id: int | str) -> dict:
        return self._request("GET", "order", PATHS["order"].format(id=order_id))

    def place_market_order(self, ticker: str, quantity: float, extended_hours: bool = False) -> dict:
        """Positive quantity buys, negative sells. Not idempotent: never blindly resend."""
        body = {"ticker": ticker, "quantity": quantity, "extendedHours": extended_hours}
        return self._request("POST", "market_order", PATHS["market_order"], json=body)


def _retry_after(resp: requests.Response, default: float) -> float:
    ra = resp.headers.get("Retry-After")
    if ra:
        try:
            return max(float(ra), 0.5)
        except ValueError:
            pass
    reset = resp.headers.get("x-ratelimit-reset")
    if reset:
        try:
            return min(max(float(reset) - time.time(), 0.5), 120.0)
        except ValueError:
            pass
    return default


class Trading212Broker(Broker):
    name = "trading212"
    can_short = False
    cash_limited = True

    def __init__(self, client: Trading212Client, fill_timeout: float = 60.0, poll_interval: float = 1.0):
        self.client = client
        self.fill_timeout = fill_timeout
        self.poll_interval = poll_interval
        self._currency: str | None = None
        self._instruments: dict[str, dict] | None = None

    def account_currency(self) -> str:
        if self._currency is None:
            self._currency = str(self.client.account_info()["currencyCode"])
        return self._currency

    def account_equity(self) -> float:
        return float(self.client.account_cash()["total"])

    def buying_power(self) -> float:
        return float(self.client.account_cash()["free"])

    def position(self, symbol: str) -> float:
        for p in self.client.portfolio():
            if p.get("ticker") == symbol:
                return float(p.get("quantity") or 0.0)
        return 0.0

    def instrument(self, symbol: str) -> dict | None:
        if self._instruments is None:
            self._instruments = {i["ticker"]: i for i in self.client.instruments() if "ticker" in i}
        return self._instruments.get(symbol)

    def instrument_currency(self, symbol: str) -> str | None:
        inst = self.instrument(symbol)
        return inst.get("currencyCode") if inst else None

    def has_pending_order(self, symbol: str) -> bool:
        return any(o.get("ticker") == symbol for o in self.client.pending_orders())

    def market_order(self, symbol: str, quantity: float, ref_price: float) -> OrderResult:
        try:
            resp = self.client.place_market_order(symbol, quantity)
        except Trading212Error as e:  # HTTP error response: the order was refused
            return OrderResult(False, f"order rejected: {e}")
        except requests.RequestException as e:  # no response: the order may or may not exist
            return OrderResult(False, f"network error while submitting order - CHECK YOUR ACCOUNT: {e}", ambiguous=True)

        order_id = resp.get("id")
        status = str(resp.get("status", "")).upper()
        filled = resp.get("filledQuantity")
        deadline = self.client._clock() + self.fill_timeout
        while status not in TERMINAL_OK | TERMINAL_BAD and self.client._clock() < deadline:
            self.client._sleep(self.poll_interval)
            try:
                o = self.client.get_order(order_id)
            except Trading212Error as e:
                if e.status == 404:  # no longer pending: it has been executed
                    status = "FILLED"
                    break
                raise
            except requests.RequestException as e:
                log.warning("polling order %s failed: %s", order_id, e)
                continue
            status = str(o.get("status", "")).upper()
            filled = o.get("filledQuantity", filled)

        if status in TERMINAL_OK:
            return OrderResult(True, f"order {order_id} filled", str(order_id), _f(filled) or quantity)
        if status in TERMINAL_BAD:
            return OrderResult(False, f"order {order_id} {status}", str(order_id), _f(filled))
        return OrderResult(
            False,
            f"order {order_id} still {status or 'UNKNOWN'} after {self.fill_timeout:.0f}s - check your account",
            str(order_id),
            _f(filled),
            ambiguous=True,
        )


def _f(x: Any) -> float | None:
    try:
        return None if x is None else float(x)
    except (TypeError, ValueError):
        return None
