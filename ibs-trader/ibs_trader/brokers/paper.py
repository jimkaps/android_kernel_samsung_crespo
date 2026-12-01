"""Simulated account, persisted to JSON. Supports shorts (behaves like a CFD account)."""
from __future__ import annotations

import json
import os
from pathlib import Path

from .base import Broker, OrderResult


class PaperBroker(Broker):
    name = "paper"
    can_short = True

    def __init__(self, path: str | Path, starting_cash: float = 10_000.0, currency: str = "USD"):
        self.path = Path(path)
        if self.path.exists():
            self.state = json.loads(self.path.read_text())
        else:
            self.state = {"cash": float(starting_cash), "currency": currency, "positions": {}, "fills": []}

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.state, indent=2))
        os.replace(tmp, self.path)

    def account_currency(self) -> str:
        return self.state["currency"]

    def account_equity(self) -> float:
        value = sum(p["qty"] * p["last_price"] for p in self.state["positions"].values())
        return float(self.state["cash"] + value)

    def position(self, symbol: str) -> float:
        return float(self.state["positions"].get(symbol, {}).get("qty", 0.0))

    def mark(self, symbol: str, price: float) -> None:
        if symbol in self.state["positions"]:
            self.state["positions"][symbol]["last_price"] = float(price)
            self._save()

    def market_order(self, symbol: str, quantity: float, ref_price: float) -> OrderResult:
        pos = self.state["positions"].get(symbol, {"qty": 0.0, "avg_price": 0.0, "last_price": ref_price})
        new_qty = round(pos["qty"] + quantity, 10)
        self.state["cash"] -= quantity * ref_price
        if abs(new_qty) < 1e-12:
            self.state["positions"].pop(symbol, None)
        else:
            if pos["qty"] == 0 or (pos["qty"] > 0) != (new_qty > 0):
                pos["avg_price"] = ref_price
            elif abs(new_qty) > abs(pos["qty"]):
                pos["avg_price"] = (pos["avg_price"] * pos["qty"] + ref_price * quantity) / new_qty
            pos.update(qty=new_qty, last_price=ref_price)
            self.state["positions"][symbol] = pos
        self.state["fills"].append({"symbol": symbol, "qty": quantity, "price": ref_price})
        self._save()
        return OrderResult(True, f"paper fill {quantity:+g} {symbol} @ {ref_price:.4f}", None, quantity)
