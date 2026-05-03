"""Read-only MT5 polling agent."""

from __future__ import annotations

import time
from typing import Any

from trading_telemetry import TelemetryContext, TelemetryEmitter
from trading_telemetry.event_types import EventType
from trading_telemetry_agent.config import AgentConfig
from trading_telemetry_agent.mapper import correlation_for_record, event_for_change, symbol_for_record
from trading_telemetry_agent.mt5_reader import read_mt5_snapshot
from trading_telemetry_agent.state import AgentState, MT5Snapshot


class TradingTelemetryAgent:
    """Observe MT5 state and emit telemetry events through trading_telemetry."""

    def __init__(
        self,
        *,
        mt5_client: Any,
        context: TelemetryContext,
        config: AgentConfig | None = None,
        emitter: TelemetryEmitter | None = None,
        state: AgentState | None = None,
    ) -> None:
        self.mt5_client = mt5_client
        self.context = context
        self.config = config or AgentConfig()
        self.emitter = emitter or TelemetryEmitter(
            context,
            sink=self.config.sink,
            file_path=self.config.file_path,
        )
        self.state = state or AgentState(emit_baseline=self.config.emit_baseline)

    def poll_once(self) -> list[dict[str, Any]]:
        """Read one snapshot, diff it, and emit telemetry events."""
        snapshot = read_mt5_snapshot(self.mt5_client, self.config)
        emitted: list[dict[str, Any]] = []

        if self.config.emit_heartbeat:
            emitted.append(self._emit_heartbeat(snapshot))

        for error in snapshot.errors:
            emitted.append(
                self.emitter.emit(
                    EventType.BOT_ERROR,
                    {"source": "telemetry_agent", "message": error},
                    correlation_id=f"mt5-agent:{self.context.slot_id or 'slot'}:read-error",
                )
            )

        for change in self.state.diff(snapshot):
            event_type, payload = event_for_change(change)
            emitted.append(
                self.emitter.emit(
                    event_type,
                    payload,
                    symbol=symbol_for_record(change.record),
                    timeframe=self.config.timeframe,
                    correlation_id=correlation_for_record(self.context, change.record),
                )
            )

        return emitted

    def run_forever(self) -> None:
        """Poll forever until interrupted by the host process."""
        while True:
            self.poll_once()
            time.sleep(self.config.poll_interval_seconds)

    def _emit_heartbeat(self, snapshot: MT5Snapshot) -> dict[str, Any]:
        return self.emitter.emit(
            EventType.HEARTBEAT,
            {
                "source": "telemetry_agent",
                "account_snapshot": snapshot.account,
                "symbols": list(snapshot.ticks.keys()),
                "tick_snapshots": snapshot.ticks,
                "counts": {
                    "orders": len(snapshot.orders),
                    "positions": len(snapshot.positions),
                    "history_orders": len(snapshot.history_orders),
                    "history_deals": len(snapshot.history_deals),
                },
                "errors": snapshot.errors,
            },
            correlation_id=f"mt5-agent:{self.context.slot_id or 'slot'}:heartbeat",
        )
