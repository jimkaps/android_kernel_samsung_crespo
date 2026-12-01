"""Manual broker for a Trading 212 CFD account (the API cannot trade CFDs).

The bot does everything except press the button: at the close it works out the trade,
sizes it from `manual.account_equity`, and pushes an "ACTION REQUIRED" alert (Telegram /
ntfy). It records the position it told you to take. If you skip or change a trade, fix
the record with `ibs-trader position set NAME QTY`.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

from .base import Broker, OrderResult


class ManualBroker(Broker):
    name = "manual"
    can_short = True
    is_manual = True

    def __init__(self, path: str | Path, account_equity: float, currency: str):
        self.path = Path(path)
        self.equity = float(account_equity)
        self.currency = currency
        self.positions: dict[str, float] = json.loads(self.path.read_text()) if self.path.exists() else {}

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.positions, indent=2))
        os.replace(tmp, self.path)

    def account_currency(self) -> str:
        return self.currency

    def account_equity(self) -> float:
        return self.equity

    def position(self, symbol: str) -> float:
        return float(self.positions.get(symbol, 0.0))

    def set_position(self, symbol: str, quantity: float) -> None:
        if abs(quantity) < 1e-12:
            self.positions.pop(symbol, None)
        else:
            self.positions[symbol] = float(quantity)
        self._save()

    def market_order(self, symbol: str, quantity: float, ref_price: float) -> OrderResult:
        self.set_position(symbol, self.position(symbol) + quantity)
        return OrderResult(True, "instruction sent (manual execution)", None, quantity)
