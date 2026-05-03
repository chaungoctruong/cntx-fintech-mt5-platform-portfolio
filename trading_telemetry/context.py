"""Telemetry identity context carried by worker-side events."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any


@dataclass(frozen=True)
class TelemetryContext:
    customer_id: str | None = None
    account_id: str | None = None
    deployment_id: str | None = None
    bot_id: str | None = None
    bot_version: str | None = None
    runner_id: str | None = None
    slot_id: str | None = None
    mt5_login: str | None = None
    broker_server: str | None = None

    def to_event_fields(self) -> dict[str, str | None]:
        """Return context fields that are safe for telemetry envelopes."""
        return asdict(self)

    @classmethod
    def from_mapping(cls, data: dict[str, Any]) -> "TelemetryContext":
        allowed = cls.__dataclass_fields__.keys()
        return cls(**{key: data.get(key) for key in allowed})


def build_base_event_context(
    *,
    customer_id: str | None = None,
    account_id: str | None = None,
    deployment_id: str | None = None,
    bot_id: str | None = None,
    bot_version: str | None = None,
    runner_id: str | None = None,
    slot_id: str | None = None,
    mt5_login: str | None = None,
    broker_server: str | None = None,
) -> TelemetryContext:
    """Build the non-secret context shared by telemetry events."""
    return TelemetryContext(
        customer_id=customer_id,
        account_id=account_id,
        deployment_id=deployment_id,
        bot_id=bot_id,
        bot_version=bot_version,
        runner_id=runner_id,
        slot_id=slot_id,
        mt5_login=mt5_login,
        broker_server=broker_server,
    )


def merge_context_with_payload(
    context: TelemetryContext | dict[str, Any],
    payload: dict[str, Any],
) -> dict[str, Any]:
    """Return a dict that combines context fields with a payload field."""
    telemetry_context = (
        context if isinstance(context, TelemetryContext) else TelemetryContext.from_mapping(context)
    )
    return {**telemetry_context.to_event_fields(), "payload": payload}
