"""Canonical telemetry event types."""

from __future__ import annotations

from enum import Enum


class EventType(str, Enum):
    BOT_STARTED = "BOT_STARTED"
    SIGNAL_GENERATED = "SIGNAL_GENERATED"
    SIGNAL_REJECTED = "SIGNAL_REJECTED"
    RISK_REJECTED = "RISK_REJECTED"
    ORDER_INTENT = "ORDER_INTENT"
    ORDER_SENT = "ORDER_SENT"
    ORDER_REJECTED = "ORDER_REJECTED"
    ORDER_FILLED = "ORDER_FILLED"
    POSITION_OPENED = "POSITION_OPENED"
    POSITION_UPDATED = "POSITION_UPDATED"
    POSITION_CLOSED = "POSITION_CLOSED"
    TRADE_OUTCOME_LABELED = "TRADE_OUTCOME_LABELED"
    BOT_ERROR = "BOT_ERROR"
    BOT_STOPPED = "BOT_STOPPED"
    HEARTBEAT = "HEARTBEAT"


EVENT_TYPES = tuple(event.value for event in EventType)

BOT_EVENTS = (
    EventType.BOT_STARTED.value,
    EventType.BOT_STOPPED.value,
    EventType.HEARTBEAT.value,
)

DECISION_EVENTS = (
    EventType.SIGNAL_GENERATED.value,
    EventType.SIGNAL_REJECTED.value,
    EventType.RISK_REJECTED.value,
    EventType.ORDER_INTENT.value,
)

EXECUTION_EVENTS = (
    EventType.ORDER_SENT.value,
    EventType.ORDER_REJECTED.value,
    EventType.ORDER_FILLED.value,
)

POSITION_EVENTS = (
    EventType.POSITION_OPENED.value,
    EventType.POSITION_UPDATED.value,
    EventType.POSITION_CLOSED.value,
)

OUTCOME_EVENTS = (EventType.TRADE_OUTCOME_LABELED.value,)

ERROR_EVENTS = (EventType.BOT_ERROR.value,)


def is_valid_event_type(event_type: str) -> bool:
    """Return True when event_type is part of the canonical event contract."""
    if isinstance(event_type, EventType):
        event_type = event_type.value
    if not isinstance(event_type, str):
        return False
    return event_type.upper() in EVENT_TYPES
