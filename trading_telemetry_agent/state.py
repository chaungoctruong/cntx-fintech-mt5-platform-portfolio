"""State diffing for read-only MT5 snapshots."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from trading_telemetry_agent.normalizer import record_id


@dataclass(frozen=True)
class MT5Snapshot:
    account: dict[str, Any] = field(default_factory=dict)
    ticks: dict[str, dict[str, Any]] = field(default_factory=dict)
    orders: list[dict[str, Any]] = field(default_factory=list)
    positions: list[dict[str, Any]] = field(default_factory=list)
    history_orders: list[dict[str, Any]] = field(default_factory=list)
    history_deals: list[dict[str, Any]] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class DetectedChange:
    change_type: str
    record: dict[str, Any]
    previous: dict[str, Any] | None = None


class AgentState:
    """Keep the last observed MT5 inventory and produce changes on each poll."""

    def __init__(self, *, emit_baseline: bool = False) -> None:
        self.emit_baseline = emit_baseline
        self.has_baseline = False
        self.orders_by_id: dict[str, dict[str, Any]] = {}
        self.positions_by_id: dict[str, dict[str, Any]] = {}
        self.history_order_ids: set[str] = set()
        self.history_deal_ids: set[str] = set()

    def diff(self, snapshot: MT5Snapshot) -> list[DetectedChange]:
        changes: list[DetectedChange] = []

        current_orders = self._index_records(snapshot.orders, "ticket", "order")
        current_positions = self._index_records(
            snapshot.positions,
            "ticket",
            "identifier",
            "position_id",
            "position",
        )
        current_history_orders = self._index_records(snapshot.history_orders, "ticket", "order")
        current_history_deals = self._index_records(snapshot.history_deals, "ticket", "deal")

        if self.has_baseline or self.emit_baseline:
            changes.extend(self._new_records("order_seen", current_orders, self.orders_by_id))
            changes.extend(self._position_changes(current_positions))
            changes.extend(
                self._new_history_records(
                    "history_order_seen",
                    current_history_orders,
                    self.history_order_ids,
                )
            )
            changes.extend(
                self._new_history_records(
                    "deal_seen",
                    current_history_deals,
                    self.history_deal_ids,
                )
            )

        self.orders_by_id = current_orders
        self.positions_by_id = current_positions
        self.history_order_ids.update(current_history_orders.keys())
        self.history_deal_ids.update(current_history_deals.keys())
        self.has_baseline = True
        return changes

    @staticmethod
    def _index_records(records: list[dict[str, Any]], *keys: str) -> dict[str, dict[str, Any]]:
        indexed: dict[str, dict[str, Any]] = {}
        for index, record in enumerate(records):
            item_id = record_id(record, *keys) or f"unknown-{index}"
            indexed[item_id] = record
        return indexed

    @staticmethod
    def _new_records(
        change_type: str,
        current: dict[str, dict[str, Any]],
        previous: dict[str, dict[str, Any]],
    ) -> list[DetectedChange]:
        return [
            DetectedChange(change_type=change_type, record=record)
            for item_id, record in current.items()
            if item_id not in previous
        ]

    def _new_history_records(
        self,
        change_type: str,
        current: dict[str, dict[str, Any]],
        seen_ids: set[str],
    ) -> list[DetectedChange]:
        return [
            DetectedChange(change_type=change_type, record=record)
            for item_id, record in current.items()
            if item_id not in seen_ids
        ]

    def _position_changes(self, current: dict[str, dict[str, Any]]) -> list[DetectedChange]:
        changes: list[DetectedChange] = []
        for position_id, record in current.items():
            previous = self.positions_by_id.get(position_id)
            if previous is None:
                changes.append(DetectedChange("position_opened", record))
            elif record != previous:
                changes.append(DetectedChange("position_updated", record, previous=previous))

        for position_id, previous in self.positions_by_id.items():
            if position_id not in current:
                changes.append(DetectedChange("position_closed", previous))

        return changes
