"""Worker-side telemetry emitter.

The emitter never writes directly to PostgreSQL. Phase 1 supports stdout, file, and noop sinks.
Redis and backend HTTP sinks can be added later without changing the event contract.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from trading_telemetry.context import TelemetryContext
from trading_telemetry.correlation import new_correlation_id
from trading_telemetry.event_types import EventType
from trading_telemetry.privacy import sanitize_payload
from trading_telemetry.schemas import TelemetryEvent


class TelemetryEmitter:
    """Emit validated telemetry events to a safe local sink."""

    VALID_SINKS = {"stdout", "file", "noop"}

    def __init__(
        self,
        context: TelemetryContext | dict[str, Any],
        sink: str = "stdout",
        file_path: str | Path | None = None,
    ) -> None:
        if sink not in self.VALID_SINKS:
            raise ValueError(f"unsupported telemetry sink: {sink}")
        if sink == "file" and file_path is None:
            raise ValueError("file_path is required when sink='file'")

        self.context = (
            context if isinstance(context, TelemetryContext) else TelemetryContext.from_mapping(context)
        )
        self.sink = sink
        self.file_path = Path(file_path) if file_path is not None else None

    def emit(
        self,
        event_type: str | EventType,
        payload: dict[str, Any],
        *,
        symbol: str | None = None,
        timeframe: str | None = None,
        correlation_id: str | None = None,
        occurred_at: datetime | None = None,
    ) -> dict[str, Any]:
        """Build, validate, sanitize, and write one telemetry event."""
        safe_payload = sanitize_payload(payload, drop_keys=True)
        now = datetime.now(timezone.utc)
        event = TelemetryEvent(
            event_type=event_type.value if isinstance(event_type, EventType) else event_type,
            schema_version=1,
            occurred_at=occurred_at or now,
            emitted_at=now,
            correlation_id=correlation_id or new_correlation_id(),
            symbol=symbol,
            timeframe=timeframe,
            payload=safe_payload,
            **self.context.to_event_fields(),
        )
        event_dict = event.to_json_dict()
        self._write(event_dict)
        return event_dict

    def emit_signal_generated(
        self,
        *,
        direction: str,
        confidence: float,
        reason: str,
        indicators: dict[str, Any],
        market_snapshot: dict[str, Any] | None = None,
        risk_snapshot: dict[str, Any] | None = None,
        symbol: str | None = None,
        timeframe: str | None = None,
        correlation_id: str | None = None,
    ) -> dict[str, Any]:
        payload = {
            "direction": direction,
            "confidence": confidence,
            "reason": reason,
            "indicators": indicators,
            "market_snapshot": market_snapshot or {},
            "risk_snapshot": risk_snapshot or {},
        }
        return self.emit(
            EventType.SIGNAL_GENERATED,
            payload,
            symbol=symbol,
            timeframe=timeframe,
            correlation_id=correlation_id,
        )

    def emit_order_intent(
        self,
        *,
        direction: str,
        lot: float,
        entry_type: str,
        expected_price: float | None,
        sl: float | None,
        tp: float | None,
        reason: str,
        confidence: float | None = None,
        risk_percent: float | None = None,
        symbol: str | None = None,
        timeframe: str | None = None,
        correlation_id: str | None = None,
    ) -> dict[str, Any]:
        payload = {
            "direction": direction,
            "lot": lot,
            "entry_type": entry_type,
            "expected_price": expected_price,
            "sl": sl,
            "tp": tp,
            "reason": reason,
            "confidence": confidence,
            "risk_percent": risk_percent,
        }
        return self.emit(
            EventType.ORDER_INTENT,
            payload,
            symbol=symbol,
            timeframe=timeframe,
            correlation_id=correlation_id,
        )

    def emit_order_sent(
        self,
        *,
        mt5_order_ticket: str | int | None,
        requested_price: float | None,
        requested_lot: float,
        requested_sl: float | None,
        requested_tp: float | None,
        sent_at: datetime,
        latency_ms: int | float | None = None,
        broker_response: dict[str, Any] | None = None,
        symbol: str | None = None,
        timeframe: str | None = None,
        correlation_id: str | None = None,
    ) -> dict[str, Any]:
        payload = {
            "mt5_order_ticket": mt5_order_ticket,
            "requested_price": requested_price,
            "requested_lot": requested_lot,
            "requested_sl": requested_sl,
            "requested_tp": requested_tp,
            "sent_at": sent_at,
            "latency_ms": latency_ms,
            "broker_response": broker_response or {},
        }
        return self.emit(
            EventType.ORDER_SENT,
            payload,
            symbol=symbol,
            timeframe=timeframe,
            correlation_id=correlation_id,
        )

    def emit_order_filled(
        self,
        *,
        mt5_order_ticket: str | int | None,
        mt5_deal_ticket: str | int | None,
        fill_price: float,
        fill_lot: float,
        slippage: float | None,
        commission: float | None,
        swap: float | None,
        filled_at: datetime,
        symbol: str | None = None,
        timeframe: str | None = None,
        correlation_id: str | None = None,
    ) -> dict[str, Any]:
        payload = {
            "mt5_order_ticket": mt5_order_ticket,
            "mt5_deal_ticket": mt5_deal_ticket,
            "fill_price": fill_price,
            "fill_lot": fill_lot,
            "slippage": slippage,
            "commission": commission,
            "swap": swap,
            "filled_at": filled_at,
        }
        return self.emit(
            EventType.ORDER_FILLED,
            payload,
            symbol=symbol,
            timeframe=timeframe,
            correlation_id=correlation_id,
        )

    def emit_position_closed(
        self,
        *,
        mt5_position_ticket: str | int | None,
        open_price: float,
        close_price: float,
        volume: float,
        pnl_amount: float,
        pnl_percent: float | None,
        opened_at: datetime,
        closed_at: datetime,
        exit_reason: str,
        symbol: str | None = None,
        timeframe: str | None = None,
        correlation_id: str | None = None,
    ) -> dict[str, Any]:
        payload = {
            "mt5_position_ticket": mt5_position_ticket,
            "open_price": open_price,
            "close_price": close_price,
            "volume": volume,
            "pnl_amount": pnl_amount,
            "pnl_percent": pnl_percent,
            "opened_at": opened_at,
            "closed_at": closed_at,
            "exit_reason": exit_reason,
        }
        return self.emit(
            EventType.POSITION_CLOSED,
            payload,
            symbol=symbol,
            timeframe=timeframe,
            correlation_id=correlation_id,
        )

    def emit_trade_outcome(
        self,
        *,
        pnl_amount: float,
        pnl_percent: float | None,
        win_loss: str,
        duration_seconds: int | float,
        max_favorable_excursion: float | None,
        max_adverse_excursion: float | None,
        exit_reason: str,
        entry_regime: str | None,
        exit_regime: str | None,
        spread_at_entry: float | None,
        slippage_total: float | None,
        symbol: str | None = None,
        timeframe: str | None = None,
        correlation_id: str | None = None,
    ) -> dict[str, Any]:
        payload = {
            "pnl_amount": pnl_amount,
            "pnl_percent": pnl_percent,
            "win_loss": win_loss,
            "duration_seconds": duration_seconds,
            "max_favorable_excursion": max_favorable_excursion,
            "max_adverse_excursion": max_adverse_excursion,
            "exit_reason": exit_reason,
            "entry_regime": entry_regime,
            "exit_regime": exit_regime,
            "spread_at_entry": spread_at_entry,
            "slippage_total": slippage_total,
        }
        return self.emit(
            EventType.TRADE_OUTCOME_LABELED,
            payload,
            symbol=symbol,
            timeframe=timeframe,
            correlation_id=correlation_id,
        )

    def emit_bot_error(
        self,
        *,
        message: str,
        error_type: str | None = None,
        details: dict[str, Any] | None = None,
        correlation_id: str | None = None,
    ) -> dict[str, Any]:
        payload = {
            "message": message,
            "error_type": error_type,
            "details": details or {},
        }
        return self.emit(EventType.BOT_ERROR, payload, correlation_id=correlation_id)

    def _write(self, event: dict[str, Any]) -> None:
        line = json.dumps(event, ensure_ascii=True, sort_keys=True)
        if self.sink == "noop":
            return
        if self.sink == "stdout":
            print(line, flush=True)
            return
        if self.sink == "file":
            assert self.file_path is not None
            self.file_path.parent.mkdir(parents=True, exist_ok=True)
            with self.file_path.open("a", encoding="utf-8") as handle:
                handle.write(line + "\n")
