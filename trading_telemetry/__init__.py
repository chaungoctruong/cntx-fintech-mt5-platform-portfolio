"""Research-grade trading telemetry helpers for Spider AI / CNTx Labs."""

from trading_telemetry.context import TelemetryContext, build_base_event_context
from trading_telemetry.correlation import (
    derive_child_correlation_id,
    new_correlation_id,
    validate_correlation_id,
)
from trading_telemetry.emitter import TelemetryEmitter
from trading_telemetry.event_types import (
    BOT_EVENTS,
    DECISION_EVENTS,
    ERROR_EVENTS,
    EVENT_TYPES,
    EXECUTION_EVENTS,
    OUTCOME_EVENTS,
    POSITION_EVENTS,
    EventType,
    is_valid_event_type,
)
from trading_telemetry.schemas import (
    OrderFilledPayload,
    OrderIntentPayload,
    OrderSentPayload,
    PositionClosedPayload,
    SignalGeneratedPayload,
    TelemetryEvent,
    TradeOutcomePayload,
)

__all__ = [
    "BOT_EVENTS",
    "DECISION_EVENTS",
    "ERROR_EVENTS",
    "EVENT_TYPES",
    "EXECUTION_EVENTS",
    "OUTCOME_EVENTS",
    "POSITION_EVENTS",
    "EventType",
    "OrderFilledPayload",
    "OrderIntentPayload",
    "OrderSentPayload",
    "PositionClosedPayload",
    "SignalGeneratedPayload",
    "TelemetryContext",
    "TelemetryEmitter",
    "TelemetryEvent",
    "TradeOutcomePayload",
    "build_base_event_context",
    "derive_child_correlation_id",
    "is_valid_event_type",
    "new_correlation_id",
    "validate_correlation_id",
]
