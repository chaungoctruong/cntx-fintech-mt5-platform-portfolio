from __future__ import annotations

import time
from dataclasses import asdict, dataclass, field
try:
    from enum import StrEnum
except ImportError:  # Python 3.10 compatibility.
    from enum import Enum

    class StrEnum(str, Enum):
        def __str__(self) -> str:
            return str(self.value)
from typing import Any, Callable


class RunnerProfileClass(StrEnum):
    LIGHT = "light"
    NORMAL = "normal"
    HEAVY = "heavy"


class SlotState(StrEnum):
    EMPTY = "EMPTY"
    PREPARING = "PREPARING"
    VERIFYING = "VERIFYING"
    READY = "READY"
    ACTIVE = "ACTIVE"
    DEGRADED = "DEGRADED"
    BROKEN = "BROKEN"
    STOPPING = "STOPPING"
    STOPPED = "STOPPED"
    REBUILDING = "REBUILDING"


class SlotFailureCategory(StrEnum):
    PROCESS = "process_failure"
    MT5 = "mt5_failure"
    CREDENTIAL = "credential_failure"
    STATE_SYNC = "state_sync_failure"
    RISK_GUARD = "risk_guard_failure"
    COMMAND = "command_failure"
    UNKNOWN = "unknown_failure"


_INTERACTIVE_HANDOFF_METADATA_KEYS = frozenset(
    {
        "interactive_handoff_pending",
        "interactive_handoff_requested_at",
        "interactive_handoff_deadline_at",
        "interactive_handoff_target_session_id",
        "interactive_handoff_error",
    }
)


@dataclass(slots=True)
class SlotBinding:
    account_id: str
    deployment_id: str
    login: str
    server: str
    bot_name: str
    bot_version: str
    runtime_language: str
    entrypoint: str
    config_path: str
    trace_id: str = ""
    command_id: str = ""
    profile_class: str = RunnerProfileClass.NORMAL
    strategy_tags: list[str] = field(default_factory=list)
    resource_hints: dict[str, Any] = field(default_factory=dict)
    risk_policy: dict[str, Any] = field(default_factory=dict)
    strategy_params: dict[str, Any] = field(default_factory=dict)
    broker_metadata: dict[str, Any] = field(default_factory=dict)
    requested_at: float = field(default_factory=time.time)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> SlotBinding | None:
        if not data:
            return None
        return cls(
            account_id=str(data.get("account_id") or "").strip(),
            deployment_id=str(data.get("deployment_id") or "").strip(),
            login=str(data.get("login") or "").strip(),
            server=str(data.get("server") or "").strip(),
            bot_name=str(data.get("bot_name") or "").strip(),
            bot_version=str(data.get("bot_version") or "").strip(),
            runtime_language=str(data.get("runtime_language") or "").strip(),
            entrypoint=str(data.get("entrypoint") or "").strip(),
            config_path=str(data.get("config_path") or "").strip(),
            trace_id=str(data.get("trace_id") or "").strip(),
            command_id=str(data.get("command_id") or "").strip(),
            profile_class=str(data.get("profile_class") or RunnerProfileClass.NORMAL),
            strategy_tags=list(data.get("strategy_tags") or []),
            resource_hints=dict(data.get("resource_hints") or {}),
            risk_policy=dict(data.get("risk_policy") or {}),
            strategy_params=dict(data.get("strategy_params") or {}),
            broker_metadata=dict(data.get("broker_metadata") or {}),
            requested_at=float(data.get("requested_at") or time.time()),
        )


@dataclass(slots=True)
class SlotRuntimeRecord:
    slot_id: str
    runner_id: str
    runner_profile: str
    state: SlotState = SlotState.EMPTY
    sticky_account_id: str = ""
    binding: SlotBinding | None = None
    worker_pid: int | None = None
    terminal_path: str = ""
    last_reason: str = ""
    last_error: str = ""
    failure_category: str = ""
    state_version: int = 0
    heartbeat_at: float = 0.0
    updated_at: float = field(default_factory=time.time)
    metadata: dict[str, Any] = field(default_factory=dict)

    def clone(self) -> SlotRuntimeRecord:
        return SlotRuntimeRecord.from_dict(self.to_dict())

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["state"] = self.state.value
        data["binding"] = self.binding.to_dict() if self.binding else None
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> SlotRuntimeRecord:
        return cls(
            slot_id=str(data.get("slot_id") or "").strip(),
            runner_id=str(data.get("runner_id") or "").strip(),
            runner_profile=str(data.get("runner_profile") or RunnerProfileClass.NORMAL),
            state=SlotState(str(data.get("state") or SlotState.EMPTY)),
            sticky_account_id=str(data.get("sticky_account_id") or "").strip(),
            binding=SlotBinding.from_dict(data.get("binding")),
            worker_pid=int(data.get("worker_pid")) if data.get("worker_pid") not in (None, "") else None,
            terminal_path=str(data.get("terminal_path") or "").strip(),
            last_reason=str(data.get("last_reason") or "").strip(),
            last_error=str(data.get("last_error") or "").strip(),
            failure_category=str(data.get("failure_category") or "").strip(),
            state_version=int(data.get("state_version") or 0),
            heartbeat_at=float(data.get("heartbeat_at") or 0.0),
            updated_at=float(data.get("updated_at") or time.time()),
            metadata=dict(data.get("metadata") or {}),
        )

    @property
    def account_id(self) -> str:
        if self.binding:
            return self.binding.account_id
        return self.sticky_account_id

    @property
    def deployment_id(self) -> str:
        return self.binding.deployment_id if self.binding else ""

    def set_binding(self, binding: SlotBinding, terminal_path: str) -> None:
        self.binding = binding
        self.sticky_account_id = binding.account_id
        self.terminal_path = terminal_path
        legacy_standby_prefix = "park" + "ing_"
        for key in list(self.metadata):
            if key in _INTERACTIVE_HANDOFF_METADATA_KEYS or key.startswith(legacy_standby_prefix):
                self.metadata.pop(key, None)
        self.updated_at = time.time()

    def clear_binding(self, keep_sticky: bool = True) -> None:
        sticky = self.sticky_account_id if keep_sticky else ""
        self.binding = None
        self.worker_pid = None
        self.terminal_path = ""
        self.last_reason = ""
        self.last_error = ""
        self.failure_category = ""
        for key in list(self.metadata):
            if (
                key == "adapter_pid"
                or key.startswith("mt5_")
                or key.startswith("last_mt5_")
                or key.startswith("park" + "ing_")
                or key in _INTERACTIVE_HANDOFF_METADATA_KEYS
            ):
                self.metadata.pop(key, None)
        self.sticky_account_id = sticky
        self.updated_at = time.time()

    def release_sticky_reservation(self, *, reason: str = "sticky_idle_midnight_release") -> str:
        previous = self.sticky_account_id
        if not previous:
            return ""
        self.sticky_account_id = ""
        self.last_reason = str(reason or "").strip()
        self.metadata["sticky_released_account_id"] = previous
        self.metadata["sticky_released_at"] = time.time()
        self.metadata["sticky_release_reason"] = self.last_reason
        self.state_version += 1
        self.updated_at = time.time()
        return previous


class SlotStateMachine:
    _ALLOWED: dict[SlotState, set[SlotState]] = {
        SlotState.EMPTY: {SlotState.PREPARING, SlotState.VERIFYING},
        SlotState.PREPARING: {SlotState.READY, SlotState.BROKEN, SlotState.STOPPING},
        SlotState.VERIFYING: {SlotState.READY, SlotState.DEGRADED, SlotState.BROKEN, SlotState.STOPPING},
        SlotState.READY: {SlotState.PREPARING, SlotState.ACTIVE, SlotState.STOPPING, SlotState.BROKEN, SlotState.VERIFYING, SlotState.DEGRADED},
        SlotState.ACTIVE: {SlotState.DEGRADED, SlotState.STOPPING, SlotState.BROKEN},
        SlotState.DEGRADED: {SlotState.ACTIVE, SlotState.BROKEN, SlotState.STOPPING, SlotState.READY},
        SlotState.BROKEN: {SlotState.REBUILDING, SlotState.STOPPING},
        SlotState.STOPPING: {SlotState.READY, SlotState.STOPPED, SlotState.BROKEN},
        SlotState.STOPPED: {SlotState.READY, SlotState.REBUILDING, SlotState.EMPTY, SlotState.PREPARING, SlotState.VERIFYING},
        SlotState.REBUILDING: {SlotState.READY, SlotState.BROKEN},
    }

    def __init__(
        self,
        record: SlotRuntimeRecord,
        *,
        persist: Callable[[SlotRuntimeRecord], None] | None = None,
        emit: Callable[[SlotRuntimeRecord, SlotState, str], None] | None = None,
    ) -> None:
        self.record = record
        self._persist = persist
        self._emit = emit

    def can_transition(self, new_state: SlotState) -> bool:
        if new_state == self.record.state:
            return True
        return new_state in self._ALLOWED.get(self.record.state, set())

    def transition(
        self,
        new_state: SlotState,
        *,
        reason: str = "",
        error: str = "",
        failure_category: str = "",
        metadata: dict[str, Any] | None = None,
    ) -> SlotRuntimeRecord:
        if not self.can_transition(new_state):
            raise ValueError(
                "Invalid slot transition slot=%s from=%s to=%s"
                % (self.record.slot_id, self.record.state.value, new_state.value)
            )
        previous = self.record.state
        self.record.state = new_state
        self.record.last_reason = str(reason or "").strip()
        self.record.last_error = str(error or "").strip()
        self.record.failure_category = str(failure_category or "").strip()
        self.record.updated_at = time.time()
        self.record.state_version += 1
        if metadata:
            self.record.metadata.update(metadata)
        if self._persist is not None:
            self._persist(self.record)
        if self._emit is not None:
            self._emit(self.record, previous, reason)
        return self.record


def runner_profile_supports(bot_profile: str, runner_profile: str) -> bool:
    rank = {
        RunnerProfileClass.LIGHT.value: 0,
        RunnerProfileClass.NORMAL.value: 1,
        RunnerProfileClass.HEAVY.value: 2,
    }
    bot_rank = rank.get(str(bot_profile or RunnerProfileClass.NORMAL).lower(), 1)
    runner_rank = rank.get(str(runner_profile or RunnerProfileClass.NORMAL).lower(), 1)
    return runner_rank >= bot_rank
