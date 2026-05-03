"""Small fake MT5 client for local examples and tests."""

from __future__ import annotations

from typing import Any


class FakeMT5:
    """In-memory object with the read-only methods used by the telemetry agent."""

    def __init__(
        self,
        *,
        account: dict[str, Any] | None = None,
        ticks: dict[str, dict[str, Any]] | None = None,
        orders: list[dict[str, Any]] | None = None,
        positions: list[dict[str, Any]] | None = None,
        history_orders: list[dict[str, Any]] | None = None,
        history_deals: list[dict[str, Any]] | None = None,
    ) -> None:
        self.account = account or {"login": "12345678", "server": "DemoBroker-Server"}
        self.ticks = ticks or {"EURUSD": {"bid": 1.0821, "ask": 1.0823}}
        self.orders = orders or []
        self.positions = positions or []
        self.history_orders = history_orders or []
        self.history_deals = history_deals or []

    def account_info(self):
        return self.account

    def symbol_info_tick(self, symbol: str):
        return self.ticks.get(symbol, {})

    def orders_get(self):
        return self.orders

    def positions_get(self):
        return self.positions

    def history_orders_get(self, _from, _to):
        return self.history_orders

    def history_deals_get(self, _from, _to):
        return self.history_deals
