"""Map observed MT5 records into trading_telemetry payloads."""

from __future__ import annotations

from typing import Any

from trading_telemetry.context import TelemetryContext
from trading_telemetry.correlation import validate_correlation_id
from trading_telemetry.event_types import EventType
from trading_telemetry_agent.normalizer import first_present, record_id, record_time
from trading_telemetry_agent.state import DetectedChange


def correlation_for_record(context: TelemetryContext, record: dict[str, Any]) -> str:
    ticket = first_present(
        record,
        "position_id",
        "position",
        "identifier",
        "ticket",
        "order",
        "deal",
        default="unknown",
    )
    account = context.account_id or context.mt5_login or "account"
    deployment = context.deployment_id or "deployment"
    raw = f"mt5:{account}:{deployment}:{ticket}"
    cleaned = "".join(char if char.isalnum() or char in "_.:-" else "_" for char in raw)
    if validate_correlation_id(cleaned):
        return cleaned
    return f"mt5:{account}:{ticket}"[:200].rstrip("_.:-")


def symbol_for_record(record: dict[str, Any], fallback: str | None = None) -> str | None:
    value = first_present(record, "symbol", "instrument", default=fallback)
    return str(value) if value is not None else None


def event_for_change(change: DetectedChange) -> tuple[str, dict[str, Any]]:
    record = change.record
    if change.change_type == "order_seen":
        return EventType.ORDER_SENT.value, _order_payload(record)
    if change.change_type == "deal_seen":
        return EventType.ORDER_FILLED.value, _deal_payload(record)
    if change.change_type == "position_opened":
        return EventType.POSITION_OPENED.value, _position_payload(record, status="opened")
    if change.change_type == "position_updated":
        return EventType.POSITION_UPDATED.value, _position_payload(
            record,
            status="updated",
            previous=change.previous,
        )
    if change.change_type == "position_closed":
        return EventType.POSITION_CLOSED.value, _position_payload(record, status="closed")
    if change.change_type == "history_order_seen":
        return EventType.ORDER_SENT.value, _order_payload(record, observed_from_history=True)
    raise ValueError(f"unsupported change_type: {change.change_type}")


def _order_payload(record: dict[str, Any], *, observed_from_history: bool = False) -> dict[str, Any]:
    return {
        "source": "mt5_polling",
        "observed_from_history": observed_from_history,
        "mt5_order_ticket": record_id(record, "ticket", "order"),
        "requested_price": first_present(record, "price_open", "price_current", "price"),
        "requested_lot": first_present(record, "volume_initial", "volume_current", "volume"),
        "requested_sl": first_present(record, "sl"),
        "requested_tp": first_present(record, "tp"),
        "order_type": first_present(record, "type"),
        "state": first_present(record, "state"),
        "time_setup": record_time(record, "time_setup", "time", "time_done").isoformat(),
        "raw": record,
    }


def _deal_payload(record: dict[str, Any]) -> dict[str, Any]:
    return {
        "source": "mt5_polling",
        "mt5_order_ticket": record_id(record, "order"),
        "mt5_deal_ticket": record_id(record, "ticket", "deal"),
        "mt5_position_ticket": record_id(record, "position_id", "position"),
        "fill_price": first_present(record, "price"),
        "fill_lot": first_present(record, "volume"),
        "slippage": None,
        "commission": first_present(record, "commission"),
        "swap": first_present(record, "swap"),
        "profit": first_present(record, "profit"),
        "filled_at": record_time(record, "time").isoformat(),
        "raw": record,
    }


def _position_payload(
    record: dict[str, Any],
    *,
    status: str,
    previous: dict[str, Any] | None = None,
) -> dict[str, Any]:
    payload = {
        "source": "mt5_polling",
        "status": status,
        "mt5_position_ticket": record_id(record, "ticket", "identifier", "position_id", "position"),
        "direction": first_present(record, "type"),
        "open_price": first_present(record, "price_open"),
        "close_price": first_present(record, "price_current"),
        "volume": first_present(record, "volume"),
        "pnl_amount": first_present(record, "profit"),
        "swap": first_present(record, "swap"),
        "opened_at": record_time(record, "time").isoformat(),
        "observed_at": record_time(record, "time_update", "time").isoformat(),
        "exit_reason": "not_present_in_current_positions" if status == "closed" else None,
        "raw": record,
    }
    if previous is not None:
        payload["previous"] = previous
    return payload
