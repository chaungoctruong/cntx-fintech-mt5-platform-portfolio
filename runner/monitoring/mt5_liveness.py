"""MANDATORY: Read repository-root AGENTS.md before editing architecture, liveness policy, or recovery behavior."""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
try:
    from enum import StrEnum
except ImportError:  # Python 3.10 compatibility.
    from enum import Enum

    class StrEnum(str, Enum):
        def __str__(self) -> str:
            return str(self.value)
from pathlib import Path
from typing import Any, Callable, Protocol


_log = logging.getLogger("runner.monitoring.mt5_liveness")

try:
    import psutil
except ImportError:
    psutil = None

from runner.app.shared.config import RunnerEnv
from runner.app.shared.execution_bridge_files import read_json
from runner.models.slot_contract import slot_contract_id, slot_storage_id
from runner.models.slot_runtime import SlotRuntimeRecord

_JSON_READ_RETRY_SEC = 0.25
_JSON_READ_POLL_SEC = 0.025


class MT5LivenessState(StrEnum):
    HEALTHY = "healthy"
    DEGRADED = "degraded"
    BROKEN = "broken"


@dataclass(slots=True)
class MT5RecyclePlan:
    recycle_worker: bool = False
    recycle_adapter: bool = False
    recycle_terminal: bool = False
    reason: str = ""

    @property
    def required(self) -> bool:
        return self.recycle_worker or self.recycle_adapter or self.recycle_terminal

    @property
    def scope(self) -> str:
        if self.recycle_worker and self.recycle_adapter and self.recycle_terminal:
            return "deployment"
        if self.recycle_terminal and self.recycle_adapter:
            return "terminal_adapter"
        if self.recycle_terminal:
            return "terminal"
        if self.recycle_adapter:
            return "adapter"
        if self.recycle_worker:
            return "worker"
        return "none"

    def to_dict(self) -> dict[str, Any]:
        return {
            "recycle_worker": self.recycle_worker,
            "recycle_adapter": self.recycle_adapter,
            "recycle_terminal": self.recycle_terminal,
            "required": self.required,
            "scope": self.scope,
            "reason": self.reason,
        }


@dataclass(slots=True)
class MT5LivenessReport:
    state: MT5LivenessState
    reason: str
    reasons: tuple[str, ...]
    slot_id: str
    storage_slot_id: str
    account_id: str = ""
    deployment_id: str = ""
    observed_account_id: str = ""
    observed_deployment_id: str = ""
    runtime_state: str = ""
    worker_pid: int | None = None
    adapter_pid: int | None = None
    terminal_path: str = ""
    worker_alive: bool = False
    adapter_alive: bool = False
    terminal_running: bool = False
    active_job_present: bool = False
    snapshot_present: bool = False
    active_job_age_sec: float | None = None
    snapshot_age_sec: float | None = None
    snapshot_terminal_running: bool | None = None
    recycle: MT5RecyclePlan = field(default_factory=MT5RecyclePlan)
    details: dict[str, Any] = field(default_factory=dict)

    @property
    def should_recycle(self) -> bool:
        return self.recycle.required

    def to_debug_dict(self) -> dict[str, Any]:
        return {
            "state": self.state.value,
            "reason": self.reason,
            "reasons": list(self.reasons),
            "slot_id": self.slot_id,
            "storage_slot_id": self.storage_slot_id,
            "account_id": self.account_id,
            "deployment_id": self.deployment_id,
            "observed_account_id": self.observed_account_id,
            "observed_deployment_id": self.observed_deployment_id,
            "runtime_state": self.runtime_state,
            "worker_pid": self.worker_pid,
            "adapter_pid": self.adapter_pid,
            "terminal_path": self.terminal_path,
            "worker_alive": self.worker_alive,
            "adapter_alive": self.adapter_alive,
            "terminal_running": self.terminal_running,
            "active_job_present": self.active_job_present,
            "snapshot_present": self.snapshot_present,
            "active_job_age_sec": self.active_job_age_sec,
            "snapshot_age_sec": self.snapshot_age_sec,
            "snapshot_terminal_running": self.snapshot_terminal_running,
            "recycle": self.recycle.to_dict(),
            "details": dict(self.details),
        }


class ProcessLivenessProbe(Protocol):
    def pid_alive(self, pid: int | None) -> bool:
        ...

    def executable_running(self, executable_path: str) -> bool:
        ...


class PsutilProcessLivenessProbe:
    def pid_alive(self, pid: int | None) -> bool:
        if not pid or pid <= 0 or psutil is None:
            return False
        try:
            return psutil.pid_exists(int(pid))
        except Exception:
            return False

    def executable_running(self, executable_path: str) -> bool:
        if not executable_path or psutil is None:
            return False
        target = str(Path(executable_path).resolve()).lower()
        for proc in psutil.process_iter(attrs=["exe"]):
            try:
                exe = str(proc.info.get("exe") or "").lower()
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue
            if exe and exe == target:
                return True
        return False


class MT5TerminalLivenessWatchdog:
    _BOOTSTRAP_STATES = frozenset(
        {
            "queued_by_runner_manager",
            "spawn_pending",
            "bootstrapping",
            "preparing",
            "prepared_waiting",
            "starting_from_prepared",
            "starting",
            "recovery_pending",
            "interactive_mt5_pending",
            "interactive_handoff_pending",
        }
    )

    def __init__(
        self,
        env: RunnerEnv,
        *,
        process_probe: ProcessLivenessProbe | None = None,
        now_fn: Callable[[], float] | None = None,
        snapshot_stale_sec: float | None = None,
        snapshot_hard_timeout_sec: float | None = None,
        boot_grace_sec: float | None = None,
    ) -> None:
        self._env = env
        self._process_probe = process_probe or PsutilProcessLivenessProbe()
        self._now_fn = now_fn or time.time
        heartbeat_budget = max(10.0, float(getattr(env, "heartbeat_sec", 10.0) or 10.0) * 3.0)
        self._snapshot_stale_sec = max(heartbeat_budget, float(snapshot_stale_sec or heartbeat_budget))
        hard_budget = max(self._snapshot_stale_sec * 2.0, self._snapshot_stale_sec + 15.0)
        self._snapshot_hard_timeout_sec = max(hard_budget, float(snapshot_hard_timeout_sec or hard_budget))
        boot_budget = max(
            float(getattr(env, "mt5_boot_timeout_sec", 45.0) or 45.0) + 15.0,
            self._snapshot_stale_sec,
        )
        self._boot_grace_sec = max(boot_budget, float(boot_grace_sec or boot_budget))
        self._recovery_boot_grace_sec = max(
            self._boot_grace_sec,
            float(getattr(env, "mt5_recovery_boot_timeout_sec", self._boot_grace_sec) or self._boot_grace_sec),
        )
        self._recover_fatal_runtime_state = bool(getattr(env, "mt5_recover_fatal_runtime_state", False))
        # Per-slot last-logged signature so we only log on real transitions.
        # Watchdog inspects each slot every poll; without this dedupe a slot
        # stuck DEGRADED would write the same log every 5s.
        self._last_logged_signature: dict[str, tuple[str, str]] = {}

    def inspect_record(self, record: SlotRuntimeRecord) -> MT5LivenessReport:
        account_id = record.binding.account_id if record.binding else ""
        deployment_id = record.binding.deployment_id if record.binding else ""
        return self.inspect_slot(
            record.slot_id,
            account_id=account_id,
            deployment_id=deployment_id,
            worker_pid=record.worker_pid,
            terminal_path=record.terminal_path,
            record_state=str(record.state.value if hasattr(record.state, "value") else record.state),
            record_updated_at=float(record.updated_at or 0.0),
        )

    def inspect_slot(
        self,
        slot_id: str,
        *,
        account_id: str = "",
        deployment_id: str = "",
        worker_pid: int | None = None,
        terminal_path: str = "",
        record_state: str = "",
        record_updated_at: float = 0.0,
    ) -> MT5LivenessReport:
        storage_slot_id = slot_storage_id(slot_id)
        public_slot_id = slot_contract_id(slot_id)
        now = float(self._now_fn())

        active_job_path, active_job = self._find_active_job(storage_slot_id)
        snapshot_path, snapshot = self._load_snapshot(storage_slot_id)

        observed_account_id = str((active_job or {}).get("account_id") or account_id or "").strip()
        observed_deployment_id = str((active_job or {}).get("deployment_id") or deployment_id or "").strip()
        runtime_state = str((active_job or {}).get("runtime_state") or "").strip().lower()
        external_runtime_owns_mt5 = self._truthy((active_job or {}).get("external_runtime_owns_mt5"))
        resolved_worker_pid = self._resolve_worker_pid(
            active_job or {},
            worker_pid,
            external_runtime=external_runtime_owns_mt5,
        )
        resolved_adapter_pid = self._int_or_none((active_job or {}).get("adapter_pid"))
        resolved_terminal_path = str((active_job or {}).get("terminal_path") or terminal_path or "").strip()

        active_job_age_sec = self._payload_age_sec(active_job_path, active_job, now=now)
        snapshot_age_sec = self._payload_age_sec(snapshot_path, snapshot, now=now)
        worker_alive = self._process_probe.pid_alive(resolved_worker_pid)
        adapter_alive = self._process_probe.pid_alive(resolved_adapter_pid)
        terminal_running = self._process_probe.executable_running(resolved_terminal_path)
        snapshot_terminal_running = self._bool_or_none((snapshot or {}).get("terminal_running"))
        snapshot_bridge_available = self._bool_or_none((snapshot or {}).get("bridge_available"))
        snapshot_slot_adapter_ready = self._bool_or_none((snapshot or {}).get("slot_adapter_ready"))
        snapshot_bridge_reason = self._snapshot_bridge_reason(snapshot)

        details = {
            "active_job_path": str(active_job_path) if active_job_path else "",
            "snapshot_path": str(snapshot_path),
            "active_job_present": bool(active_job),
            "snapshot_present": bool(snapshot),
            "snapshot_stale_sec": self._snapshot_stale_sec,
            "snapshot_hard_timeout_sec": self._snapshot_hard_timeout_sec,
            "boot_grace_sec": self._boot_grace_sec,
            "record_state": str(record_state or "").strip(),
            "record_updated_at": float(record_updated_at or 0.0),
            "external_runtime_owns_mt5": external_runtime_owns_mt5,
            "launcher_pid": self._int_or_none((active_job or {}).get("launcher_pid")),
            "runtime_worker_pid": self._int_or_none((active_job or {}).get("runtime_worker_pid")),
            "external_bot_pid": self._int_or_none((active_job or {}).get("external_bot_pid")),
            "snapshot_bridge_available": snapshot_bridge_available,
            "snapshot_slot_adapter_ready": snapshot_slot_adapter_ready,
            "snapshot_bridge_reason": snapshot_bridge_reason,
        }

        reasons: list[str] = []
        recycle = MT5RecyclePlan()

        if account_id and observed_account_id and observed_account_id != account_id:
            reasons.append("account_identity_mismatch")
            recycle = self._full_recycle("account_identity_mismatch")

        if deployment_id and observed_deployment_id and observed_deployment_id != deployment_id:
            reasons.append("deployment_identity_mismatch")
            recycle = self._full_recycle("deployment_identity_mismatch")

        record_state_normalized = str(record_state or "").strip().lower()
        record_age_sec = max(0.0, now - float(record_updated_at or 0.0)) if record_updated_at else None
        record_boot_in_progress = record_state_normalized in {"preparing", "rebuilding"}
        recovery_boot_in_progress = self._is_recovery_boot_payload(active_job) and runtime_state in self._BOOTSTRAP_STATES
        effective_boot_grace_sec = (
            self._recovery_boot_grace_sec if recovery_boot_in_progress else self._boot_grace_sec
        )
        details["effective_boot_grace_sec"] = effective_boot_grace_sec
        details["recovery_boot_grace_sec"] = self._recovery_boot_grace_sec
        details["recovery_boot_in_progress"] = recovery_boot_in_progress
        record_within_boot_grace = record_age_sec is not None and record_age_sec <= effective_boot_grace_sec

        if not active_job and (account_id or deployment_id):
            if record_boot_in_progress and record_within_boot_grace:
                reasons.append("active_job_pending_for_target")
            else:
                reasons.append("active_job_missing_for_target")
                recycle = self._full_recycle("active_job_missing_for_target")

        if runtime_state.startswith("fatal_"):
            reasons.append("runtime_state_fatal")
            details["fatal_runtime_auto_recovery_enabled"] = self._recover_fatal_runtime_state
            if self._recover_fatal_runtime_state:
                recycle = self._full_recycle("runtime_state_fatal")

        boot_in_progress = runtime_state in self._BOOTSTRAP_STATES
        within_boot_grace = active_job_age_sec is not None and active_job_age_sec <= effective_boot_grace_sec

        if active_job and boot_in_progress and within_boot_grace and not reasons:
            reasons.append("runtime_bootstrap_in_progress")

        if active_job and boot_in_progress and not within_boot_grace and not recycle.required:
            reasons.append("runtime_bootstrap_timeout")
            recycle = self._full_recycle("runtime_bootstrap_timeout")

        if active_job and resolved_worker_pid and not worker_alive and not (boot_in_progress and within_boot_grace):
            reasons.append("worker_process_missing")
            recycle = self._full_recycle("worker_process_missing")

        if active_job and resolved_terminal_path and not terminal_running:
            if boot_in_progress and within_boot_grace and set(reasons).issubset({"runtime_bootstrap_in_progress"}):
                reasons.append("terminal_boot_not_ready")
            else:
                reasons.append("mt5_terminal_not_running")
                recycle = self._full_recycle("mt5_terminal_not_running")

        if resolved_adapter_pid and not adapter_alive and not recycle.required:
            reasons.append("adapter_process_missing")
            recycle = MT5RecyclePlan(recycle_adapter=True, reason="adapter_process_missing")

        if runtime_state == "running":
            requires_execution_snapshot = not external_runtime_owns_mt5
            if snapshot_age_sec is None:
                if (
                    requires_execution_snapshot
                    and active_job_age_sec is not None
                    and active_job_age_sec > self._snapshot_stale_sec
                    and not recycle.required
                ):
                    reasons.append("execution_snapshot_missing")
            elif requires_execution_snapshot and snapshot_age_sec > self._snapshot_hard_timeout_sec:
                reasons.append("execution_snapshot_hung")
                recycle = self._full_recycle("execution_snapshot_hung")
            elif requires_execution_snapshot and snapshot_age_sec > self._snapshot_stale_sec:
                reasons.append("execution_snapshot_stale")

            if requires_execution_snapshot and snapshot and not recycle.required:
                bridge_unavailable_reason = self._snapshot_bridge_unavailable_reason(
                    snapshot,
                    bridge_available=snapshot_bridge_available,
                    slot_adapter_ready=snapshot_slot_adapter_ready,
                    bridge_reason=snapshot_bridge_reason,
                )
                if bridge_unavailable_reason:
                    reasons.append(bridge_unavailable_reason)
                    recycle = self._full_recycle(bridge_unavailable_reason)

            if requires_execution_snapshot and snapshot_terminal_running is False and terminal_running and not recycle.required:
                reasons.append("snapshot_reports_terminal_down")

        state = self._resolve_state(reasons, recycle)
        reason = reasons[0] if reasons else "mt5_terminal_healthy"

        # Log transitions only — same (state, reason) pair repeating across ticks
        # would spam journals while the slot is stuck. Recovery into HEALTHY also
        # produces a single info line so the operator can see the heal moment.
        signature = (state.value, reason)
        previous = self._last_logged_signature.get(public_slot_id)
        if signature != previous:
            self._last_logged_signature[public_slot_id] = signature
            base_extra = {
                "phase": "mt5_liveness",
                "slot_id": public_slot_id,
                "storage_slot_id": storage_slot_id,
                "account_id": account_id or observed_account_id,
                "deployment_id": deployment_id or observed_deployment_id,
                "reason": reason,
                "reasons": list(reasons),
                "recycle_required": recycle.required,
                "recycle_scope": recycle.scope,
                "runtime_state": runtime_state,
                "worker_alive": worker_alive,
                "terminal_running": terminal_running,
                "snapshot_age_sec": snapshot_age_sec,
                "active_job_age_sec": active_job_age_sec,
                "previous_state": previous[0] if previous else None,
                "previous_reason": previous[1] if previous else None,
            }
            if state == MT5LivenessState.BROKEN:
                _log.warning(
                    "mt5 liveness transition: slot BROKEN; recycle plan ready",
                    extra={
                        **base_extra,
                        "hint": (
                            "watchdog will recycle scope=" + recycle.scope + "; if recurring, check recovery coordinator log"
                        ),
                    },
                )
            elif state == MT5LivenessState.DEGRADED:
                _log.info("mt5 liveness transition: slot DEGRADED", extra=base_extra)
            elif previous is not None and previous[0] != MT5LivenessState.HEALTHY.value:
                # Recovery into HEALTHY from a non-healthy state — worth one info.
                _log.info("mt5 liveness transition: slot HEALTHY (recovered)", extra=base_extra)

        return MT5LivenessReport(
            state=state,
            reason=reason,
            reasons=tuple(reasons),
            slot_id=public_slot_id,
            storage_slot_id=storage_slot_id,
            account_id=account_id or observed_account_id,
            deployment_id=deployment_id or observed_deployment_id,
            observed_account_id=observed_account_id,
            observed_deployment_id=observed_deployment_id,
            runtime_state=runtime_state,
            worker_pid=resolved_worker_pid,
            adapter_pid=resolved_adapter_pid,
            terminal_path=resolved_terminal_path,
            worker_alive=worker_alive,
            adapter_alive=adapter_alive,
            terminal_running=terminal_running,
            active_job_present=bool(active_job),
            snapshot_present=bool(snapshot),
            active_job_age_sec=active_job_age_sec,
            snapshot_age_sec=snapshot_age_sec,
            snapshot_terminal_running=snapshot_terminal_running,
            recycle=recycle,
            details=details,
        )

    def _resolve_state(self, reasons: list[str], recycle: MT5RecyclePlan) -> MT5LivenessState:
        if recycle.required and recycle.scope == "deployment":
            return MT5LivenessState.BROKEN
        if reasons:
            return MT5LivenessState.DEGRADED
        return MT5LivenessState.HEALTHY

    def _find_active_job(self, storage_slot_id: str) -> tuple[Path | None, dict[str, Any] | None]:
        candidates: list[tuple[float, Path, dict[str, Any]]] = []
        for path in self._env.active_jobs_dir().glob("*.json"):
            data = self._read_json(path)
            if not data:
                continue
            candidate_slot = slot_storage_id(data.get("slot_id"))
            if candidate_slot != storage_slot_id:
                continue
            candidates.append((self._sort_timestamp(path, data), path, data))
        if not candidates:
            return None, None
        candidates.sort(key=lambda item: item[0], reverse=True)
        _, path, data = candidates[0]
        return path, data

    def _load_snapshot(self, storage_slot_id: str) -> tuple[Path, dict[str, Any] | None]:
        path = self._env.execution_snapshots_dir() / f"{storage_slot_id}.json"
        return path, self._read_json(path)

    def _read_json(self, path: Path) -> dict[str, Any] | None:
        try:
            if not path.exists() or not path.is_file():
                return None
            return dict(
                read_json(
                    path,
                    deadline=time.time() + _JSON_READ_RETRY_SEC,
                    poll_sec=_JSON_READ_POLL_SEC,
                )
            )
        except Exception:
            return None

    def _payload_age_sec(self, path: Path | None, payload: dict[str, Any] | None, *, now: float) -> float | None:
        if path is None:
            return None
        source_ts = self._sort_timestamp(path, payload)
        if source_ts <= 0:
            return None
        return max(0.0, now - source_ts)

    def _sort_timestamp(self, path: Path, payload: dict[str, Any] | None) -> float:
        data = payload or {}
        if self._is_recovery_boot_payload(data):
            values: list[float] = []
            for key in (
                "updated_at",
                "heartbeat_at",
                "processed_at",
                "recovery_restarted_at",
                "recovery_started_at",
                "interactive_mt5_requested_at",
                "interactive_worker_started_at",
                "interactive_worker_requested_at",
                "created_at",
                "requested_at",
            ):
                raw = data.get(key)
                try:
                    if raw not in (None, ""):
                        value = float(raw)
                        if value > 0:
                            values.append(value)
                except Exception:
                    continue
            try:
                values.append(float(path.stat().st_mtime))
            except Exception:
                pass
            if values:
                return max(values)
        for key in ("updated_at", "heartbeat_at", "processed_at", "created_at", "requested_at"):
            raw = data.get(key)
            try:
                if raw not in (None, ""):
                    value = float(raw)
                    if value > 0:
                        return value
            except Exception:
                continue
        try:
            return float(path.stat().st_mtime)
        except Exception:
            return 0.0

    def _is_recovery_boot_payload(self, payload: dict[str, Any] | None) -> bool:
        data = payload or {}
        return bool(
            data.get("recovery_plan_id")
            or data.get("recovery_restarted_at")
            or data.get("recovery_started_at")
            or data.get("mt5_recovery_mode")
            or self._truthy(data.get("force_spawn_terminal"))
        )

    def _snapshot_bridge_reason(self, snapshot: dict[str, Any] | None) -> str:
        data = snapshot or {}
        for key in ("bridge_reason", "reason", "bridge_error", "error"):
            text = str(data.get(key) or "").strip().lower()
            if text:
                return text
        terminal_info = data.get("terminal_info")
        if isinstance(terminal_info, dict):
            for key in ("bridge_reason", "reason", "bridge_error", "error"):
                text = str(terminal_info.get(key) or "").strip().lower()
                if text:
                    return text
        return ""

    def _snapshot_bridge_unavailable_reason(
        self,
        snapshot: dict[str, Any],
        *,
        bridge_available: bool | None,
        slot_adapter_ready: bool | None,
        bridge_reason: str,
    ) -> str:
        mode = str(snapshot.get("mode") or "").strip().lower()
        unavailable = bridge_available is False or (mode == "ea_file_bridge" and slot_adapter_ready is False)
        if not unavailable:
            return ""

        reason = str(bridge_reason or "").strip().lower()
        if "heartbeat_stale" in reason:
            return "ea_bridge_heartbeat_stale"
        if "heartbeat_missing" in reason:
            return "ea_bridge_heartbeat_missing"
        if "heartbeat_read_failed" in reason:
            return "ea_bridge_heartbeat_read_failed"
        if "response_timeout" in reason:
            return "ea_bridge_response_timeout"
        if reason:
            safe_reason = "".join(ch if ch.isalnum() else "_" for ch in reason).strip("_")
            if safe_reason:
                return f"ea_bridge_unavailable_{safe_reason}"[:96]
        return "ea_bridge_unavailable"

    def _int_or_none(self, *values: Any) -> int | None:
        for value in values:
            if value in (None, ""):
                continue
            try:
                result = int(value)
            except Exception:
                continue
            if result > 0:
                return result
        return None

    def _resolve_worker_pid(
        self,
        active_job: dict[str, Any],
        fallback_pid: int | None,
        *,
        external_runtime: bool,
    ) -> int | None:
        primary_pid = self._int_or_none(active_job.get("pid"), fallback_pid)
        if not external_runtime:
            return primary_pid

        candidates = [
            self._int_or_none(active_job.get("runtime_worker_pid")),
            self._int_or_none(active_job.get("external_bot_pid")),
            primary_pid,
        ]
        seen: set[int] = set()
        first_pid: int | None = None
        for pid in candidates:
            if not pid or pid in seen:
                continue
            seen.add(pid)
            if first_pid is None:
                first_pid = pid
            if self._process_probe.pid_alive(pid):
                return pid
        return first_pid

    def _bool_or_none(self, value: Any) -> bool | None:
        if value is None:
            return None
        return bool(value)

    def _truthy(self, value: Any) -> bool:
        if isinstance(value, bool):
            return value
        return str(value or "").strip().lower() in {"1", "true", "yes", "on"}

    def _full_recycle(self, reason: str) -> MT5RecyclePlan:
        return MT5RecyclePlan(
            recycle_worker=True,
            recycle_adapter=True,
            recycle_terminal=True,
            reason=reason,
        )
