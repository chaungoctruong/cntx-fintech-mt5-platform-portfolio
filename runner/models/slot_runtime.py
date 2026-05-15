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
    CREATED = "CREATED"
    SEEDED = "SEEDED"
    PROVISIONING = "PROVISIONING"
    RESIDENT_STARTING = "RESIDENT_STARTING"
    TERMINAL_LAUNCHED = "TERMINAL_LAUNCHED"
    IPC_CHECKING = "IPC_CHECKING"
    IPC_READY = "IPC_READY"
    WARM_IDLE = "WARM_IDLE"
    RESERVED = "RESERVED"
    RUNNING = "RUNNING"
    PREPARING = "PREPARING"
    VERIFYING = "VERIFYING"
    READY = "READY"
    ACTIVE = "ACTIVE"
    DEGRADED = "DEGRADED"
    BROKEN = "BROKEN"
    REJECTED = "REJECTED"
    STOPPING = "STOPPING"
    STOPPED = "STOPPED"
    REBUILDING = "REBUILDING"
    EXECUTOR_PREPARING = "EXECUTOR_PREPARING"
    EXECUTOR_READY = "EXECUTOR_READY"
    LISTENING = "LISTENING"
    EXECUTOR_STOPPING = "EXECUTOR_STOPPING"
    EXECUTOR_BROKEN = "EXECUTOR_BROKEN"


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

    def mark_ipc_ready(
        self,
        *,
        broker: str = "",
        server: str = "",
        reason: str = "ipc_healthcheck_pass",
        now: float | None = None,
    ) -> None:
        observed_at = float(now if now is not None else time.time())
        self.metadata["ipc_ready"] = True
        self.metadata["broker"] = str(broker or self.metadata.get("broker") or "").strip()
        self.metadata["server"] = str(server or self.metadata.get("server") or "").strip()
        self.metadata["last_ipc_healthcheck_at"] = observed_at
        self.metadata["last_ipc_healthcheck_result"] = "PASS"
        self.metadata["ipc_ready_reason"] = str(reason or "ipc_healthcheck_pass").strip()
        self.metadata["provisioned_at"] = observed_at
        self.updated_at = observed_at

    def mark_resident_owner(
        self,
        *,
        worker_pid: int | None,
        terminal_pid: int | None = None,
        status: str = "resident_alive",
        now: float | None = None,
    ) -> None:
        observed_at = float(now if now is not None else time.time())
        self.metadata["resident_worker_owner"] = True
        self.metadata["resident_worker_pid"] = int(worker_pid or 0)
        if terminal_pid is not None:
            self.metadata["terminal_pid"] = int(terminal_pid or 0)
        self.metadata["resident_worker_status"] = str(status or "resident_alive").strip()
        self.metadata["resident_worker_heartbeat_at"] = observed_at
        self.updated_at = observed_at

    def clear_resident_owner(self, *, reason: str = "") -> None:
        self.metadata["resident_worker_owner"] = False
        self.metadata["resident_worker_status"] = str(reason or "resident_worker_cleared").strip()
        self.updated_at = time.time()

    def mark_ipc_not_ready(
        self,
        *,
        reason: str,
        attempts: int | None = None,
        rejected: bool = False,
        now: float | None = None,
    ) -> None:
        observed_at = float(now if now is not None else time.time())
        self.metadata["ipc_ready"] = False
        self.metadata["last_ipc_healthcheck_at"] = observed_at
        self.metadata["last_ipc_healthcheck_result"] = str(reason or "FAIL").strip()
        self.metadata["degraded_reason"] = str(reason or "ipc_healthcheck_failed").strip()
        if attempts is not None:
            self.metadata["provision_attempts"] = int(attempts or 0)
        self.state = SlotState.REJECTED if rejected else SlotState.DEGRADED
        self.last_reason = str(reason or "").strip()
        self.failure_category = SlotFailureCategory.MT5
        self.updated_at = observed_at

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
            if not keep_sticky and key.startswith("sticky_account_"):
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
        SlotState.EMPTY: {SlotState.CREATED, SlotState.SEEDED, SlotState.PREPARING, SlotState.VERIFYING, SlotState.EXECUTOR_PREPARING},
        SlotState.CREATED: {SlotState.SEEDED, SlotState.REBUILDING, SlotState.EMPTY},
        SlotState.SEEDED: {SlotState.PROVISIONING, SlotState.RESIDENT_STARTING, SlotState.REBUILDING, SlotState.DEGRADED, SlotState.REJECTED, SlotState.EMPTY},
        SlotState.PROVISIONING: {SlotState.RESIDENT_STARTING, SlotState.IPC_READY, SlotState.DEGRADED, SlotState.REJECTED, SlotState.BROKEN, SlotState.STOPPING},
        SlotState.RESIDENT_STARTING: {SlotState.TERMINAL_LAUNCHED, SlotState.DEGRADED, SlotState.REBUILDING, SlotState.STOPPING},
        SlotState.TERMINAL_LAUNCHED: {SlotState.IPC_CHECKING, SlotState.DEGRADED, SlotState.REBUILDING, SlotState.STOPPING},
        SlotState.IPC_CHECKING: {SlotState.IPC_READY, SlotState.DEGRADED, SlotState.REBUILDING, SlotState.STOPPING},
        SlotState.IPC_READY: {SlotState.WARM_IDLE, SlotState.IPC_CHECKING, SlotState.PREPARING, SlotState.VERIFYING, SlotState.DEGRADED, SlotState.REBUILDING, SlotState.STOPPING, SlotState.BROKEN, SlotState.EXECUTOR_PREPARING},
        SlotState.WARM_IDLE: {SlotState.RESERVED, SlotState.PREPARING, SlotState.IPC_CHECKING, SlotState.DEGRADED, SlotState.REBUILDING, SlotState.STOPPING, SlotState.BROKEN, SlotState.EXECUTOR_PREPARING},
        SlotState.RESERVED: {SlotState.RUNNING, SlotState.PREPARING, SlotState.STOPPING, SlotState.DEGRADED},
        SlotState.PREPARING: {SlotState.READY, SlotState.IPC_READY, SlotState.DEGRADED, SlotState.BROKEN, SlotState.STOPPING},
        SlotState.VERIFYING: {SlotState.READY, SlotState.DEGRADED, SlotState.BROKEN, SlotState.STOPPING},
        SlotState.READY: {SlotState.PREPARING, SlotState.ACTIVE, SlotState.RUNNING, SlotState.IPC_READY, SlotState.WARM_IDLE, SlotState.STOPPING, SlotState.BROKEN, SlotState.VERIFYING, SlotState.DEGRADED, SlotState.EXECUTOR_PREPARING},
        SlotState.ACTIVE: {SlotState.DEGRADED, SlotState.STOPPING, SlotState.BROKEN},
        SlotState.RUNNING: {SlotState.STOPPING, SlotState.DEGRADED, SlotState.BROKEN},
        SlotState.DEGRADED: {SlotState.ACTIVE, SlotState.BROKEN, SlotState.STOPPING, SlotState.READY, SlotState.REBUILDING, SlotState.PROVISIONING, SlotState.RESIDENT_STARTING, SlotState.IPC_READY, SlotState.REJECTED},
        SlotState.BROKEN: {SlotState.REBUILDING, SlotState.STOPPING},
        SlotState.REJECTED: {SlotState.REBUILDING, SlotState.PROVISIONING, SlotState.STOPPING},
        SlotState.STOPPING: {SlotState.READY, SlotState.IPC_READY, SlotState.WARM_IDLE, SlotState.STOPPED, SlotState.BROKEN},
        SlotState.STOPPED: {SlotState.READY, SlotState.IPC_READY, SlotState.WARM_IDLE, SlotState.REBUILDING, SlotState.EMPTY, SlotState.PREPARING, SlotState.VERIFYING, SlotState.EXECUTOR_PREPARING},
        SlotState.REBUILDING: {SlotState.SEEDED, SlotState.READY, SlotState.IPC_READY, SlotState.PROVISIONING, SlotState.RESIDENT_STARTING, SlotState.BROKEN},
        SlotState.EXECUTOR_PREPARING: {SlotState.EXECUTOR_READY, SlotState.EXECUTOR_STOPPING, SlotState.EXECUTOR_BROKEN, SlotState.READY},
        SlotState.EXECUTOR_READY: {SlotState.LISTENING, SlotState.EXECUTOR_STOPPING, SlotState.EXECUTOR_BROKEN},
        SlotState.LISTENING: {SlotState.EXECUTOR_STOPPING, SlotState.EXECUTOR_BROKEN},
        SlotState.EXECUTOR_STOPPING: {SlotState.READY, SlotState.IPC_READY, SlotState.WARM_IDLE, SlotState.STOPPED, SlotState.EXECUTOR_BROKEN},
        SlotState.EXECUTOR_BROKEN: {SlotState.REBUILDING, SlotState.READY, SlotState.STOPPED},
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
