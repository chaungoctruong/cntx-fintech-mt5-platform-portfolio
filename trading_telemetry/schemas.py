"""Pydantic schemas for the trading telemetry contract."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from trading_telemetry.correlation import validate_correlation_id
from trading_telemetry.event_types import EventType, is_valid_event_type
from trading_telemetry.privacy import assert_no_secrets


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


class SecretSafePayload(BaseModel):
    """Base payload model that rejects forbidden secret keys in nested fields."""

    model_config = ConfigDict(extra="allow")

    @model_validator(mode="after")
    def validate_no_secret_keys(self) -> "SecretSafePayload":
        assert_no_secrets(self.model_dump(mode="python"))
        return self


class SignalGeneratedPayload(SecretSafePayload):
    direction: str
    confidence: float = Field(ge=0, le=1)
    reason: str
    indicators: dict[str, Any] = Field(default_factory=dict)
    market_snapshot: dict[str, Any] = Field(default_factory=dict)
    risk_snapshot: dict[str, Any] = Field(default_factory=dict)


class OrderIntentPayload(SecretSafePayload):
    direction: str
    lot: float = Field(gt=0)
    entry_type: str
    expected_price: float | None = None
    sl: float | None = None
    tp: float | None = None
    reason: str
    confidence: float | None = Field(default=None, ge=0, le=1)
    risk_percent: float | None = Field(default=None, ge=0)


class OrderSentPayload(SecretSafePayload):
    mt5_order_ticket: str | int | None = None
    requested_price: float | None = None
    requested_lot: float = Field(gt=0)
    requested_sl: float | None = None
    requested_tp: float | None = None
    sent_at: datetime
    latency_ms: int | float | None = Field(default=None, ge=0)
    broker_response: dict[str, Any] = Field(default_factory=dict)


class OrderFilledPayload(SecretSafePayload):
    mt5_order_ticket: str | int | None = None
    mt5_deal_ticket: str | int | None = None
    fill_price: float
    fill_lot: float = Field(gt=0)
    slippage: float | None = None
    commission: float | None = None
    swap: float | None = None
    filled_at: datetime


class PositionClosedPayload(SecretSafePayload):
    mt5_position_ticket: str | int | None = None
    open_price: float
    close_price: float
    volume: float = Field(gt=0)
    pnl_amount: float
    pnl_percent: float | None = None
    opened_at: datetime
    closed_at: datetime
    exit_reason: str


class TradeOutcomePayload(SecretSafePayload):
    pnl_amount: float
    pnl_percent: float | None = None
    win_loss: str
    duration_seconds: int | float = Field(ge=0)
    max_favorable_excursion: float | None = None
    max_adverse_excursion: float | None = None
    exit_reason: str
    entry_regime: str | None = None
    exit_regime: str | None = None
    spread_at_entry: float | None = None
    slippage_total: float | None = None

    @field_validator("win_loss")
    @classmethod
    def validate_win_loss(cls, value: str) -> str:
        normalized = value.lower().strip()
        if normalized not in {"win", "loss", "breakeven"}:
            raise ValueError("win_loss must be win, loss, or breakeven")
        return normalized


class TelemetryEvent(BaseModel):
    event_id: UUID = Field(default_factory=uuid4)
    event_type: str
    schema_version: int = 1
    occurred_at: datetime = Field(default_factory=utc_now)
    emitted_at: datetime | None = None
    correlation_id: str
    customer_id: str | None = None
    account_id: str | None = None
    deployment_id: str | None = None
    bot_id: str | None = None
    bot_version: str | None = None
    runner_id: str | None = None
    slot_id: str | None = None
    mt5_login: str | None = None
    broker_server: str | None = None
    symbol: str | None = None
    timeframe: str | None = None
    payload: dict[str, Any] = Field(default_factory=dict)

    model_config = ConfigDict(extra="forbid")

    @field_validator("event_type", mode="before")
    @classmethod
    def validate_event_type(cls, value: str | EventType) -> str:
        if isinstance(value, EventType):
            value = value.value
        if not isinstance(value, str) or not is_valid_event_type(value):
            raise ValueError(f"unknown telemetry event_type: {value}")
        return value.upper()

    @field_validator("schema_version")
    @classmethod
    def validate_schema_version(cls, value: int) -> int:
        if value < 1:
            raise ValueError("schema_version must be >= 1")
        return value

    @field_validator("correlation_id")
    @classmethod
    def validate_correlation(cls, value: str) -> str:
        if not validate_correlation_id(value):
            raise ValueError("correlation_id must be non-empty and contain only safe characters")
        return value.strip()

    @field_validator("payload")
    @classmethod
    def validate_payload(cls, value: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(value, dict):
            raise TypeError("payload must be a dict")
        assert_no_secrets(value)
        return value

    def to_json_dict(self) -> dict[str, Any]:
        """Return a JSON-serializable event dict."""
        return self.model_dump(mode="json")
