from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass


@dataclass
class OrderResult:
    ok: bool
    message: str
    order_id: str | None = None
    filled_quantity: float | None = None
    # True when we cannot tell whether the order reached the broker (e.g. a timeout on
    # submit). The runner then stops for the day and asks you to check the account.
    ambiguous: bool = False


class Broker(ABC):
    name = "base"
    can_short = False
    is_manual = False       # True: orders are instructions sent to a human
    cash_limited = False    # True: long orders are capped by free cash

    @abstractmethod
    def account_currency(self) -> str: ...

    @abstractmethod
    def account_equity(self) -> float: ...

    @abstractmethod
    def position(self, symbol: str) -> float:
        """Signed quantity held (negative = short)."""

    @abstractmethod
    def market_order(self, symbol: str, quantity: float, ref_price: float) -> OrderResult:
        """Signed quantity: positive buys, negative sells."""

    def buying_power(self) -> float:
        return self.account_equity()

    def instrument_currency(self, symbol: str) -> str | None:
        return None

    def has_pending_order(self, symbol: str) -> bool:
        return False

    def mark(self, symbol: str, price: float) -> None:
        """Latest price, for brokers that value positions themselves (paper)."""
