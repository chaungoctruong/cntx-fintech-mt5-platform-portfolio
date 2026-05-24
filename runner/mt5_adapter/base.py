from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol

from runner.models.slot_runtime import SlotRuntimeRecord


@dataclass(slots=True)
class MT5OrderResult:
    accepted: bool
    reason: str = ""
    payload: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class MT5SlotSession:
    slot_id: str
    terminal_path: str
    worker_pid: int | None
    account_id: str
    deployment_id: str
    binding_snapshot: dict[str, Any] = field(default_factory=dict)
    runtime_owner_token: str = ""
    runtime_generation: int = 0


class SlotExecutionAdapter(Protocol):
    def resolve_terminal_path(self, slot_id: str) -> str:
        ...

    def start_or_attach(self, record: SlotRuntimeRecord, timeout_sec: float) -> MT5SlotSession:
        ...

    def sync_state(self, session: MT5SlotSession) -> dict[str, Any]:
        ...

    def place_order(self, session: MT5SlotSession, request: dict[str, Any]) -> MT5OrderResult:
        ...

    def close_order(self, session: MT5SlotSession, request: dict[str, Any]) -> MT5OrderResult:
        ...

    def cancel_order(self, session: MT5SlotSession, request: dict[str, Any]) -> MT5OrderResult:
        ...

    def cancel_pending_orders(self, session: MT5SlotSession, request: dict[str, Any]) -> MT5OrderResult:
        ...
