from __future__ import annotations

import threading
import time
import uuid
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

try:
    from zoneinfo import ZoneInfo
except Exception:  # pragma: no cover - Python/tzdata fallback.
    ZoneInfo = None

from runner.app.interactive_mt5_handoff import load_launch_response, write_launch_request
from runner.app.shared.runner_paths import canonical_broker_name
from runner.app.shared.terminal_process import terminal_pids_for_path
from runner.models.slot_runtime import (
    RunnerProfileClass,
    SlotBinding,
    SlotFailureCategory,
    SlotRuntimeRecord,
    SlotState,
    SlotStateMachine,
    runner_profile_supports,
)
from runner.models.slot_contract import slot_contract_id, slot_control_plane_state, slot_inventory_entry, slot_storage_id
from runner.models.slot_contract import summarize_mt5_recovery
from runner.models.resource_policy import resolve_runner_resource_policy
from runner.risk_guard.local_guard import LocalRiskGuard
from runner.mt5_adapter.base import MT5SlotSession
from runner.scale_vps_bridge import evaluate_scale_vps
from runner.schemas.commands import CommandType, RiskPolicy, RunnerCommand
from runner.schemas.events import EventType, RunnerEvent
from runner.state_sync.service import StateSyncService
from runner.monitoring.mt5_liveness import MT5LivenessReport, MT5LivenessState, MT5TerminalLivenessWatchdog
from runner.services.mt5_recovery_coordinator import MT5RecoveryCoordinator
from runner.services.slot_process_pair_guard import SlotProcessPairGuardian
from runner.control_plane.bot_catalog import bot_identifier_excluded
from runner.executor_lifecycle import ExecutorBindingStore


@dataclass(slots=True)
class SlotCommandResult:
    record: SlotRuntimeRecord
    message: str = ""


class _StartBotFastFailure(RuntimeError):
    pass


def _sticky_release_cutoff_ts(*, timezone_name: str, now_ts: float | None = None) -> float:
    observed_at = float(now_ts if now_ts is not None else time.time())
    if ZoneInfo is not None:
        try:
            tz = ZoneInfo(str(timezone_name or "Asia/Ho_Chi_Minh"))
            local_now = datetime.fromtimestamp(observed_at, tz)
            return local_now.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
        except Exception:
            pass
    local_now = datetime.fromtimestamp(observed_at)
    return local_now.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()


def _float_or_zero(value: Any) -> float:
    try:
        return float(value or 0.0)
    except Exception:
        return 0.0


class SlotManager:
    def __init__(
        self,
        *,
        env,
        runner_id: str,
        runner_profile: str,
        state_store,
        process_manager,
        runtime_launcher,
        execution_adapter,
        publisher,
        log,
        state_sync: StateSyncService | None = None,
        mt5_liveness: MT5TerminalLivenessWatchdog | None = None,
        mt5_recovery: MT5RecoveryCoordinator | None = None,
        slot_process_guard: SlotProcessPairGuardian | None = None,
        backend_client=None,
    ) -> None:
        self._env = env
        self._runner_id = runner_id
        self._runner_profile = runner_profile or RunnerProfileClass.NORMAL
        self._state_store = state_store
        self._process_manager = process_manager
        self._runtime_launcher = runtime_launcher
        self._execution_adapter = execution_adapter
        self._publisher = publisher
        self._log = log
        self._state_sync = state_sync
        self._records = self._state_store.load_all(self._env.max_slots)
        self._risk_guards: dict[str, LocalRiskGuard] = {}
        self._executor_bindings = ExecutorBindingStore(self._env)
        self._mt5_liveness = mt5_liveness or MT5TerminalLivenessWatchdog(self._env)
        self._mt5_recovery = mt5_recovery or MT5RecoveryCoordinator(
            self._env,
            process_manager=self._process_manager,
            runtime_launcher=self._runtime_launcher,
            execution_adapter=self._execution_adapter,
            publisher=self._publisher,
            state_sync=self._state_sync,
            backend_client=backend_client,
            log=self._log,
        )
        self._slot_process_guard = slot_process_guard or SlotProcessPairGuardian(
            self._process_manager,
            log=self._log,
        )
        self._backend_client = backend_client
        self._lock = threading.RLock()

    def _publish_event(self, event: RunnerEvent) -> None:
        publish_async = getattr(self._publisher, "publish_async", None)
        if callable(publish_async):
            publish_async(event)
            return
        self._publisher.publish(event)

    def _risk_guard_for_record(self, record: SlotRuntimeRecord, policy: RiskPolicy) -> LocalRiskGuard:
        guard = self._risk_guards.get(record.slot_id)
        if guard is not None:
            return guard
        path = self._env.execution_idempotency_dir() / f"{slot_storage_id(record.slot_id)}.json"
        guard = LocalRiskGuard(policy, idempotency_path=path)
        self._risk_guards[record.slot_id] = guard
        return guard

    @staticmethod
    def _first_string(*values: Any) -> str:
        for value in values:
            text = str(value or "").strip()
            if text:
                return text
        return ""

    def _signal_executor_bot_id(self, command: RunnerCommand) -> str:
        payload = dict(command.payload or {})
        bot = command.bot
        hints = dict(bot.resource_hints or {}) if bot is not None else {}
        return self._first_string(
            payload.get("bot_id"),
            payload.get("bot_code"),
            payload.get("selected_bot_code"),
            hints.get("bot_id"),
            hints.get("bot_code"),
            bot.bot_name if bot is not None else "",
        )

    def _signal_executor_metadata(self, command: RunnerCommand, bot_id: str) -> dict[str, Any]:
        payload = dict(command.payload or {})
        bot = command.bot
        hints = dict(bot.resource_hints or {}) if bot is not None else {}
        return {
            "bot_id": bot_id,
            "bot_type": self._first_string(getattr(bot, "bot_type", "") if bot is not None else "", hints.get("bot_type"), payload.get("bot_type"), "backend_webhook_signal"),
            "execution_owner": self._first_string(getattr(bot, "execution_owner", "") if bot is not None else "", hints.get("execution_owner"), payload.get("execution_owner"), "linux_backend"),
            "windows_role": self._first_string(getattr(bot, "windows_role", "") if bot is not None else "", hints.get("windows_role"), payload.get("windows_role"), "mt5_executor_only"),
            "tradingview_webhook_owner": self._first_string(getattr(bot, "tradingview_webhook_owner", "") if bot is not None else "", hints.get("tradingview_webhook_owner"), payload.get("tradingview_webhook_owner"), "linux"),
            "requires_executor_slot": bool(getattr(bot, "requires_executor_slot", False) if bot is not None else False)
            or str(hints.get("requires_executor_slot") or payload.get("requires_executor_slot") or "").strip().lower() in {"1", "true", "yes", "on"},
        }

    def _validate_signal_executor_command(self, command: RunnerCommand) -> str:
        if command.bot is None:
            raise RuntimeError("signal_executor_bot_metadata_missing")
        bot_id = self._signal_executor_bot_id(command)
        required = {
            "account_id": command.account_id,
            "deployment_id": command.deployment_id,
            "runner_id": command.runner_id,
            "slot_id": command.slot_id,
            "bot_id": bot_id,
        }
        missing = [key for key, value in required.items() if not str(value or "").strip()]
        if missing:
            raise RuntimeError("signal_executor_command_missing:" + ",".join(missing))
        if str(command.runner_id or "").strip() != str(self._runner_id or "").strip():
            raise RuntimeError("signal_executor_runner_mismatch")
        return bot_id

    def _signal_executor_binding_matches(self, binding: dict[str, Any], command: RunnerCommand, bot_id: str) -> bool:
        return (
            str(binding.get("account_id") or "").strip() == command.account_id
            and str(binding.get("deployment_id") or "").strip() == command.deployment_id
            and slot_storage_id(binding.get("slot_id")) == slot_storage_id(command.slot_id)
            and str(binding.get("bot_id") or "").strip() == bot_id
        )

    def has_signal_executor_binding(self, command: RunnerCommand) -> bool:
        if command.deployment_id:
            return bool(self._executor_bindings.load(command.deployment_id))
        if command.account_id and self._executor_bindings.find_by_account(command.account_id):
            return True
        return False

    def _signal_executor_event(
        self,
        event_type: EventType,
        command: RunnerCommand,
        record: SlotRuntimeRecord,
        *,
        payload: dict[str, Any] | None = None,
        status: str = "",
        reason: str = "",
        message: str = "",
    ) -> None:
        self._publish_event(
            RunnerEvent(
                event_type=event_type,
                trace_id=command.trace_id,
                command_id=command.command_id,
                account_id=command.account_id,
                deployment_id=command.deployment_id,
                runner_id=self._runner_id,
                slot_id=slot_contract_id(record.slot_id),
                command_type=command.command_type.value,
                state=slot_control_plane_state(record.state),
                status=status,
                reason=reason,
                message=message,
                payload=dict(payload or {}),
            )
        )

    @staticmethod
    def _executor_idle_state(record: SlotRuntimeRecord) -> SlotState:
        if bool(record.metadata.get("ipc_ready", False)) and bool(record.metadata.get("resident_worker_owner", False)):
            return SlotState.WARM_IDLE
        if bool(record.metadata.get("ipc_ready", False)):
            return SlotState.IPC_READY
        return SlotState.READY

    def _publish_state_change(self, record: SlotRuntimeRecord, previous: SlotState, reason: str) -> None:
        previous_control_plane = slot_control_plane_state(previous)
        current_control_plane = slot_control_plane_state(record.state)
        payload = {
            "previous_runner_state": previous.value,
            "current_runner_state": record.state.value,
            "previous_control_plane_state": previous_control_plane,
            "current_control_plane_state": current_control_plane,
            "previous_state": previous.value,
            "current_state": record.state.value,
            "reason": reason,
            "worker_pid": record.worker_pid,
            "terminal_path": record.terminal_path,
            "sticky_account_id": str(record.sticky_account_id or "").strip(),
        }
        self._publish_event(
            RunnerEvent(
                event_type=EventType.SLOT_STATE_CHANGED,
                runner_id=self._runner_id,
                slot_id=slot_contract_id(record.slot_id),
                account_id=record.account_id,
                deployment_id=record.deployment_id,
                state=current_control_plane,
                reason=reason,
                payload=payload,
            )
        )
        if record.state == SlotState.DEGRADED:
            self._publish_event(
                RunnerEvent(
                    event_type=EventType.SLOT_DEGRADED,
                    runner_id=self._runner_id,
                    slot_id=slot_contract_id(record.slot_id),
                    account_id=record.account_id,
                    deployment_id=record.deployment_id,
                    state=current_control_plane,
                    reason=reason,
                    payload=payload,
                )
            )
        elif record.state == SlotState.BROKEN:
            self._publish_event(
                RunnerEvent(
                    event_type=EventType.SLOT_BROKEN,
                    runner_id=self._runner_id,
                    slot_id=slot_contract_id(record.slot_id),
                    account_id=record.account_id,
                    deployment_id=record.deployment_id,
                    state=current_control_plane,
                    reason=reason,
                    error=record.last_error,
                    payload=payload,
                )
            )

    def _publish_state_change_async(self, record: SlotRuntimeRecord, previous: SlotState, reason: str) -> None:
        snapshot = record.clone()
        threading.Thread(
            target=self._publish_state_change,
            args=(snapshot, previous, reason),
            daemon=True,
            name=f"slot_state_change_publish_{record.slot_id}_{record.state.value}",
        ).start()

    def _machine(self, record: SlotRuntimeRecord) -> SlotStateMachine:
        return SlotStateMachine(record, persist=self._state_store.save, emit=self._publish_state_change_async)

    def metrics_snapshot(self) -> dict[str, Any]:
        from runner.monitoring.log_metrics import LogMetricsCollector

        self._refresh_records_from_store()
        self._refresh_login_slot_statuses_from_active_jobs()
        records = self.list_records()
        observed_at = time.time()
        recent_recovery_window_sec = max(60.0, float(getattr(self._env, "mt5_recovery_cooldown_sec", 15.0)) * 4.0)
        counts = LogMetricsCollector(self._env).collect(records)
        counts["slot_inventory"] = [
            slot_inventory_entry(
                record,
                now=observed_at,
                recent_recovery_window_sec=recent_recovery_window_sec,
                require_resident_worker_for_start=bool(getattr(self._env, "require_resident_worker_for_start", True)),
                resident_worker_freshness_sec=float(getattr(self._env, "resident_worker_freshness_sec", 120.0) or 0.0),
                clean_slot_start_allowed=bool(getattr(self._env, "clean_slot_runtime_enabled", False)),
            )
            for record in records
        ]
        counts["slots_registered"] = len(counts["slot_inventory"])
        counts["slots_start_eligible"] = sum(1 for item in counts["slot_inventory"] if bool(item.get("start_eligible")))
        counts["slots_ipc_ready"] = sum(1 for item in counts["slot_inventory"] if bool(item.get("ipc_ready")))
        counts["scale_vps"] = evaluate_scale_vps(
            records=records,
            runner_id=self._runner_id,
            max_slots=self._env.max_slots,
            soft_redirect_at=self._env.scale_vps_redirect_at,
            hard_limit=self._env.scale_vps_hard_limit,
        )
        if (
            bool(getattr(self._env, "require_ipc_ready_for_start", True))
            and not bool(getattr(self._env, "clean_slot_runtime_enabled", False))
            and int(counts["slots_start_eligible"]) <= 0
        ):
            counts["scale_vps"].update(
                {
                    "accepting_new_accounts": False,
                    "shift_to_other_vps": True,
                    "allow_start_on_this_runner": False,
                    "reason": "no_ipc_ready_start_slots",
                    "eligible_start_slots": 0,
                    "ipc_ready_slots": int(counts["slots_ipc_ready"]),
                }
            )
        else:
            counts["scale_vps"]["eligible_start_slots"] = int(counts["slots_start_eligible"])
            counts["scale_vps"]["ipc_ready_slots"] = int(counts["slots_ipc_ready"])
        counts["accepting_new_accounts"] = bool(counts["scale_vps"].get("accepting_new_accounts"))
        counts["shift_to_other_vps"] = bool(counts["scale_vps"].get("shift_to_other_vps"))
        counts["sticky_reuse_only"] = bool(counts["scale_vps"].get("sticky_reuse_only"))
        counts["mt5_recovery"] = {
            "enabled": bool(getattr(self._env, "mt5_auto_recovery_enabled", True)),
            "cooldown_sec": float(getattr(self._env, "mt5_recovery_cooldown_sec", 15.0)),
            **summarize_mt5_recovery(
                records,
                now=observed_at,
                recent_recovery_window_sec=recent_recovery_window_sec,
            ),
        }
        return counts

    def list_records(self) -> list[SlotRuntimeRecord]:
        with self._lock:
            return [record.clone() for record in self._records.values()]

    def release_expired_sticky_slots(
        self,
        *,
        now_ts: float | None = None,
        cutoff_ts: float | None = None,
        reason: str = "sticky_idle_midnight_release",
    ) -> list[SlotRuntimeRecord]:
        if not bool(getattr(self._env, "sticky_slot_midnight_release_enabled", True)):
            return []
        observed_at = float(now_ts if now_ts is not None else time.time())
        cutoff = float(
            cutoff_ts
            if cutoff_ts is not None
            else _sticky_release_cutoff_ts(
                timezone_name=str(
                    getattr(self._env, "sticky_slot_midnight_release_timezone", "Asia/Ho_Chi_Minh")
                    or "Asia/Ho_Chi_Minh"
                ),
                now_ts=observed_at,
            )
        )
        released: list[SlotRuntimeRecord] = []
        publish_events: list[tuple[SlotRuntimeRecord, SlotState]] = []
        with self._lock:
            for record in self._candidate_slots():
                if not str(record.sticky_account_id or "").strip():
                    continue
                if record.binding is not None:
                    continue
                if record.state not in {SlotState.EMPTY, SlotState.READY, SlotState.STOPPED}:
                    continue
                if float(record.updated_at or 0.0) >= cutoff:
                    continue
                previous = record.state
                released_account_id = record.release_sticky_reservation(reason=reason)
                if not released_account_id:
                    continue
                self._state_store.save(record)
                cloned = record.clone()
                released.append(cloned)
                publish_events.append((cloned, previous))
        for record, previous in publish_events:
            self._publish_state_change_async(record, previous, reason)
        return released

    def _runtime_log(self, record: SlotRuntimeRecord, *, status: str, reason: str = "", message: str = "", payload: dict[str, Any] | None = None) -> None:
        self._publish_event(
            RunnerEvent(
                event_type=EventType.RUNTIME_LOG,
                runner_id=self._runner_id,
                slot_id=slot_contract_id(record.slot_id),
                account_id=record.account_id,
                deployment_id=record.deployment_id,
                status=status,
                reason=reason,
                message=message,
                payload=dict(payload or {}),
            )
        )

    def _enforce_slot_process_pair_guard(
        self,
        record: SlotRuntimeRecord,
        report: MT5LivenessReport,
        *,
        now: float,
    ) -> list[dict[str, Any]]:
        if not bool(getattr(self._env, "slot_process_pair_guard_enabled", True)):
            return []
        actions = self._slot_process_guard.enforce(record, report)
        if not actions:
            return []
        action_payloads = [action.to_dict() for action in actions]
        record.metadata["slot_process_pair_guard_last_at"] = float(now)
        record.metadata["slot_process_pair_guard_last_reason"] = report.reason
        record.metadata["slot_process_pair_guard_last_actions"] = action_payloads
        record.metadata["mt5_recovery_status"] = "pair_guarded"
        record.metadata["last_mt5_recovery_reason"] = report.reason
        if record.state != SlotState.BROKEN:
            machine = self._machine(record)
            machine.transition(
                SlotState.BROKEN,
                reason=report.reason or "slot_process_pair_guard",
                failure_category=SlotFailureCategory.MT5,
                metadata={
                    "mt5_liveness": report.to_debug_dict(),
                    "slot_process_pair_guard": action_payloads,
                },
            )
        else:
            self._state_store.save(record)
        self._runtime_log(
            record,
            status="slot_process_pair_guarded",
            reason=report.reason,
            message="Slot process pair guard cleaned a worker/MT5 orphan condition",
            payload={
                "report": report.to_debug_dict(),
                "actions": action_payloads,
            },
        )
        return action_payloads

    def _publish_bot_start_failed(
        self,
        command: RunnerCommand,
        record: SlotRuntimeRecord,
        *,
        reason: str,
        message: str = "",
        payload: dict[str, Any] | None = None,
    ) -> None:
        self._publish_bot_start_failed_event(
            trace_id=command.trace_id,
            command_id=command.command_id,
            account_id=command.account_id,
            deployment_id=command.deployment_id,
            command_type=command.command_type.value,
            record=record,
            reason=reason,
            message=message,
            payload=payload,
        )

    def _publish_bot_start_failed_event(
        self,
        *,
        trace_id: str,
        command_id: str,
        account_id: str,
        deployment_id: str,
        command_type: str,
        record: SlotRuntimeRecord,
        reason: str,
        message: str = "",
        payload: dict[str, Any] | None = None,
    ) -> None:
        failure_reason = str(reason or "bot_start_failed").strip() or "bot_start_failed"
        failure_payload = {
            "error_event_type": "BOT_START_FAILED",
            "reason": failure_reason,
            "message": str(message or failure_reason).strip(),
            "runner_state": record.state.value,
            "storage_slot_id": record.slot_id,
            "worker_pid": record.worker_pid,
            "active_job_path": str(self._env.active_jobs_dir().resolve() / f"{account_id}.json"),
            "execution_snapshot_path": str(self._env.execution_snapshots_dir().resolve() / f"{record.slot_id}.json"),
        }
        failure_payload.update(dict(payload or {}))
        self._publish_event(
            RunnerEvent(
                event_type=EventType.COMMAND_REJECTED,
                trace_id=trace_id,
                command_id=command_id,
                account_id=account_id,
                deployment_id=deployment_id,
                runner_id=self._runner_id,
                slot_id=slot_contract_id(record.slot_id),
                command_type=command_type,
                state=slot_control_plane_state(record.state),
                status="BOT_START_FAILED",
                reason=failure_reason,
                error=failure_reason,
                message=failure_payload["message"],
                payload=failure_payload,
            )
        )

    def _cleanup_failed_start_runtime(self, record: SlotRuntimeRecord, *, reason: str) -> None:
        cleanup_failed_start = getattr(self._runtime_launcher, "cleanup_failed_start_slot", None)
        try:
            if callable(cleanup_failed_start) and bool(getattr(self._env, "clean_slot_runtime_enabled", False)):
                cleanup_failed_start(record, reason=reason)
            else:
                self._runtime_launcher.cleanup_slot(record, clear_runtime_snapshot=True)
        except Exception:
            self._log.warning(
                "failed START runtime cleanup raised slot_id=%s account_id=%s deployment_id=%s reason=%s",
                record.slot_id,
                record.account_id,
                record.deployment_id,
                reason,
                exc_info=True,
            )
            try:
                self._runtime_launcher.cleanup_slot(record, clear_runtime_snapshot=True)
            except Exception:
                self._log.warning(
                    "fallback failed START artifact cleanup raised slot_id=%s account_id=%s deployment_id=%s reason=%s",
                    record.slot_id,
                    record.account_id,
                    record.deployment_id,
                    reason,
                    exc_info=True,
                )

    def _candidate_slots(self) -> list[SlotRuntimeRecord]:
        self._refresh_records_from_store()
        return [self._records[f"slot_{idx:02d}"] for idx in range(1, self._env.max_slots + 1)]

    def _recover_stale_inactive_execution_record(
        self,
        record: SlotRuntimeRecord,
        report: MT5LivenessReport,
        *,
        now: float,
    ) -> SlotRuntimeRecord | None:
        if record.state != SlotState.BROKEN:
            return None
        if report.reason != "active_job_missing_for_target":
            return None
        if report.active_job_present or report.worker_alive or report.adapter_alive:
            return None
        if not record.binding:
            return None
        if self._stale_cleanup_blocked_by_recovery(record, now=now):
            return None

        previous = {
            "account_id": record.binding.account_id,
            "deployment_id": record.binding.deployment_id,
            "command_id": record.binding.command_id,
            "trace_id": record.binding.trace_id,
            "worker_pid": record.worker_pid,
            "terminal_path": record.terminal_path,
            "last_reason": record.last_reason,
            "last_error": record.last_error,
        }
        self._runtime_log(
            record,
            status="execution_snapshot_stale_recovered",
            reason=report.reason,
            message="Recovered stale inactive execution record; no active job or worker remained.",
            payload={"previous": previous, "report": report.to_debug_dict()},
        )
        if self._state_sync is not None:
            self._state_sync.unwatch_slot(record.slot_id)
        self._risk_guards.pop(record.slot_id, None)
        self._runtime_launcher.cleanup_slot(record, clear_runtime_snapshot=True)
        machine = self._machine(record)
        machine.transition(
            SlotState.REBUILDING,
            reason="execution_snapshot_stale_recovery",
            metadata={"mt5_liveness": report.to_debug_dict()},
        )
        record.clear_binding(keep_sticky=True)
        record.metadata["execution_snapshot_stale_recovered_at"] = now
        record.metadata["execution_snapshot_stale_recovered_reason"] = report.reason
        record.metadata["execution_snapshot_stale_recovered_account_id"] = previous["account_id"]
        record.metadata["execution_snapshot_stale_recovered_deployment_id"] = previous["deployment_id"]
        record.metadata["execution_snapshot_stale_recovered_worker_pid"] = previous["worker_pid"]
        machine = self._machine(record)
        machine.transition(SlotState.READY, reason="execution_snapshot_stale_recovered")
        return record.clone()

    @staticmethod
    def _stale_cleanup_blocked_by_recovery(record: SlotRuntimeRecord, *, now: float) -> bool:
        recovery_status = str(record.metadata.get("mt5_recovery_status") or "").strip().lower()
        if recovery_status in {"recovering", "handoff_pending"}:
            return True
        if not bool(record.metadata.get("interactive_handoff_pending")):
            return False
        try:
            deadline_at = float(record.metadata.get("interactive_handoff_deadline_at") or 0.0)
        except Exception:
            deadline_at = 0.0
        return deadline_at <= 0.0 or now < deadline_at

    def _overlay_stop_active_job(
        self,
        record: SlotRuntimeRecord,
        account_id: str,
        deployment_id: str,
    ) -> bool:
        log_extra = {
            "phase": "overlay_stop_active_job",
            "slot_id": record.slot_id,
            "account_id": account_id,
            "deployment_id": deployment_id,
        }
        try:
            payload = self._runtime_launcher.load_active_job(account_id)
        except Exception:
            self._log.warning(
                "load_active_job raised during stop overlay",
                exc_info=True,
                extra={
                    **log_extra,
                    "reason": "active_job_load_error",
                    "hint": "active_jobs/<account>.json read failed; slot stop will use record-only metadata",
                },
            )
            return False
        if not payload:
            self._log.debug("active_job missing for stop overlay", extra={**log_extra, "reason": "active_job_absent"})
            return False
        job_account_id = str(payload.get("account_id") or payload.get("profile_id") or "").strip()
        job_deployment_id = str(payload.get("deployment_id") or "").strip()
        job_slot_id = slot_storage_id(str(payload.get("slot_id") or ""))
        if job_account_id and job_account_id != account_id:
            self._log.info(
                "stop overlay rejected: active_job account mismatch",
                extra={**log_extra, "reason": "account_mismatch", "active_job_account_id": job_account_id},
            )
            return False
        if deployment_id and job_deployment_id and job_deployment_id != deployment_id:
            self._log.info(
                "stop overlay rejected: active_job deployment mismatch",
                extra={**log_extra, "reason": "deployment_mismatch", "active_job_deployment_id": job_deployment_id},
            )
            return False
        if job_slot_id and job_slot_id != record.slot_id:
            self._log.info(
                "stop overlay rejected: active_job slot mismatch",
                extra={**log_extra, "reason": "slot_mismatch", "active_job_slot_id": job_slot_id},
            )
            return False
        try:
            worker_pid = int(payload.get("worker_pid") or payload.get("pid") or payload.get("launcher_pid") or 0)
        except Exception:
            worker_pid = 0
        if worker_pid > 0:
            record.worker_pid = worker_pid
        terminal_path = str(payload.get("terminal_path") or "").strip()
        if terminal_path:
            record.terminal_path = terminal_path
        if job_deployment_id and record.binding and not record.binding.deployment_id:
            record.binding.deployment_id = job_deployment_id
        record.metadata["stop_lookup_active_job_fallback"] = True
        record.metadata["stop_lookup_active_job_pid"] = worker_pid
        record.metadata["stop_lookup_active_job_at"] = time.time()
        return True

    def _find_active_for_account(
        self,
        account_id: str,
        *,
        include_warm_bound: bool = False,
        hydrate_from_active_job: bool = False,
        deployment_id: str = "",
    ) -> SlotRuntimeRecord | None:
        account_id = str(account_id or "").strip()
        deployment_id = str(deployment_id or "").strip()
        lookup_states = {
            SlotState.PREPARING,
            SlotState.VERIFYING,
            SlotState.READY,
            SlotState.ACTIVE,
            SlotState.RUNNING,
            SlotState.DEGRADED,
            SlotState.STOPPING,
        }
        if include_warm_bound:
            lookup_states.update({SlotState.IPC_READY, SlotState.WARM_IDLE})
        for record in self._candidate_slots():
            if not record.binding:
                continue
            if record.binding.account_id != account_id:
                continue
            if deployment_id and record.binding.deployment_id and record.binding.deployment_id != deployment_id:
                continue
            if record.state in lookup_states:
                if hydrate_from_active_job:
                    hydrated = self._overlay_stop_active_job(record, account_id, deployment_id)
                    if hydrated and record.state in {SlotState.IPC_READY, SlotState.WARM_IDLE}:
                        self._log.info(
                            "[SLOT_MANAGER] stop_lookup_active_job_fallback account_id=%s deployment_id=%s slot_id=%s state=%s pid=%s",
                            account_id,
                            deployment_id,
                            record.slot_id,
                            record.state.value,
                            record.worker_pid,
                        )
                return record
        return None

    def _find_stop_cleanup_slot(self, command: RunnerCommand) -> SlotRuntimeRecord | None:
        requested_slot_id = slot_storage_id(command.slot_id) if command.slot_id else ""
        account_id = str(command.account_id or "").strip()
        if requested_slot_id:
            record = self._record_for_slot(requested_slot_id)
            if record.binding and str(record.binding.account_id or "").strip() != account_id:
                raise RuntimeError("active_finder_slot_mismatch")
            return record
        for record in self._candidate_slots():
            if record.binding and str(record.binding.account_id or "").strip() == account_id:
                return record
            if str(record.sticky_account_id or "").strip() == account_id:
                return record
        return None

    def _stop_bot_idempotent_cleanup(self, command: RunnerCommand, *, keep_sticky: bool = False) -> SlotCommandResult:
        with self._lock:
            record = self._find_stop_cleanup_slot(command)
            if record is None:
                raise RuntimeError("account_not_active")
            if record.binding and str(record.binding.account_id or "").strip() == str(command.account_id or "").strip():
                if record.state in {SlotState.PREPARING, SlotState.ACTIVE, SlotState.DEGRADED, SlotState.STOPPING}:
                    raise RuntimeError("account_not_active")
            cleanup_record = record.clone()

        cleanup_account_slot = getattr(self._runtime_launcher, "cleanup_account_slot", None)
        if callable(cleanup_account_slot):
            cleanup_account_slot(
                account_id=command.account_id,
                slot_id=cleanup_record.slot_id,
                deployment_id=command.deployment_id,
                clear_runtime_snapshot=True,
            )
        else:
            self._runtime_launcher.cleanup_slot(cleanup_record, clear_runtime_snapshot=True)

        if self._state_sync is not None:
            self._state_sync.unwatch_slot(cleanup_record.slot_id)

        with self._lock:
            record = self._record_for_slot(cleanup_record.slot_id)
            if not record.binding:
                self._risk_guards.pop(record.slot_id, None)
                if not keep_sticky:
                    record.clear_binding(keep_sticky=False)
                    self._clear_login_slot_metadata(record)
                record.metadata["stop_bot_idempotent_cleanup_at"] = time.time()
                record.metadata["stop_bot_idempotent_cleanup_deployment_id"] = command.deployment_id
                record.metadata["stop_bot_idempotent_cleanup_reason"] = "account_not_active"
                self._state_store.save(record)
            result_record = record.clone()

        self._publish_event(
            RunnerEvent(
                event_type=EventType.BOT_STOPPED,
                trace_id=command.trace_id,
                command_id=command.command_id,
                account_id=command.account_id,
                deployment_id=command.deployment_id,
                runner_id=self._runner_id,
                slot_id=slot_contract_id(result_record.slot_id),
                command_type=command.command_type.value,
                state=slot_control_plane_state(result_record.state),
                payload={
                    "stopped": False,
                    "idempotent": True,
                    "cleanup": True,
                    "reason": "account_not_active",
                    "keep_sticky": keep_sticky,
                    "storage_slot_id": result_record.slot_id,
                },
            )
        )
        return SlotCommandResult(record=result_record, message="bot_stop_idempotent_cleanup")

    def _ipc_ready_status(self, record: SlotRuntimeRecord, command: RunnerCommand | None = None) -> tuple[bool, str]:
        if not bool(getattr(self._env, "require_ipc_ready_for_start", True)):
            return True, ""
        if bool(record.metadata.get("ipc_ready", False)):
            if bool(getattr(self._env, "require_resident_worker_for_start", True)):
                if not bool(record.metadata.get("resident_worker_owner", False)):
                    return False, "slot_resident_worker_missing"
                if int(record.metadata.get("resident_worker_pid") or 0) <= 0:
                    return False, "slot_resident_worker_missing"
                freshness_sec = float(getattr(self._env, "resident_worker_freshness_sec", 0.0) or 0.0)
                if freshness_sec > 0.0:
                    try:
                        heartbeat_at = float(record.metadata.get("resident_worker_heartbeat_at") or 0.0)
                    except Exception:
                        heartbeat_at = 0.0
                    if heartbeat_at <= 0.0 or (time.time() - heartbeat_at) > freshness_sec:
                        return False, "slot_resident_worker_stale"
            return True, ""
        if record.state in {SlotState.IPC_READY, SlotState.WARM_IDLE}:
            return True, ""
        if bool(getattr(self._env, "clean_slot_runtime_enabled", False)):
            return True, ""
        return False, "slot_not_ipc_ready"

    def _start_availability_reason(
        self,
        record: SlotRuntimeRecord,
        account_id: str,
        command: RunnerCommand | None = None,
    ) -> str:
        if record.state in {
            SlotState.BROKEN,
            SlotState.REBUILDING,
            SlotState.PREPARING,
            SlotState.VERIFYING,
            SlotState.ACTIVE,
            SlotState.RUNNING,
            SlotState.STOPPING,
            SlotState.DEGRADED,
            SlotState.EXECUTOR_PREPARING,
            SlotState.EXECUTOR_READY,
            SlotState.LISTENING,
            SlotState.EXECUTOR_STOPPING,
            SlotState.EXECUTOR_BROKEN,
        }:
            if self._backend_controlled_restart_allowed(record, account_id, command):
                return ""
            return f"slot_not_available:{record.state.value}"
        if record.binding and record.account_id and record.account_id != account_id:
            return "slot_bound_to_other_account"
        # sticky_account_id is historical affinity only. It must not reserve an
        # idle/warm slot against a new customer.
        ok, reason = self._ipc_ready_status(record, command)
        if not ok:
            return reason
        return ""

    def _available_for_start(
        self,
        record: SlotRuntimeRecord,
        account_id: str,
        command: RunnerCommand | None = None,
    ) -> bool:
        return not self._start_availability_reason(record, account_id, command)

    @staticmethod
    def _sticky_credential_matches(record: SlotRuntimeRecord, command: RunnerCommand) -> bool:
        sticky_login = str(record.metadata.get("sticky_account_login") or "").strip()
        sticky_server = str(record.metadata.get("sticky_account_server") or "").strip().lower()
        if not sticky_login and not sticky_server:
            return True
        requested_login = str(command.login or "").strip()
        requested_server = str(command.server or "").strip().lower()
        return sticky_login == requested_login and sticky_server == requested_server

    @staticmethod
    def _is_login_slot_record(record: SlotRuntimeRecord) -> bool:
        return bool(record.metadata.get("prepare_account_pending")) or (
            record.binding is not None and record.binding.bot_name == "prepare_account"
        )

    @staticmethod
    def _clear_login_slot_metadata(record: SlotRuntimeRecord) -> None:
        for key in (
            "prepare_account_pending", "prepare_account_requested_at", "prepare_account_command_type",
            "prepare_account_worker_started_at", "login_reservation_id", "reservation_id",
            "binding_id", "login_slot_ttl_sec", "degraded_at", "login_slot_status",
            "login_slot_claimable", "login_slot_ready_for_start", "login_slot_prepared_at",
            "login_slot_verified_at", "login_slot_expires_at", "login_slot_active_job_state",
            "prepared_at", "prepared_expires_at",
        ):
            record.metadata.pop(key, None)

    def _refresh_login_slot_status_from_active_job(self, record: SlotRuntimeRecord, *, now: float | None = None) -> bool:
        if not self._is_login_slot_record(record) or not record.binding:
            return False
        load_active_job = getattr(self._runtime_launcher, "load_active_job", None)
        if not callable(load_active_job):
            return False
        try:
            active_job = dict(load_active_job(record.account_id) or {})
        except Exception:
            return False
        if not active_job:
            return False
        active_slot_id = slot_storage_id(active_job.get("slot_id"))
        if active_slot_id and active_slot_id != record.slot_id:
            return False
        cmd_type = str(
            active_job.get("cmd_type")
            or active_job.get("requested_cmd_type")
            or active_job.get("_incoming_cmd_type")
            or ""
        ).strip().lower()
        if cmd_type not in {"prepare_account", "reserve_or_login_slot"}:
            return False
        runtime_state = str(active_job.get("runtime_state") or "").strip().lower()
        prepared_at = _float_or_zero(active_job.get("prepared_at"))
        prepared_expires_at = _float_or_zero(active_job.get("prepared_expires_at"))
        is_prepared = runtime_state in {"prepared_waiting", "starting_from_prepared"} or prepared_at > 0.0 or prepared_expires_at > 0.0
        changed = False

        def set_if_changed(key: str, value: Any) -> None:
            nonlocal changed
            if record.metadata.get(key) != value:
                record.metadata[key] = value
                changed = True

        if runtime_state:
            set_if_changed("login_slot_active_job_state", runtime_state)
        if is_prepared:
            observed_at = float(now if now is not None else time.time())
            set_if_changed("login_slot_status", "prepared")
            set_if_changed("login_slot_claimable", True)
            set_if_changed("login_slot_ready_for_start", True)
            if _float_or_zero(record.metadata.get("login_slot_verified_at")) <= 0.0:
                set_if_changed("login_slot_verified_at", observed_at)
            if prepared_at > 0.0:
                set_if_changed("login_slot_prepared_at", prepared_at)
                set_if_changed("prepared_at", prepared_at)
            if prepared_expires_at > 0.0:
                set_if_changed("login_slot_expires_at", prepared_expires_at)
                set_if_changed("prepared_expires_at", prepared_expires_at)
        elif not record.metadata.get("login_slot_claimable"):
            set_if_changed("login_slot_status", "preparing" if record.worker_pid else "reserved")
        if changed:
            record.updated_at = float(now if now is not None else time.time())
        return changed

    def _refresh_login_slot_statuses_from_active_jobs(self) -> None:
        observed_at = time.time()
        with self._lock:
            for record in self._candidate_slots():
                if self._refresh_login_slot_status_from_active_job(record, now=observed_at):
                    self._state_store.save(record)

    def _release_login_slot_record(self, record: SlotRuntimeRecord, *, reason: str, cleanup_runtime: bool = False) -> None:
        if cleanup_runtime:
            try:
                self._runtime_launcher.stop(record.clone(), keep_sticky=False)
            except Exception:
                self._log.warning("[SLOT_MANAGER] login_slot_runtime_cleanup_failed slot_id=%s account_id=%s reason=%s", record.slot_id, record.account_id, reason, exc_info=True)
                self._runtime_launcher.cleanup_slot(record, clear_runtime_snapshot=True)
        if self._state_sync is not None:
            self._state_sync.unwatch_slot(record.slot_id)
        self._risk_guards.pop(record.slot_id, None)
        record.clear_binding(keep_sticky=False)
        self._clear_interactive_handoff_metadata(record)
        self._clear_login_slot_metadata(record)
        machine = self._machine(record)
        if record.state == SlotState.BROKEN:
            machine.transition(SlotState.REBUILDING, reason=reason)
            machine = self._machine(record)
        if record.state != SlotState.READY:
            machine.transition(SlotState.READY, reason=reason)
        else:
            record.last_reason = reason
            self._state_store.save(record)

    @staticmethod
    def _backend_controlled_restart_allowed(
        record: SlotRuntimeRecord,
        account_id: str,
        command: RunnerCommand | None,
    ) -> bool:
        if command is None or command.command_type != CommandType.START_BOT:
            return False
        if record.state != SlotState.BROKEN:
            return False
        if str(record.metadata.get("mt5_recovery_status") or "").strip().lower() != "backend_controlled":
            return False
        requested_slot_id = slot_storage_id(command.slot_id) if command.slot_id else ""
        if not requested_slot_id or requested_slot_id != record.slot_id:
            return False
        requested_account_id = str(account_id or command.account_id or "").strip()
        known_account_ids = {
            str(record.account_id or "").strip(),
            str(record.sticky_account_id or "").strip(),
            str(record.metadata.get("execution_snapshot_stale_recovered_account_id") or "").strip(),
        }
        known_account_ids.discard("")
        if known_account_ids and requested_account_id not in known_account_ids:
            return False
        return bool(requested_account_id)

    def _prepare_backend_controlled_broken_slot_for_start(
        self,
        record: SlotRuntimeRecord,
        command: RunnerCommand,
    ) -> None:
        if not self._backend_controlled_restart_allowed(record, command.account_id, command):
            return
        previous = {
            "state": record.state.value,
            "account_id": record.account_id,
            "deployment_id": record.deployment_id,
            "worker_pid": record.worker_pid,
            "terminal_path": record.terminal_path,
            "mt5_recovery_status": record.metadata.get("mt5_recovery_status"),
            "mt5_recovery_backend_required_at": record.metadata.get("mt5_recovery_backend_required_at"),
        }
        self._runtime_log(
            record,
            status="mt5_recovery_backend_start_claimed",
            reason="backend_start_bot_for_backend_controlled_slot",
            message="Backend START_BOT claimed a backend-controlled broken MT5 slot.",
            payload={"previous": previous, "command_deployment_id": command.deployment_id},
        )
        if self._state_sync is not None:
            self._state_sync.unwatch_slot(record.slot_id)
        self._risk_guards.pop(record.slot_id, None)
        self._runtime_launcher.cleanup_slot(record, clear_runtime_snapshot=True)
        record.clear_binding(keep_sticky=True)
        record.worker_pid = None
        record.terminal_path = ""
        record.metadata["mt5_recovery_status"] = "backend_start_claimed"
        record.metadata["mt5_recovery_backend_start_claimed_at"] = time.time()
        record.metadata["mt5_recovery_backend_start_claimed_deployment_id"] = command.deployment_id
        record.metadata["last_mt5_recovery_error"] = ""
        machine = self._machine(record)
        machine.transition(
            SlotState.REBUILDING,
            reason="backend_controlled_start_requested",
            error="",
            failure_category="",
        )
        machine = self._machine(record)
        machine.transition(
            SlotState.READY,
            reason="backend_controlled_start_ready",
            error="",
            failure_category="",
        )

    def _release_backend_controlled_broken_bindings_for_start(
        self,
        command: RunnerCommand,
        *,
        keep_slot_id: str = "",
    ) -> None:
        keep_slot_id = slot_storage_id(keep_slot_id) if keep_slot_id else ""
        account_id = str(command.account_id or "").strip()
        deployment_id = str(command.deployment_id or "").strip()
        if not account_id or not deployment_id:
            return
        for candidate in self._candidate_slots():
            if keep_slot_id and candidate.slot_id == keep_slot_id:
                continue
            if candidate.state != SlotState.BROKEN:
                continue
            if str(candidate.metadata.get("mt5_recovery_status") or "").strip().lower() != "backend_controlled":
                continue
            if str(candidate.account_id or "").strip() != account_id:
                continue
            if str(candidate.deployment_id or "").strip() != deployment_id:
                continue
            previous = {
                "slot_id": candidate.slot_id,
                "state": candidate.state.value,
                "account_id": candidate.account_id,
                "deployment_id": candidate.deployment_id,
                "worker_pid": candidate.worker_pid,
                "terminal_path": candidate.terminal_path,
                "mt5_recovery_status": candidate.metadata.get("mt5_recovery_status"),
            }
            self._runtime_log(
                candidate,
                status="mt5_recovery_backend_old_slot_released",
                reason="backend_start_bot_for_new_slot",
                message="Backend START_BOT selected another slot; releasing old backend-controlled broken slot.",
                payload={"previous": previous, "command_slot_id": command.slot_id},
            )
            if self._state_sync is not None:
                self._state_sync.unwatch_slot(candidate.slot_id)
            self._risk_guards.pop(candidate.slot_id, None)
            self._runtime_launcher.cleanup_slot(candidate, clear_runtime_snapshot=True)
            candidate.clear_binding(keep_sticky=True)
            candidate.worker_pid = None
            candidate.terminal_path = ""
            candidate.metadata["mt5_recovery_status"] = "backend_old_slot_released"
            candidate.metadata["mt5_recovery_backend_old_slot_released_at"] = time.time()
            candidate.metadata["mt5_recovery_backend_old_slot_released_for_slot"] = slot_contract_id(command.slot_id)
            candidate.metadata["last_mt5_recovery_error"] = ""
            machine = self._machine(candidate)
            machine.transition(
                SlotState.REBUILDING,
                reason="backend_controlled_old_slot_release",
                error="",
                failure_category="",
            )
            machine = self._machine(candidate)
            machine.transition(
                SlotState.READY,
                reason="backend_controlled_old_slot_released",
                error="",
                failure_category="",
            )

    def _start_unavailable_reason(self, record: SlotRuntimeRecord, account_id: str) -> str:
        if record.state in {SlotState.BROKEN, SlotState.REBUILDING, SlotState.PREPARING, SlotState.VERIFYING, SlotState.ACTIVE, SlotState.STOPPING, SlotState.DEGRADED, SlotState.EXECUTOR_PREPARING, SlotState.EXECUTOR_READY, SlotState.LISTENING, SlotState.EXECUTOR_STOPPING, SlotState.EXECUTOR_BROKEN}:
            return f"slot_not_available:{record.state.value}"
        if record.binding and record.account_id and record.account_id != account_id:
            return "slot_bound_to_other_account"
        # sticky_account_id is historical affinity only. It must not reserve an
        # idle/warm slot against a new customer.
        return "ok"

    def _record_for_slot(self, slot_id: str) -> SlotRuntimeRecord:
        storage_slot_id = slot_storage_id(slot_id)
        record = self._records.get(storage_slot_id)
        if record is None:
            raise RuntimeError("slot_not_found")
        return record

    def _slot_state_source_path(self, slot_id: str) -> str:
        storage_slot_id = slot_storage_id(slot_id)
        base_dir = getattr(self._state_store, "_base_dir", None)
        if isinstance(base_dir, Path):
            return str((base_dir / f"{storage_slot_id}.json").resolve())
        return ""

    def _refresh_record_from_store(self, slot_id: str) -> tuple[SlotRuntimeRecord, str]:
        storage_slot_id = slot_storage_id(slot_id)
        record = self._record_for_slot(storage_slot_id)
        source = "slot_manager._records"
        try:
            persisted = self._state_store.load(storage_slot_id)
        except Exception as exc:
            self._log.warning(
                "slot_gate_store_refresh_failed slot=%s source_path=%s err=%s",
                slot_contract_id(storage_slot_id),
                self._slot_state_source_path(storage_slot_id),
                exc,
            )
            return record, source
        if persisted is None:
            return record, source
        persisted_updated_at = float(persisted.updated_at or 0.0)
        record_updated_at = float(record.updated_at or 0.0)
        persisted_state_version = int(persisted.state_version or 0)
        record_state_version = int(record.state_version or 0)
        should_refresh = (
            persisted_updated_at > record_updated_at
            or persisted_state_version > record_state_version
        )
        if not should_refresh:
            return record, source
        self._records[storage_slot_id] = persisted
        self._log.info(
            "slot_gate_store_refreshed slot=%s from_state=%s to_state=%s "
            "from_reason=%s to_reason=%s from_error=%s to_error=%s "
            "from_updated_at=%s to_updated_at=%s from_state_version=%s to_state_version=%s source_path=%s",
            slot_contract_id(storage_slot_id),
            record.state.value,
            persisted.state.value,
            record.last_reason,
            persisted.last_reason,
            record.last_error,
            persisted.last_error,
            record_updated_at,
            persisted_updated_at,
            record_state_version,
            persisted_state_version,
            self._slot_state_source_path(storage_slot_id),
        )
        return persisted, "slot_registry_file_refresh"

    def _refresh_records_from_store(self) -> None:
        with self._lock:
            for idx in range(1, self._env.max_slots + 1):
                storage_slot_id = f"slot_{idx:02d}"
                record = self._records.get(storage_slot_id)
                try:
                    persisted = self._state_store.load(storage_slot_id)
                except Exception as exc:
                    self._log.warning(
                        "slot_registry_refresh_failed slot=%s source_path=%s err=%s",
                        slot_contract_id(storage_slot_id),
                        self._slot_state_source_path(storage_slot_id),
                        exc,
                    )
                    continue
                if persisted is None:
                    continue
                if record is None:
                    self._records[storage_slot_id] = persisted
                    continue
                persisted_updated_at = float(persisted.updated_at or 0.0)
                record_updated_at = float(record.updated_at or 0.0)
                persisted_state_version = int(persisted.state_version or 0)
                record_state_version = int(record.state_version or 0)
                if persisted_updated_at <= record_updated_at and persisted_state_version <= record_state_version:
                    continue
                self._records[storage_slot_id] = persisted
                self._log.info(
                    "slot_registry_refreshed slot=%s from_state=%s to_state=%s "
                    "from_reason=%s to_reason=%s from_updated_at=%s to_updated_at=%s "
                    "from_state_version=%s to_state_version=%s source_path=%s",
                    slot_contract_id(storage_slot_id),
                    record.state.value,
                    persisted.state.value,
                    record.last_reason,
                    persisted.last_reason,
                    record_updated_at,
                    persisted_updated_at,
                    record_state_version,
                    persisted_state_version,
                    self._slot_state_source_path(storage_slot_id),
                )

    def _select_slot(self, command: RunnerCommand) -> SlotRuntimeRecord:
        account_id = command.account_id
        if command.slot_id:
            requested_slot_id = slot_storage_id(command.slot_id)
            record = self._record_for_slot(requested_slot_id)
            reason = self._start_availability_reason(record, account_id, command)
            if reason:
                self._log.warning(
                    "[SLOT_MANAGER] selected slot rejected account_id=%s deployment_id=%s requested_slot_id=%s reason=%s",
                    command.account_id,
                    command.deployment_id,
                    slot_contract_id(requested_slot_id),
                    reason,
                )
                raise RuntimeError(reason)
            return record

        sticky: SlotRuntimeRecord | None = None
        neutral: SlotRuntimeRecord | None = None
        reusable: SlotRuntimeRecord | None = None
        reject_reasons: list[str] = []
        for record in self._candidate_slots():
            reject_reason = self._start_availability_reason(record, account_id, command)
            if reject_reason:
                reject_reasons.append(reject_reason)
                continue
            if record.sticky_account_id == account_id:
                if self._sticky_credential_matches(record, command):
                    sticky = record
                    break
                if reusable is None:
                    reusable = record
                continue
            if not record.sticky_account_id and neutral is None:
                neutral = record
                continue
        if sticky is not None:
            return sticky
        if neutral is not None:
            return neutral
        if reusable is not None:
            return reusable
        if reject_reasons:
            self._log.warning(
                "[SLOT_MANAGER] no eligible slot account_id=%s deployment_id=%s reasons=%s",
                command.account_id,
                command.deployment_id,
                sorted(set(reject_reasons)),
            )
        raise RuntimeError("no_free_slot")

    def _build_binding(self, command: RunnerCommand) -> SlotBinding:
        bot = command.bot
        assert bot is not None
        return SlotBinding(
            account_id=command.account_id,
            deployment_id=command.deployment_id,
            login=command.login,
            server=command.server,
            bot_name=bot.bot_name,
            bot_version=bot.bot_version,
            runtime_language=bot.runtime_language.value,
            entrypoint=bot.entrypoint,
            config_path=bot.config_path,
            trace_id=command.trace_id,
            command_id=command.command_id,
            profile_class=bot.profile_class.value,
            strategy_tags=list(bot.strategy_tags),
            resource_hints=dict(bot.resource_hints),
            risk_policy=command.risk_policy.model_dump(mode="json"),
            strategy_params=dict(command.strategy_params),
            broker_metadata=dict(command.broker_metadata),
            requested_at=command.requested_at,
        )

    def start_signal_executor(self, command: RunnerCommand) -> SlotCommandResult:
        if command.command_type != CommandType.START_BOT:
            raise ValueError("start_signal_executor only accepts START_BOT")
        bot_id = self._validate_signal_executor_command(command)
        metadata = self._signal_executor_metadata(command, bot_id)
        existing = self._executor_bindings.load(command.deployment_id)
        if existing:
            if not self._signal_executor_binding_matches(existing, command, bot_id):
                raise RuntimeError("signal_executor_binding_conflict")
            record = self._record_for_slot(existing.get("slot_id") or command.slot_id)
            self._signal_executor_event(
                EventType.BOT_LISTENING,
                command,
                record,
                payload={**existing, "idempotent": True},
                status="LISTENING",
                reason="signal_executor_already_listening",
            )
            return SlotCommandResult(record=record.clone(), message="signal_executor_already_listening")

        with self._lock:
            record = self._record_for_slot(command.slot_id)
            reason = self._start_availability_reason(record, command.account_id, command)
            if reason:
                raise RuntimeError(reason)
            previous_record = record.clone()
            binding = self._build_binding(command)
            now = time.time()
            runtime_generation = 1
            runtime_owner_token = uuid.uuid4().hex
            binding_payload = {
                "binding_type": "backend_webhook_signal_executor",
                **metadata,
                "account_id": command.account_id,
                "deployment_id": command.deployment_id,
                "runner_id": self._runner_id,
                "slot_id": slot_contract_id(record.slot_id),
                "storage_slot_id": record.slot_id,
                "status": "LISTENING",
                "runtime_generation": runtime_generation,
                "runtime_owner_token": runtime_owner_token,
                "created_at": now,
                "updated_at": now,
                "command_id": command.command_id,
                "trace_id": command.trace_id,
            }
            try:
                machine = self._machine(record)
                machine.transition(
                    SlotState.EXECUTOR_PREPARING,
                    reason="signal_executor_start_requested",
                    metadata={
                        "executor_lifecycle": "backend_webhook_signal",
                        "executor_status": "PREPARING",
                        "executor_bot_id": bot_id,
                        "executor_deployment_id": command.deployment_id,
                    },
                )
                self._signal_executor_event(
                    EventType.SIGNAL_EXECUTOR_PREPARING,
                    command,
                    record,
                    payload=binding_payload,
                    status="PREPARING",
                    reason="signal_executor_start_requested",
                )
                record.set_binding(binding, str(record.terminal_path or ""))
                record.metadata.update(
                    {
                        "executor_lifecycle": "backend_webhook_signal",
                        "executor_status": "READY",
                        "executor_bot_id": bot_id,
                        "executor_deployment_id": command.deployment_id,
                        "runtime_generation": runtime_generation,
                        "runtime_owner_token_present": True,
                    }
                )
                machine = self._machine(record)
                machine.transition(SlotState.EXECUTOR_READY, reason="signal_executor_ready")
                self._signal_executor_event(
                    EventType.SIGNAL_EXECUTOR_READY,
                    command,
                    record,
                    payload=binding_payload,
                    status="READY",
                    reason="signal_executor_ready",
                )
                record.metadata["executor_status"] = "LISTENING"
                machine = self._machine(record)
                machine.transition(SlotState.LISTENING, reason="signal_executor_listening")
                binding_payload["updated_at"] = time.time()
                self._executor_bindings.save(command.deployment_id, binding_payload)
                self._signal_executor_event(
                    EventType.BOT_LISTENING,
                    command,
                    record,
                    payload=binding_payload,
                    status="LISTENING",
                    reason="signal_executor_listening",
                )
            except Exception:
                self._records[record.slot_id] = previous_record
                self._state_store.save(previous_record)
                self._executor_bindings.delete(command.deployment_id)
                raise
            return SlotCommandResult(record=record.clone(), message="signal_executor_listening")

    def stop_signal_executor(self, command: RunnerCommand) -> SlotCommandResult:
        if command.command_type != CommandType.STOP_BOT:
            raise ValueError("stop_signal_executor only accepts STOP_BOT")
        existing = self._executor_bindings.load(command.deployment_id) if command.deployment_id else {}
        if not existing:
            existing = self._executor_bindings.find_by_account(command.account_id)
        if not existing:
            record = self._record_for_slot(command.slot_id) if command.slot_id else SlotRuntimeRecord(
                slot_id=slot_storage_id(command.slot_id or "signal_executor"),
                runner_id=self._runner_id,
                runner_profile=self._runner_profile,
                state=SlotState.READY,
            )
            self._signal_executor_event(
                EventType.SIGNAL_EXECUTOR_STOPPED,
                command,
                record,
                payload={"idempotent": True, "binding_present": False},
                status="STOPPED",
                reason="signal_executor_not_bound",
            )
            return SlotCommandResult(record=record.clone(), message="signal_executor_already_stopped")

        if command.account_id and str(existing.get("account_id") or "").strip() != command.account_id:
            raise RuntimeError("signal_executor_binding_conflict")
        if command.deployment_id and str(existing.get("deployment_id") or "").strip() != command.deployment_id:
            raise RuntimeError("signal_executor_binding_conflict")
        if command.slot_id and slot_storage_id(existing.get("slot_id")) != slot_storage_id(command.slot_id):
            raise RuntimeError("signal_executor_binding_conflict")

        deployment_id = str(existing.get("deployment_id") or command.deployment_id).strip()
        with self._lock:
            record = self._record_for_slot(existing.get("slot_id") or command.slot_id)
            previous_record = record.clone()
            try:
                machine = self._machine(record)
                if record.state != SlotState.EXECUTOR_STOPPING:
                    machine.transition(SlotState.EXECUTOR_STOPPING, reason="signal_executor_stop_requested")
                self._signal_executor_event(
                    EventType.SIGNAL_EXECUTOR_STOPPING,
                    command,
                    record,
                    payload=dict(existing),
                    status="STOPPING",
                    reason="signal_executor_stop_requested",
                )
                if record.binding and record.binding.deployment_id == deployment_id:
                    record.binding = None
                for key in (
                    "executor_lifecycle",
                    "executor_status",
                    "executor_bot_id",
                    "executor_deployment_id",
                    "runtime_owner_token_present",
                ):
                    record.metadata.pop(key, None)
                target_state = self._executor_idle_state(record)
                machine = self._machine(record)
                machine.transition(target_state, reason="signal_executor_stopped")
                self._executor_bindings.delete(deployment_id)
                stopped_payload = {**dict(existing), "status": "STOPPED", "stopped_at": time.time()}
                self._signal_executor_event(
                    EventType.SIGNAL_EXECUTOR_STOPPED,
                    command,
                    record,
                    payload=stopped_payload,
                    status="STOPPED",
                    reason="signal_executor_stopped",
                )
                self._signal_executor_event(
                    EventType.BOT_STOPPED,
                    command,
                    record,
                    payload=stopped_payload,
                    status="STOPPED",
                    reason="signal_executor_stopped",
                )
            except Exception:
                self._records[record.slot_id] = previous_record
                self._state_store.save(previous_record)
                raise
            return SlotCommandResult(record=record.clone(), message="signal_executor_stopped")


    def _interactive_handoff_timeout_sec(self) -> float:
        try:
            return max(0.5, float(getattr(self._env, "start_bot_interactive_handoff_timeout_sec", 2.0) or 2.0))
        except Exception:
            return 2.0

    def _interactive_handoff_final_timeout_sec(self) -> float:
        try:
            configured = float(getattr(self._env, "start_bot_interactive_handoff_final_timeout_sec", 15.0) or 15.0)
            return max(self._interactive_handoff_timeout_sec(), configured)
        except Exception:
            return max(self._interactive_handoff_timeout_sec(), 15.0)

    def _interactive_handoff_deadline(self, request_type: str = "") -> float:
        return time.time() + self._interactive_handoff_final_timeout_sec()

    def _inline_handoff_owned_until(self, record: SlotRuntimeRecord) -> float:
        try:
            requested_at = float(record.metadata.get("interactive_handoff_requested_at") or 0.0)
        except Exception:
            requested_at = 0.0
        if requested_at <= 0.0:
            return 0.0
        return requested_at + self._interactive_handoff_timeout_sec() + 1.0

    @staticmethod
    def _interactive_response_text(response: dict[str, Any], key: str) -> str:
        request = response.get("request") if isinstance(response.get("request"), dict) else {}
        value = response.get(key)
        if value is None or value == "":
            value = request.get(key)
        return str(value or "").strip()

    @classmethod
    def _interactive_response_matches(cls, record: SlotRuntimeRecord, response: dict[str, Any]) -> bool:
        if not response:
            return False
        request = response.get("request") if isinstance(response.get("request"), dict) else {}
        binding = record.binding
        expected_command_id = str(getattr(binding, "command_id", "") or "").strip() if binding else ""
        expected_trace_id = str(getattr(binding, "trace_id", "") or "").strip() if binding else ""
        expected_profile_id = str(record.account_id or "").strip()
        response_command_id = cls._interactive_response_text(response, "command_id")
        response_trace_id = cls._interactive_response_text(response, "trace_id")
        response_profile_id = cls._interactive_response_text(response, "profile_id")

        if expected_command_id and response_command_id != expected_command_id:
            return False
        if expected_trace_id and response_trace_id and response_trace_id != expected_trace_id:
            return False
        if expected_profile_id and response_profile_id != expected_profile_id:
            return False
        try:
            requested_at = float(record.metadata.get("interactive_handoff_requested_at") or 0.0)
            processed_at = float(response.get("processed_at") or 0.0)
        except Exception:
            requested_at = 0.0
            processed_at = 0.0
        if requested_at > 0.0 and processed_at > 0.0 and processed_at + 0.001 < requested_at:
            return False
        if request:
            request_slot = slot_storage_id(request.get("slot_id") or "")
            if request_slot and request_slot != slot_storage_id(record.slot_id):
                return False
        return True

    @staticmethod
    def _interactive_response_worker_pid(response: dict[str, Any]) -> int:
        try:
            return int(response.get("worker_pid") or 0)
        except Exception:
            return 0

    def _fail_start_interactive_handoff(self, record: SlotRuntimeRecord, error: str) -> None:
        error_text = str(error or "interactive_handoff_timeout").strip() or "interactive_handoff_timeout"
        with self._lock:
            current = self._record_for_slot(record.slot_id)
            if current.state != SlotState.PREPARING or not current.binding:
                if (
                    not current.binding
                    and current.state in {SlotState.EMPTY, SlotState.READY, SlotState.BROKEN, SlotState.REBUILDING, SlotState.STOPPED}
                    and str(current.account_id or "").strip() == str(record.account_id or "").strip()
                ):
                    self._runtime_launcher.cleanup_slot(current, clear_runtime_snapshot=True)
                self._clear_interactive_handoff_metadata(current)
                self._state_store.save(current)
                return
            current.metadata["interactive_handoff_error"] = error_text
            machine = self._machine(current)
            machine.transition(
                SlotState.BROKEN,
                reason="interactive_handoff_failed",
                error=error_text,
                failure_category=SlotFailureCategory.COMMAND,
            )
            self._runtime_launcher.cleanup_slot(current, clear_runtime_snapshot=True)
            current.clear_binding(keep_sticky=True)
            self._clear_interactive_handoff_metadata(current)
            machine = self._machine(current)
            machine.transition(
                SlotState.REBUILDING,
                reason="start_bot_interactive_handoff_cleanup",
                error="",
                failure_category="",
            )
            machine = self._machine(current)
            machine.transition(
                SlotState.READY,
                reason="start_bot_interactive_handoff_failed",
                error="",
                failure_category="",
            )

    def _await_inline_interactive_start(
        self,
        *,
        record: SlotRuntimeRecord,
        command: RunnerCommand,
        launch: RuntimeLaunchResult,
    ) -> SlotCommandResult:
        deadline_at = time.time() + self._interactive_handoff_timeout_sec()
        while time.time() < deadline_at:
            response = load_launch_response(self._env, record.slot_id)
            if response and not self._interactive_response_matches(record, response):
                time.sleep(0.05)
                continue
            if bool(response.get("accepted")) and bool(response.get("ready")):
                if self._interactive_response_worker_pid(response) <= 0:
                    time.sleep(0.05)
                    continue
                try:
                    resumed_launch = self._runtime_launcher.resume_interactive_start(record)
                except Exception as exc:
                    error_text = str(exc) or "interactive_handoff_resume_failed"
                    self._fail_start_interactive_handoff(record, error_text)
                    raise _StartBotFastFailure(error_text)
                with self._lock:
                    current = self._record_for_slot(record.slot_id)
                    if not current.binding and record.binding:
                        active_job = {}
                        try:
                            load_active_job = getattr(self._runtime_launcher, "load_active_job", None)
                            if callable(load_active_job):
                                active_job = load_active_job(command.account_id)
                        except Exception:
                            active_job = {}
                        active_slot_id = slot_storage_id(active_job.get("slot_id")) if active_job else ""
                        active_deployment_id = str(active_job.get("deployment_id") or "").strip() if active_job else ""
                        worker_pid = self._interactive_response_worker_pid(response)
                        if (
                            active_job
                            and active_slot_id == slot_storage_id(record.slot_id)
                            and active_deployment_id == str(command.deployment_id or "").strip()
                            and worker_pid > 0
                        ):
                            current.set_binding(record.binding, resumed_launch.terminal_path or record.terminal_path)
                            current.worker_pid = resumed_launch.worker_pid
                            current.metadata["interactive_handoff_state_restored_from"] = f"{current.state.value}_binding_lost"
                            self._state_store.save(current)
                    binding_matches = bool(
                        current.binding
                        and str(current.binding.account_id or current.account_id or "").strip()
                        == str(command.account_id or "").strip()
                        and str(current.binding.deployment_id or current.deployment_id or "").strip()
                        == str(command.deployment_id or "").strip()
                    )
                    state_matches = current.state == SlotState.PREPARING or (
                        binding_matches
                        and current.state in {SlotState.IPC_READY, SlotState.WARM_IDLE, SlotState.READY, SlotState.ACTIVE}
                    )
                    if not state_matches or not current.binding:
                        self._fail_start_interactive_handoff(current, "interactive_handoff_state_lost")
                        raise _StartBotFastFailure("interactive_handoff_state_lost")
                    if current.state == SlotState.ACTIVE:
                        current.worker_pid = resumed_launch.worker_pid
                        if resumed_launch.adapter_pid:
                            current.metadata["adapter_pid"] = resumed_launch.adapter_pid
                        self._clear_interactive_handoff_metadata(current)
                        self._state_store.save(current)
                        return SlotCommandResult(record=current.clone(), message="bot_started")
                    if current.state != SlotState.PREPARING:
                        current.metadata["interactive_handoff_state_restored_from"] = current.state.value
                    current.worker_pid = resumed_launch.worker_pid
                    if resumed_launch.adapter_pid:
                        current.metadata["adapter_pid"] = resumed_launch.adapter_pid
                    self._state_store.save(current)
                return self._activate_started_slot(
                    record=current,
                    launch=resumed_launch,
                    trace_id=command.trace_id,
                    command_id=command.command_id,
                    command_type=command.command_type.value,
                    risk_policy=command.risk_policy,
                )
            if response and (response.get("accepted") is False or response.get("error")):
                error_text = str(response.get("error") or "interactive_handoff_failed").strip()
                self._fail_start_interactive_handoff(record, error_text)
                raise _StartBotFastFailure(error_text)
            time.sleep(0.05)
        return SlotCommandResult(record=record.clone(), message="interactive_handoff_pending")

    @staticmethod
    def _interactive_handoff_metadata(record: SlotRuntimeRecord) -> dict[str, Any]:
        return {
            "interactive_handoff_pending": True,
            "interactive_handoff_requested_at": time.time(),
        }

    @staticmethod
    def _clear_interactive_handoff_metadata(record: SlotRuntimeRecord) -> None:
        for key in (
            "interactive_handoff_pending",
            "interactive_handoff_requested_at",
            "interactive_handoff_deadline_at",
            "interactive_handoff_target_session_id",
            "interactive_handoff_error",
        ):
            record.metadata.pop(key, None)

    @staticmethod
    def _risk_policy_for_record(record: SlotRuntimeRecord) -> RiskPolicy:
        binding = record.binding
        if binding is None:
            return RiskPolicy()
        try:
            return RiskPolicy.model_validate(dict(binding.risk_policy or {}))
        except Exception:
            return RiskPolicy()

    def _activate_started_slot(
        self,
        *,
        record: SlotRuntimeRecord,
        launch,
        trace_id: str,
        command_id: str,
        command_type: str,
        risk_policy: RiskPolicy,
    ) -> SlotCommandResult:
        ready_timeout_sec = getattr(launch, "ready_timeout_sec", None)
        try:
            ready_timeout = float(ready_timeout_sec) if ready_timeout_sec is not None else float(self._env.mt5_boot_timeout_sec)
        except Exception:
            ready_timeout = float(self._env.mt5_boot_timeout_sec)
        binding = record.binding
        if binding is None:
            raise RuntimeError("slot_binding_missing")
        account_id = str(binding.account_id or record.account_id or "").strip()
        deployment_id = str(binding.deployment_id or record.deployment_id or "").strip()
        storage_slot_id = record.slot_id
        terminal_path = str(launch.terminal_path or record.terminal_path or "").strip()
        worker_pid = getattr(launch, "worker_pid", None)
        adapter_pid = getattr(launch, "adapter_pid", None)
        profile_class = binding.profile_class
        session = self._execution_adapter.start_or_attach(record, timeout_sec=ready_timeout)
        already_active = False
        with self._lock:
            machine = self._machine(record)
            self._clear_interactive_handoff_metadata(record)
            if record.state == SlotState.ACTIVE:
                active_binding = record.binding
                if (
                    active_binding is None
                    or active_binding.account_id != account_id
                    or (deployment_id and active_binding.deployment_id and active_binding.deployment_id != deployment_id)
                ):
                    raise RuntimeError("slot_active_binding_conflict")
                already_active = True
            else:
                if record.state in {SlotState.IPC_READY, SlotState.WARM_IDLE}:
                    machine.transition(SlotState.PREPARING, reason="interactive_handoff_state_restored")
                    machine = self._machine(record)
                if record.state != SlotState.READY:
                    machine.transition(SlotState.READY, reason="terminal_attached")
                    machine = self._machine(record)
                machine.transition(SlotState.ACTIVE, reason="bot_runtime_started")
            if worker_pid:
                record.worker_pid = int(worker_pid)
            if terminal_path:
                record.terminal_path = terminal_path
            if adapter_pid:
                record.metadata["adapter_pid"] = adapter_pid
            self._risk_guard_for_record(record, risk_policy)
            self._state_store.save(record)
            started_record = record.clone()
        if worker_pid:
            try:
                process_probe = getattr(self._runtime_launcher, "_process_manager", self._process_manager)
                worker_alive = bool(process_probe.is_process_running(int(worker_pid)))
            except Exception:
                worker_alive = True
            if not worker_alive:
                reason = "worker_exited_before_bot_started"
                self._publish_bot_start_failed_event(
                    trace_id=trace_id,
                    command_id=command_id,
                    account_id=account_id,
                    deployment_id=deployment_id,
                    command_type=command_type,
                    record=record,
                    reason=reason,
                    message="Bot worker exited before START could be confirmed.",
                    payload={"terminal_path": terminal_path},
                )
                record.metadata["bot_start_failed_published"] = True
                self._cleanup_failed_start_runtime(record, reason=reason)
                with self._lock:
                    machine = self._machine(record)
                    machine.transition(
                        SlotState.BROKEN,
                        reason=reason,
                        error=reason,
                        failure_category=SlotFailureCategory.COMMAND,
                    )
                    record.clear_binding(keep_sticky=True)
                    machine = self._machine(record)
                    machine.transition(
                        SlotState.REBUILDING,
                        reason="start_bot_failed_cleanup",
                        error="",
                        failure_category="",
                    )
                    machine = self._machine(record)
                    machine.transition(SlotState.READY, reason=reason, error="", failure_category="")
                self._risk_guards.pop(record.slot_id, None)
                raise _StartBotFastFailure(reason)
        if already_active:
            return SlotCommandResult(record=started_record, message="bot_started_idempotent")
        self._publish_event(
            RunnerEvent(
                event_type=EventType.SLOT_IPC_READY,
                trace_id=trace_id,
                command_id=command_id,
                account_id=account_id,
                deployment_id=deployment_id,
                runner_id=self._runner_id,
                slot_id=slot_contract_id(storage_slot_id),
                command_type=command_type,
                state=slot_control_plane_state(SlotState.ACTIVE),
                payload={
                    "terminal_path": terminal_path,
                    "worker_pid": worker_pid,
                    "runtime_generation": session.runtime_generation,
                    "runtime_owner_token_present": bool(session.runtime_owner_token),
                },
            )
        )
        self._publish_event(
            RunnerEvent(
                event_type=EventType.BOT_STARTED,
                trace_id=trace_id,
                command_id=command_id,
                account_id=account_id,
                deployment_id=deployment_id,
                runner_id=self._runner_id,
                slot_id=slot_contract_id(storage_slot_id),
                command_type=command_type,
                state=slot_control_plane_state(SlotState.ACTIVE),
                payload={
                    "terminal_path": terminal_path,
                    "worker_pid": worker_pid,
                    "adapter_pid": adapter_pid,
                    "profile_class": profile_class,
                    "runner_state": SlotState.ACTIVE.value,
                    "storage_slot_id": storage_slot_id,
                    "attach_existing_terminal": bool(getattr(launch, "attach_existing_terminal", False)),
                    "runtime_generation": session.runtime_generation or started_record.metadata.get("runtime_generation"),
                    "runtime_owner_token_present": bool(session.runtime_owner_token)
                    or bool(started_record.metadata.get("runtime_owner_token_present")),
                },
            )
        )
        if self._state_sync is not None:
            self._state_sync.watch_slot(session)
            self._state_sync.sync_once(
                session,
                trace_id=trace_id,
                command_id=command_id,
                command_type=command_type,
                force=True,
            )
        return SlotCommandResult(record=started_record, message="bot_started")

    def _activate_recovered_slot(
        self,
        *,
        record: SlotRuntimeRecord,
        launch,
        reason: str,
        plan_payload: dict[str, Any] | None = None,
    ) -> SlotRuntimeRecord:
        recovery_timeout_sec = max(
            float(getattr(self._env, "mt5_boot_timeout_sec", 45.0) or 45.0),
            float(
                getattr(
                    self._env,
                    "mt5_recovery_boot_timeout_sec",
                    getattr(self._env, "mt5_boot_timeout_sec", 45.0),
                )
                or getattr(self._env, "mt5_boot_timeout_sec", 45.0)
            ),
        )
        session = self._execution_adapter.start_or_attach(record, timeout_sec=recovery_timeout_sec)
        with self._lock:
            machine = self._machine(record)
            self._clear_interactive_handoff_metadata(record)
            record.metadata["mt5_recovery_status"] = "recovered"
            record.metadata["mt5_recovery_attempts"] = 0
            record.metadata["mt5_recovery_retry_after"] = 0.0
            record.metadata["mt5_recovery_last_recovered_at"] = time.time()
            record.metadata["last_mt5_recovery_error"] = ""
            machine.transition(SlotState.READY, reason="mt5_auto_recovery_attached")
            machine.transition(SlotState.ACTIVE, reason="mt5_auto_recovery_completed")
        if self._state_sync is not None:
            self._state_sync.watch_slot(session)
            self._state_sync.sync_once(
                session,
                trace_id="",
                command_id="",
                command_type="AUTO_RECOVERY",
                force=True,
            )
        self._runtime_log(
            record,
            status="mt5_recovered",
            reason=reason,
            message="MT5 auto recovery completed",
            payload=dict(plan_payload or {}),
        )
        return record.clone()

    def _scale_vps_decision(self, account_id: str = "") -> dict[str, Any]:
        return evaluate_scale_vps(
            records=self._candidate_slots(),
            runner_id=self._runner_id,
            max_slots=self._env.max_slots,
            soft_redirect_at=self._env.scale_vps_redirect_at,
            hard_limit=self._env.scale_vps_hard_limit,
            account_id=account_id,
        )

    def reserve_or_login_slot(self, command: RunnerCommand) -> SlotCommandResult:
        if command.command_type != CommandType.RESERVE_OR_LOGIN_SLOT:
            raise ValueError("reserve_or_login_slot only accepts RESERVE_OR_LOGIN_SLOT")
        validate = getattr(self._runtime_launcher, "_validate_runtime_credentials_for_start", None)
        if callable(validate):
            validate(command)
        profile_class = str(command.runner_profile or self._runner_profile)
        command_payload = dict(command.payload or {})
        login_reservation_id = str(
            command_payload.get("login_reservation_id")
            or command_payload.get("reservation_id")
            or command_payload.get("binding_id")
            or ""
        ).strip()

        with self._lock:
            existing = self._find_active_for_account(command.account_id, include_warm_bound=True)
            if existing is not None:
                if command.slot_id and slot_storage_id(command.slot_id) != slot_storage_id(existing.slot_id):
                    if self._is_login_slot_record(existing):
                        self._release_login_slot_record(
                            self._record_for_slot(existing.slot_id),
                            reason="login_slot_replaced",
                            cleanup_runtime=True,
                        )
                    else:
                        raise RuntimeError("active_finder_slot_mismatch")
                else:
                    return SlotCommandResult(record=existing.clone(), message="account_login_already_reserved")

            scale_decision = self._scale_vps_decision(command.account_id)
            if self._env.scale_vps_enforce_redirect and not bool(scale_decision.get("allow_start_on_this_runner")):
                reason = str(scale_decision.get("reason") or "scale_vps_redirect_required")
                hard_limit = int(scale_decision.get("hard_limit") or self._env.max_slots or 1)
                active_users = int(scale_decision.get("active_users") or 0)
                allow_explicit_ready_slot = False
                if reason == "scale_vps_redirect_required" and command.slot_id and active_users < hard_limit:
                    requested = self._record_for_slot(command.slot_id)
                    allow_explicit_ready_slot = not self._start_availability_reason(requested, command.account_id, command)
                if not allow_explicit_ready_slot:
                    raise RuntimeError(reason)
                self._log.info(
                    "[SCALE_VPS] soft redirect bypassed for explicit ready slot account_id=%s slot_id=%s active_users=%s hard_limit=%s",
                    command.account_id,
                    slot_contract_id(command.slot_id),
                    active_users,
                    hard_limit,
                )

            record = self._select_slot(command)
            previous_record = record.clone()
            try:
                terminal_path = self._execution_adapter.resolve_terminal_path(record.slot_id)
                record.set_binding(SlotBinding(
                    account_id=command.account_id, deployment_id=command.deployment_id,
                    login=command.login, server=command.server, bot_name="prepare_account",
                    bot_version="", runtime_language="python", entrypoint="prepare_account",
                    config_path="", trace_id=command.trace_id, command_id=command.command_id,
                    profile_class=profile_class, risk_policy=command.risk_policy.model_dump(mode="json"),
                    strategy_params=dict(command.strategy_params or {}),
                    broker_metadata=dict(command.broker_metadata or {}),
                ), terminal_path)
                handoff_required, target_session_id = self._runtime_launcher.interactive_handoff_decision()
                metadata = {
                    "prepare_account_pending": True,
                    "prepare_account_requested_at": time.time(),
                    "prepare_account_command_type": command.command_type.value,
                    "login_slot_status": "reserved",
                    "login_reservation_id": login_reservation_id,
                    "reservation_id": login_reservation_id,
                    "binding_id": str(command_payload.get("binding_id") or ""),
                    "login_slot_ttl_sec": command_payload.get("login_slot_ttl_sec") or 300,
                    **(self._interactive_handoff_metadata(record) if handoff_required else {}),
                }
                if handoff_required:
                    metadata.update(
                        interactive_handoff_deadline_at=self._interactive_handoff_deadline(),
                        interactive_handoff_target_session_id=target_session_id,
                    )
                self._machine(record).transition(
                    SlotState.PREPARING,
                    reason="reserve_or_login_slot_requested",
                    metadata=metadata,
                )
            except Exception:
                self._records[record.slot_id] = previous_record
                self._state_store.save(previous_record)
                raise

        payload = {
            "cmd_id": command.command_id, "trace_id": command.trace_id,
            "cmd_type": "prepare_account", "requested_cmd_type": command.command_type.value,
            "created_at": int(command.requested_at), "profile_id": command.profile_id,
            "account_id": command.account_id, "deployment_id": command.deployment_id,
            "node_id": self._env.node_id, "runner_id": command.runner_id or self._env.node_id,
            "slot_id": record.slot_id, "terminal_path": record.terminal_path,
            "account_login": command.login, "account_server": command.server,
            "login": command.login, "server": command.server, "account_password": command.account.password,
            "password_present": True, "account_password_present": True,
            "runtime_language": "python", "entrypoint": "prepare_account", "profile_class": profile_class,
            "payload": command_payload, "strategy_params": dict(command.strategy_params or {}),
            "broker_metadata": dict(command.broker_metadata or {}),
            "login_reservation_id": login_reservation_id,
            "reservation_id": login_reservation_id,
            "binding_id": str(command_payload.get("binding_id") or ""),
            "login_slot_ttl_sec": command_payload.get("login_slot_ttl_sec") or 300,
            "runtime_state": "queued_by_runner_manager",
            "worker_owns_mt5": bool(getattr(self._env, "slot_worker_owns_mt5", True)),
            "runtime_generation": record.metadata.get("runtime_generation") or 0,
            "force_spawn_terminal": True, "force_cleanup_on_ipc_retry": True,
            "attach_existing_terminal": False, "already_initialized": False,
            "clean_slot_start": bool(getattr(self._env, "kill_terminal_before_start", False)),
        }
        try:
            if bool(record.metadata.get("interactive_handoff_pending")):
                launch = self._runtime_launcher.queue_interactive_handoff(
                    record, profile_id=command.profile_id, payload=payload,
                    request_type="start_bot", command_id=command.command_id,
                    trace_id=command.trace_id, reason="reserve_or_login_slot",
                    source="slot_manager.reserve_or_login_slot",
                    target_session_id=record.metadata.get("interactive_handoff_target_session_id"),
                )
            else:
                launch = self._runtime_launcher._spawn_runtime_from_payload(
                    payload=payload, record=record,
                    path=self._runtime_launcher._active_job_path(command.profile_id), attached_terminal=False,
                )
        except Exception:
            with self._lock:
                current = self._record_for_slot(record.slot_id)
                current.clear_binding(keep_sticky=False)
                self._clear_interactive_handoff_metadata(current)
                self._clear_login_slot_metadata(current)
                self._machine(current).transition(SlotState.READY, reason="reserve_or_login_slot_failed")
            raise
        with self._lock:
            record = self._record_for_slot(record.slot_id)
            if launch.worker_pid:
                record.worker_pid = launch.worker_pid
            if launch.adapter_pid:
                record.metadata["adapter_pid"] = launch.adapter_pid
            if launch.worker_pid:
                record.metadata["prepare_account_worker_started_at"] = time.time()
                record.metadata["login_slot_status"] = "preparing"
            self._state_store.save(record)
            return SlotCommandResult(record=record.clone(), message="account_login_prepare_pending")

    def start_bot(self, command: RunnerCommand) -> SlotCommandResult:
        if command.command_type != CommandType.START_BOT:
            raise ValueError("start_bot only accepts START_BOT")
        command_payload = dict(command.payload or {})
        bot_identifiers = [
            command.bot.bot_name if command.bot else "",
            command_payload.get("bot_code"),
            command_payload.get("bot_id"),
            command_payload.get("selected_bot_code"),
        ]
        if bot_identifier_excluded(bot_identifiers, getattr(self._env, "runner_bot_catalog_excluded_bots", [])):
            raise RuntimeError("bot_disabled")
        if not runner_profile_supports(command.bot.profile_class.value if command.bot else "", self._runner_profile):
            raise RuntimeError("runner_profile_capacity_exceeded")

        with self._lock:
            existing = self._find_active_for_account(command.account_id)
            reuse_record: SlotRuntimeRecord | None = None
            if existing is not None:
                requested_slot = slot_storage_id(command.slot_id) if command.slot_id else ""
                if self._is_login_slot_record(existing):
                    if requested_slot and requested_slot != existing.slot_id:
                        raise RuntimeError("active_finder_slot_mismatch")
                    reuse_record = self._record_for_slot(existing.slot_id)
                elif existing.deployment_id and existing.deployment_id != command.deployment_id:
                    raise RuntimeError("account_has_active_deployment")
                else:
                    self._log.info(
                        "[SLOT_MANAGER] idempotent start replay account_id=%s deployment_id=%s slot_id=%s state=%s",
                        command.account_id,
                        command.deployment_id,
                        existing.slot_id,
                        existing.state.value,
                    )
                    return SlotCommandResult(record=existing.clone(), message="deployment_already_active")

            scale_decision = self._scale_vps_decision(command.account_id)
            if self._env.scale_vps_enforce_redirect and not bool(scale_decision.get("allow_start_on_this_runner")):
                reason = str(scale_decision.get("reason") or "scale_vps_redirect_required")
                if reuse_record is not None:
                    self._log.info(
                        "[SCALE_VPS] start bypassed for prepared login slot account_id=%s deployment_id=%s slot_id=%s reason=%s active_users=%s hard_limit=%s",
                        command.account_id,
                        command.deployment_id,
                        slot_contract_id(reuse_record.slot_id),
                        reason,
                        scale_decision.get("active_users"),
                        scale_decision.get("hard_limit"),
                    )
                else:
                    self._log.warning(
                        "[SCALE_VPS] start rejected account_id=%s deployment_id=%s active_users=%s soft_redirect_at=%s hard_limit=%s sticky=%s reason=%s",
                        command.account_id,
                        command.deployment_id,
                        scale_decision.get("active_users"),
                        scale_decision.get("soft_redirect_at"),
                        scale_decision.get("hard_limit"),
                        scale_decision.get("account_has_sticky_slot"),
                        reason,
                    )
                    raise RuntimeError(reason)

            record = reuse_record or self._select_slot(command)
            self._release_backend_controlled_broken_bindings_for_start(command, keep_slot_id=record.slot_id)
            if record.state == SlotState.BROKEN:
                self._prepare_backend_controlled_broken_slot_for_start(record, command)
            previous_record = record.clone()
            if reuse_record is not None:
                reuse_payload = dict(command.payload or {})
                reuse_payload["reuse_login_slot"] = True
                reuse_payload["runtime_login_already_verified"] = True
                reuse_payload.setdefault("login_slot_runner_id", self._runner_id)
                reuse_payload.setdefault("login_slot_slot_id", slot_contract_id(record.slot_id))
                for key in ("login_reservation_id", "reservation_id", "binding_id", "login_slot_ttl_sec"):
                    if reuse_payload.get(key) in (None, "") and record.metadata.get(key) not in (None, ""):
                        reuse_payload[key] = record.metadata.get(key)
                command = command.model_copy(update={"payload": reuse_payload})
            binding = self._build_binding(command)
            terminal_path = self._execution_adapter.resolve_terminal_path(record.slot_id)
            try:
                record.set_binding(binding, terminal_path)
                if bool(getattr(self._env, "kill_terminal_before_start", False)):
                    for key in (
                        "ipc_ready",
                        "resident_worker_owner",
                        "resident_worker_pid",
                        "resident_worker_heartbeat_at",
                        "last_ipc_healthcheck_at",
                        "runtime_owner_token_present",
                    ):
                        record.metadata.pop(key, None)
                record.metadata["resource_policy"] = resolve_runner_resource_policy(
                    self._runner_profile,
                    self._env.max_slots,
                ).to_dict()
                handoff_required = False
                handoff_target_session_id: int | None = None
                decision = getattr(self._runtime_launcher, "interactive_handoff_decision", None)
                if callable(decision):
                    handoff_required, handoff_target_session_id = decision()
                transition_metadata = None
                if handoff_required:
                    transition_metadata = self._interactive_handoff_metadata(record)
                    transition_metadata["interactive_handoff_deadline_at"] = self._interactive_handoff_deadline()
                    transition_metadata["interactive_handoff_target_session_id"] = handoff_target_session_id
                    transition_metadata["interactive_handoff_error"] = ""
                if reuse_record is not None:
                    self._clear_login_slot_metadata(record)
                machine = self._machine(record)
                machine.transition(
                    SlotState.PREPARING,
                    reason="start_bot_requested",
                    metadata=transition_metadata,
                )
            except Exception:
                self._records[record.slot_id] = previous_record
                self._state_store.save(previous_record)
                self._log.exception(
                    "start preparation failed; restored slot state slot_id=%s account_id=%s deployment_id=%s",
                    record.slot_id,
                    command.account_id,
                    command.deployment_id,
                )
                raise
            self._log.info(
                "[SLOT_MANAGER] start requested account_id=%s deployment_id=%s slot_id=%s sticky=%s",
                command.account_id,
                command.deployment_id,
                record.slot_id,
                record.sticky_account_id == command.account_id,
            )

        try:
            launch = self._runtime_launcher.launch_start(command, record)
            with self._lock:
                record.worker_pid = launch.worker_pid
                try:
                    active_job = self._runtime_launcher.load_active_job(command.account_id)
                except Exception:
                    active_job = {}
                if active_job:
                    record.metadata["runtime_generation"] = active_job.get("runtime_generation") or 0
                    record.metadata["runtime_owner_token_present"] = bool(active_job.get("runtime_owner_token"))
                if launch.adapter_pid:
                    record.metadata["adapter_pid"] = launch.adapter_pid
                if launch.handoff_pending:
                    record.metadata.setdefault("interactive_handoff_requested_at", time.time())
                    current_deadline = float(record.metadata.get("interactive_handoff_deadline_at") or 0.0)
                    if current_deadline <= time.time():
                        record.metadata["interactive_handoff_deadline_at"] = self._interactive_handoff_deadline()
                    record.metadata["interactive_handoff_pending"] = True
                    record.metadata["interactive_handoff_target_session_id"] = launch.target_session_id
                    record.metadata["interactive_handoff_error"] = ""
                self._state_store.save(record)
            if launch.worker_pid:
                self._publish_event(
                    RunnerEvent(
                        event_type=EventType.BOT_WORKER_STARTED,
                        trace_id=command.trace_id,
                        command_id=command.command_id,
                        account_id=command.account_id,
                        deployment_id=command.deployment_id,
                        runner_id=self._runner_id,
                        slot_id=slot_contract_id(record.slot_id),
                        command_type=command.command_type.value,
                        state=slot_control_plane_state(record.state),
                        payload={
                            "worker_pid": launch.worker_pid,
                            "terminal_path": launch.terminal_path,
                            "runtime_generation": record.metadata.get("runtime_generation"),
                            "attach_existing_terminal": bool(launch.attach_existing_terminal),
                        },
                    )
                )
            if launch.handoff_pending:
                self._runtime_log(
                    record,
                    status="interactive_handoff_pending",
                    reason="start_bot_waiting_for_interactive_mt5",
                    message="Queued interactive MT5 handoff before worker bootstrap",
                    payload={
                        "slot_id": record.slot_id,
                        "target_session_id": launch.target_session_id,
                        "storage_slot_id": record.slot_id,
                    },
                )
                if bool(getattr(self._runtime_launcher, "inline_interactive_handoff_wait_enabled", False)):
                    return self._await_inline_interactive_start(record=record, command=command, launch=launch)
                return SlotCommandResult(record=record.clone(), message="interactive_handoff_pending")
            return self._activate_started_slot(
                record=record,
                launch=launch,
                trace_id=command.trace_id,
                command_id=command.command_id,
                command_type=command.command_type.value,
                risk_policy=command.risk_policy,
            )
        except _StartBotFastFailure as exc:
            if not bool(record.metadata.get("bot_start_failed_published")):
                self._publish_bot_start_failed(
                    command,
                    record,
                    reason=str(exc) or "bot_start_failed",
                    message="Bot START failed before runtime activation completed.",
                )
                record.metadata["bot_start_failed_published"] = True
            self._cleanup_failed_start_runtime(record, reason=str(exc) or "bot_start_failed")
            raise
        except Exception as exc:
            self._publish_bot_start_failed(
                command,
                record,
                reason=str(exc) or "bot_start_failed",
                message="Bot START failed before runtime activation completed.",
            )
            try:
                self._runtime_launcher.stop(record, keep_sticky=True)
            except Exception:
                self._log.warning(
                    "runtime stop raised during failed START cleanup slot_id=%s account_id=%s deployment_id=%s",
                    record.slot_id,
                    record.account_id,
                    record.deployment_id,
                    exc_info=True,
                )
            self._cleanup_failed_start_runtime(record, reason="start_bot_command_failed")
            with self._lock:
                record = self._record_for_slot(record.slot_id)
                record.clear_binding(keep_sticky=True)
                self._clear_interactive_handoff_metadata(record)
                self._risk_guards.pop(record.slot_id, None)
                if record.state == SlotState.BROKEN:
                    machine = self._machine(record)
                    machine.transition(
                        SlotState.REBUILDING,
                        reason="start_bot_command_failed_cleanup",
                        error="",
                        failure_category="",
                    )
                if record.state in {SlotState.IPC_READY, SlotState.WARM_IDLE}:
                    pass
                elif record.state != SlotState.READY:
                    machine = self._machine(record)
                    machine.transition(
                        SlotState.READY,
                        reason="start_bot_command_failed",
                        error="",
                        failure_category="",
                    )
                self._state_store.save(record)
            raise

    def resume_pending_starts(self) -> list[SlotRuntimeRecord]:
        return self._resume_pending_interactive_handoffs(
            expected_state=SlotState.PREPARING,
            timeout_error="interactive_handoff_timeout",
            failed_reason="interactive_handoff_failed",
            resume_failed_reason="interactive_handoff_resume_failed",
            failure_category=SlotFailureCategory.COMMAND,
            on_success=lambda record, launch, _response: self._activate_started_slot(
                record=record,
                launch=launch,
                trace_id=record.binding.trace_id,
                command_id=record.binding.command_id,
                command_type=CommandType.START_BOT.value,
                risk_policy=self._risk_policy_for_record(record),
            ).record,
        )

    def resume_pending_recoveries(self) -> list[SlotRuntimeRecord]:
        return self._resume_pending_interactive_handoffs(
            expected_state=SlotState.REBUILDING,
            timeout_error="interactive_recovery_timeout",
            failed_reason="interactive_mt5_recovery_failed",
            resume_failed_reason="interactive_mt5_recovery_resume_failed",
            failure_category=SlotFailureCategory.MT5,
            decorate_failure=self._mark_recovery_resume_failure,
            on_success=lambda record, launch, response: self._activate_recovered_slot(
                record=record,
                launch=launch,
                reason=str(record.metadata.get("last_mt5_recovery_reason") or ""),
                plan_payload={"response": response},
            ),
        )

    def resume_active_state_sync(self) -> list[SlotRuntimeRecord]:
        if self._state_sync is None:
            return []
        sessions: list[MT5SlotSession] = []
        resumed: list[SlotRuntimeRecord] = []
        with self._lock:
            for record in self._candidate_slots():
                binding = record.binding
                if record.state not in {SlotState.ACTIVE, SlotState.RUNNING} or not binding:
                    continue
                try:
                    active_job = self._runtime_launcher.load_active_job(binding.account_id)
                except Exception:
                    active_job = {}
                if (
                    not active_job
                    or slot_storage_id(active_job.get("slot_id")) != record.slot_id
                    or str(active_job.get("deployment_id") or "").strip() != binding.deployment_id
                ):
                    continue
                try:
                    worker_pid = int(active_job.get("worker_pid") or active_job.get("pid") or record.worker_pid or 0)
                except Exception:
                    worker_pid = 0
                if worker_pid <= 0 or not self._process_manager.is_process_running(worker_pid):
                    continue
                terminal_path = str(active_job.get("terminal_path") or record.terminal_path or "").strip()
                runtime_token = str(active_job.get("runtime_owner_token") or "").strip()
                try:
                    runtime_generation = int(active_job.get("runtime_generation") or record.metadata.get("runtime_generation") or 0)
                except Exception:
                    runtime_generation = 0
                record.worker_pid = worker_pid
                if terminal_path:
                    record.terminal_path = terminal_path
                if runtime_generation:
                    record.metadata["runtime_generation"] = runtime_generation
                record.metadata["runtime_owner_token_present"] = bool(runtime_token)
                self._state_store.save(record)
                sessions.append(MT5SlotSession(
                    slot_id=record.slot_id,
                    terminal_path=record.terminal_path,
                    worker_pid=worker_pid,
                    account_id=binding.account_id,
                    deployment_id=binding.deployment_id,
                    binding_snapshot=binding.to_dict(),
                    runtime_owner_token=runtime_token,
                    runtime_generation=runtime_generation,
                )
                )
                resumed.append(record.clone())
        for session in sessions:
            self._state_sync.watch_slot(session)
            try:
                self._state_sync.sync_once(session, command_type="STARTUP_RESUME", force=True)
            except Exception:
                self._log.warning("startup state_sync resume failed slot_id=%s", session.slot_id, exc_info=True)
        return resumed

    def _mark_recovery_resume_failure(self, record: SlotRuntimeRecord, error: str) -> None:
        record.metadata["mt5_recovery_status"] = "failed"
        record.metadata["mt5_recovery_last_failed_at"] = time.time()
        record.metadata["last_mt5_recovery_error"] = str(error or "")

    def _resume_pending_interactive_handoffs(
        self,
        *,
        expected_state: SlotState,
        timeout_error: str,
        failed_reason: str,
        resume_failed_reason: str,
        failure_category: SlotFailureCategory,
        on_success,
        decorate_failure=None,
    ) -> list[SlotRuntimeRecord]:
        resumed: list[SlotRuntimeRecord] = []
        pending_slot_ids: list[str] = []
        with self._lock:
            for record in self._candidate_slots():
                if record.state != expected_state:
                    continue
                if not record.binding:
                    continue
                if not bool(record.metadata.get("interactive_handoff_pending")):
                    continue
                now = time.time()
                try:
                    deadline_at = float(record.metadata.get("interactive_handoff_deadline_at") or 0.0)
                except Exception:
                    deadline_at = 0.0
                if (
                    expected_state == SlotState.PREPARING
                    and now < self._inline_handoff_owned_until(record)
                    and not (deadline_at > 0.0 and now >= deadline_at)
                ):
                    continue
                pending_slot_ids.append(record.slot_id)

        for slot_id in pending_slot_ids:
            try:
                with self._lock:
                    record = self._record_for_slot(slot_id)
                    if record.state != expected_state or not record.binding:
                        continue
                    response = load_launch_response(self._env, slot_id)
                    response_is_current = bool(response)
                    deadline_at = float(record.metadata.get("interactive_handoff_deadline_at") or 0.0)
                    if response and not self._interactive_response_matches(record, response):
                        response_is_current = False
                        response = {}
                    response_ready = bool(response.get("accepted")) and bool(response.get("ready"))
                    if response_ready and self._interactive_response_worker_pid(response) <= 0:
                        if deadline_at > 0.0 and time.time() < deadline_at:
                            continue
                        response = {**response, "error": "interactive_start_worker_missing"}
                        response_ready = False
                    if not response_ready:
                        if deadline_at > 0.0 and time.time() < deadline_at:
                            continue
                        error = str(response.get("error") or "").strip() or timeout_error
                        if response and not response_is_current:
                            error = timeout_error
                        record.metadata["interactive_handoff_error"] = error
                        if callable(decorate_failure):
                            decorate_failure(record, error)
                        machine = self._machine(record)
                        machine.transition(
                            SlotState.BROKEN,
                            reason=failed_reason,
                            error=error,
                            failure_category=failure_category,
                        )
                        if failure_category == SlotFailureCategory.COMMAND:
                            self._publish_bot_start_failed_event(
                                trace_id=record.binding.trace_id if record.binding else "",
                                command_id=record.binding.command_id if record.binding else "",
                                account_id=record.account_id,
                                deployment_id=record.deployment_id,
                                command_type=CommandType.START_BOT.value,
                                record=record,
                                reason=error,
                                message="Interactive START handoff did not produce a runnable worker.",
                            )
                        self._runtime_launcher.cleanup_slot(
                            record,
                            clear_runtime_snapshot=failure_category == SlotFailureCategory.COMMAND,
                        )
                        if failure_category == SlotFailureCategory.COMMAND:
                            record.clear_binding(keep_sticky=True)
                            self._clear_interactive_handoff_metadata(record)
                            machine = self._machine(record)
                            machine.transition(
                                SlotState.REBUILDING,
                                reason="start_bot_interactive_handoff_cleanup",
                                error="",
                                failure_category="",
                            )
                            machine = self._machine(record)
                            machine.transition(
                                SlotState.READY,
                                reason="start_bot_interactive_handoff_failed",
                                error="",
                                failure_category="",
                            )
                        continue

                launch = self._runtime_launcher.resume_interactive_start(record)
                with self._lock:
                    record = self._record_for_slot(slot_id)
                    if record.state != expected_state or not record.binding:
                        continue
                    record.worker_pid = launch.worker_pid
                    if launch.adapter_pid:
                        record.metadata["adapter_pid"] = launch.adapter_pid
                    if expected_state == SlotState.PREPARING and bool(record.metadata.get("prepare_account_pending")):
                        record.metadata["prepare_account_worker_started_at"] = time.time()
                        record.metadata["login_slot_status"] = "preparing"
                        self._clear_interactive_handoff_metadata(record)
                        self._state_store.save(record)
                        resumed.append(record.clone())
                        continue
                    self._state_store.save(record)
                resumed.append(on_success(record, launch, response))
            except Exception as exc:
                with self._lock:
                    record = self._record_for_slot(slot_id)
                    if record.state != expected_state:
                        continue
                    error_text = str(exc)
                    profile_id = record.account_id
                    active_job_path = self._env.active_jobs_dir().resolve() / f"{profile_id}.json" if profile_id else Path()
                    snapshot_path = self._env.execution_snapshots_dir().resolve() / f"{record.slot_id}.json"
                    request_path = self._env.interactive_launch_requests_dir().resolve() / f"{record.slot_id}.json"
                    response_path = self._env.interactive_launch_responses_dir().resolve() / f"{record.slot_id}.json"
                    record.metadata["interactive_handoff_error"] = error_text
                    self._runtime_log(
                        record,
                        status=resume_failed_reason,
                        reason="resume_exception",
                        message=error_text,
                        payload={
                            "slot_id": record.slot_id,
                            "normalized_slot_id": record.slot_id,
                            "deployment_id": record.deployment_id,
                            "command_id": record.binding.command_id if record.binding else "",
                            "trace_id": record.binding.trace_id if record.binding else "",
                            "active_job_path": str(active_job_path) if active_job_path else "",
                            "active_job_present": bool(active_job_path and active_job_path.is_file()),
                            "snapshot_path": str(snapshot_path),
                            "snapshot_present": snapshot_path.is_file(),
                            "handoff_request_path": str(request_path),
                            "handoff_request_present": request_path.is_file(),
                            "handoff_response_path": str(response_path),
                            "handoff_response_present": response_path.is_file(),
                            "worker_pid": record.worker_pid,
                            "exact_exception": error_text,
                        },
                    )
                    command_bootstrap_failure = (
                        failure_category == SlotFailureCategory.COMMAND
                        and error_text.startswith("slot_bootstrap_failed:fatal_")
                    )
                    if command_bootstrap_failure:
                        self._publish_bot_start_failed_event(
                            trace_id=record.binding.trace_id if record.binding else "",
                            command_id=record.binding.command_id if record.binding else "",
                            account_id=record.account_id,
                            deployment_id=record.deployment_id,
                            command_type=CommandType.START_BOT.value,
                            record=record,
                            reason=error_text,
                            message="Interactive START worker reported a fatal bootstrap failure.",
                        )
                        self._runtime_launcher.cleanup_slot(record, clear_runtime_snapshot=True)
                        record.clear_binding(keep_sticky=True)
                        self._clear_interactive_handoff_metadata(record)
                        machine = self._machine(record)
                        machine.transition(
                            SlotState.READY,
                            reason="start_bot_command_bootstrap_failed",
                            error="",
                            failure_category="",
                        )
                        continue
                    if callable(decorate_failure):
                        decorate_failure(record, error_text)
                    machine = self._machine(record)
                    machine.transition(
                        SlotState.BROKEN,
                        reason=resume_failed_reason,
                        error=error_text,
                        failure_category=failure_category,
                    )
                    if failure_category == SlotFailureCategory.COMMAND:
                        self._publish_bot_start_failed_event(
                            trace_id=record.binding.trace_id if record.binding else "",
                            command_id=record.binding.command_id if record.binding else "",
                            account_id=record.account_id,
                            deployment_id=record.deployment_id,
                            command_type=CommandType.START_BOT.value,
                            record=record,
                            reason=error_text,
                            message="Interactive START resume failed before runtime activation completed.",
                        )
                    self._runtime_launcher.cleanup_slot(
                        record,
                        clear_runtime_snapshot=failure_category == SlotFailureCategory.COMMAND,
                    )
        return resumed

    def stop_bot(self, command: RunnerCommand, *, keep_sticky: bool = False) -> SlotCommandResult:
        with self._lock:
            record = self._find_active_for_account(
                command.account_id,
                include_warm_bound=True,
                hydrate_from_active_job=True,
                deployment_id=command.deployment_id,
            )
            if record is not None:
                if command.slot_id and slot_storage_id(command.slot_id) != slot_storage_id(record.slot_id):
                    raise RuntimeError("active_finder_slot_mismatch")
                machine = self._machine(record)
                machine.transition(SlotState.STOPPING, reason="stop_bot_requested")
                stop_record = record.clone()
            else:
                stop_record = None
        if stop_record is not None:
            self._publish_event(
                RunnerEvent(
                    event_type=EventType.BOT_STOP_REQUESTED,
                    trace_id=command.trace_id,
                    command_id=command.command_id,
                    account_id=command.account_id,
                    deployment_id=command.deployment_id,
                    runner_id=self._runner_id,
                    slot_id=slot_contract_id(stop_record.slot_id),
                    command_type=command.command_type.value,
                    state=slot_control_plane_state(stop_record.state),
                    payload={
                        "terminal_path": stop_record.terminal_path,
                        "worker_pid": stop_record.worker_pid,
                        "runtime_generation": stop_record.metadata.get("runtime_generation"),
                    },
                )
            )
        if record is None:
            return self._stop_bot_idempotent_cleanup(command, keep_sticky=keep_sticky)
        preserved_terminal_path = str(record.terminal_path or "").strip()
        stop_error = None
        try:
            stopped = self._runtime_launcher.stop(record, keep_sticky=keep_sticky, stop_command=command)
        except RuntimeError as exc:
            stop_error = str(exc)
            worker_alive = bool(record.worker_pid and self._process_manager.is_process_running(record.worker_pid))
            try:
                terminal_alive = bool(record.terminal_path and terminal_pids_for_path(record.terminal_path))
            except Exception:
                terminal_alive = False
            if stop_error == "slot_terminal_kill_failed" and not worker_alive and not terminal_alive:
                self._log.warning(
                    "[SLOT_MANAGER] stop terminal kill raced with process exit; releasing local slot account_id=%s deployment_id=%s slot_id=%s worker_pid=%s",
                    command.account_id,
                    command.deployment_id,
                    record.slot_id,
                    record.worker_pid,
                )
                stopped = False
            else:
                raise
        preserved_terminal_pids: list[int] = []
        if stopped and preserved_terminal_path and not bool(getattr(self._env, "kill_terminal_on_stop", False)):
            try:
                preserved_terminal_pids = terminal_pids_for_path(preserved_terminal_path)
            except Exception:
                preserved_terminal_pids = []
        local_release = False
        if not stopped:
            worker_alive = bool(record.worker_pid and self._process_manager.is_process_running(record.worker_pid))
            try:
                terminal_alive = bool(record.terminal_path and terminal_pids_for_path(record.terminal_path))
            except Exception:
                terminal_alive = False
            local_release = not worker_alive and not terminal_alive
        if stopped or local_release:
            self._publish_event(
                RunnerEvent(
                    event_type=EventType.BOT_WORKER_STOPPED,
                    trace_id=command.trace_id,
                    command_id=command.command_id,
                    account_id=command.account_id,
                    deployment_id=command.deployment_id,
                    runner_id=self._runner_id,
                    slot_id=slot_contract_id(record.slot_id),
                    command_type=command.command_type.value,
                    state=slot_control_plane_state(SlotState.STOPPING),
                    payload={
                        "terminal_path": record.terminal_path,
                        "worker_pid": record.worker_pid,
                        "runtime_generation": record.metadata.get("runtime_generation"),
                        "local_release": local_release,
                    },
                )
            )
        if self._state_sync is not None:
            self._state_sync.unwatch_slot(record.slot_id)
        with self._lock:
            if stopped or local_release:
                record.clear_binding(keep_sticky=keep_sticky)
                self._clear_interactive_handoff_metadata(record)
                self._clear_login_slot_metadata(record)
                if preserved_terminal_pids:
                    record.terminal_path = preserved_terminal_path
                    record.metadata["terminal_preserved"] = True
                    record.metadata["terminal_preserved_at"] = time.time()
                    record.metadata["terminal_preserved_account_id"] = command.account_id
                    record.metadata["terminal_preserved_deployment_id"] = command.deployment_id
                    record.metadata["terminal_pid"] = int(preserved_terminal_pids[0])
                else:
                    for key in (
                        "terminal_preserved",
                        "terminal_preserved_at",
                        "terminal_preserved_account_id",
                        "terminal_preserved_deployment_id",
                        "terminal_pid",
                    ):
                        record.metadata.pop(key, None)
            machine = self._machine(record)
            if bool(getattr(self._env, "kill_terminal_on_stop", False)):
                for key in (
                    "ipc_ready",
                    "resident_worker_owner",
                    "resident_worker_pid",
                    "resident_worker_heartbeat_at",
                    "last_ipc_healthcheck_at",
                    "runtime_owner_token_present",
                ):
                    record.metadata.pop(key, None)
                target_state = SlotState.READY
            elif (
                bool(getattr(self._env, "require_resident_worker_for_start", True))
                and bool(record.metadata.get("resident_worker_owner", False))
                and bool(record.metadata.get("ipc_ready", False))
            ):
                target_state = SlotState.WARM_IDLE
            else:
                target_state = (
                    SlotState.IPC_READY
                    if bool(getattr(self._env, "require_ipc_ready_for_start", True))
                    and bool(record.metadata.get("ipc_ready", False))
                    else SlotState.READY
                )
            stop_reason = "stop_bot_completed" if stopped else ("stop_bot_local_runtime_gone" if local_release else "stop_bot_noop")
            machine.transition(target_state, reason=stop_reason)
            self._risk_guards.pop(record.slot_id, None)
        self._publish_event(
            RunnerEvent(
                event_type=EventType.BOT_STOPPED,
                trace_id=command.trace_id,
                command_id=command.command_id,
                account_id=command.account_id,
                deployment_id=command.deployment_id,
                runner_id=self._runner_id,
                slot_id=slot_contract_id(record.slot_id),
                command_type=command.command_type.value,
                state=slot_control_plane_state(record.state),
                payload={
                    "stopped": stopped,
                    "local_release": local_release,
                    "keep_sticky": keep_sticky,
                    "terminal_preserved": bool(preserved_terminal_pids),
                    "terminal_path": preserved_terminal_path if preserved_terminal_pids else "",
                    "terminal_pids": preserved_terminal_pids,
                },
            )
        )
        return SlotCommandResult(record=record.clone(), message="bot_stopped")

    def update_bot_config(self, command: RunnerCommand) -> dict[str, Any]:
        with self._lock:
            record = self._find_active_for_account(
                command.account_id,
                include_warm_bound=True,
                hydrate_from_active_job=True,
                deployment_id=command.deployment_id,
            )
            if record is None:
                raise RuntimeError("slot_not_active")
            if command.slot_id and slot_storage_id(command.slot_id) != slot_storage_id(record.slot_id):
                raise RuntimeError("active_finder_slot_mismatch")

        result = self._runtime_launcher.update_bot_config(command, record)
        with self._lock:
            record.metadata["runtime_config_updated_at"] = time.time()
            record.metadata["runtime_config_update_command_id"] = command.command_id
            record.metadata["runtime_config_update_deployment_id"] = command.deployment_id
            record.metadata["runtime_config_update_fields"] = dict(result.get("fields_updated") or {})
            self._state_store.save(record)

        self._runtime_log(
            record,
            status="BOT_CONFIG_UPDATED",
            reason="hot_update_applied",
            message="Runtime bot config updated without stopping worker or MT5.",
            payload=result,
        )
        return result

    def route_execution_command(self, command: RunnerCommand, request: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            record = self._find_active_for_account(command.account_id, deployment_id=command.deployment_id)
            if record is None or record.state != SlotState.ACTIVE:
                raise RuntimeError("slot_not_active")
            if command.slot_id and slot_storage_id(command.slot_id) != slot_storage_id(record.slot_id):
                raise RuntimeError("active_finder_slot_mismatch")
            guard = self._risk_guard_for_record(record, command.risk_policy)
        raw_request = dict(request or {})
        inner_request = raw_request.get("request")
        enriched_request = dict(inner_request) if isinstance(inner_request, dict) else raw_request
        if isinstance(inner_request, dict):
            for key in (
                "command_type",
                "account_id",
                "deployment_id",
                "trace_id",
                "command_id",
                "slot_id",
                "idempotency_key",
                "allowed_symbols",
                "symbols_allowed",
                "max_volume",
                "max_lot",
                "require_sl_tp",
            ):
                if key in raw_request and key not in enriched_request:
                    enriched_request[key] = raw_request[key]
        enriched_request.setdefault("trace_id", command.trace_id)
        enriched_request.setdefault("command_id", command.command_id)
        enriched_request.setdefault("command_type", command.command_type.value)
        enriched_request.setdefault("account_id", command.account_id)
        enriched_request.setdefault("deployment_id", command.deployment_id)
        enriched_request.setdefault("slot_id", record.slot_id)
        enriched_request.setdefault("idempotency_key", command.command_id)
        active_job = {}
        try:
            active_job = self._runtime_launcher.load_active_job(command.account_id)
        except Exception:
            active_job = {}
        runtime_owner_token = str(active_job.get("runtime_owner_token") or "").strip()
        try:
            runtime_generation = int(active_job.get("runtime_generation") or 0)
        except Exception:
            runtime_generation = 0
        enriched_request.setdefault("runtime_owner_token", runtime_owner_token)
        enriched_request.setdefault("runtime_generation", runtime_generation)
        decision = guard.validate_command(
            command.command_type.value,
            basket_count=int(enriched_request.get("basket_count") or 0),
            idempotency_key=str(enriched_request.get("idempotency_key") or ""),
        )
        if not decision.allowed:
            raise RuntimeError(decision.reason)
        session = MT5SlotSession(
            slot_id=record.slot_id,
            terminal_path=record.terminal_path,
            worker_pid=record.worker_pid,
            account_id=record.account_id,
            deployment_id=record.deployment_id,
            binding_snapshot=record.binding.to_dict() if record.binding else {},
            runtime_owner_token=runtime_owner_token,
            runtime_generation=runtime_generation,
        )
        publish_event_type = True
        if command.command_type == CommandType.PLACE_ORDER:
            result = self._execution_adapter.place_order(session, enriched_request)
            event_type = EventType.ORDER_SENT if result.accepted else EventType.ORDER_REJECTED
        elif command.command_type == CommandType.CLOSE_ORDER:
            result = self._execution_adapter.close_order(session, enriched_request)
            event_type = EventType.ORDER_FILLED if result.accepted else EventType.ORDER_REJECTED
        elif command.command_type == CommandType.CANCEL_ORDER:
            result = self._execution_adapter.cancel_order(session, enriched_request)
            event_type = EventType.ORDER_SENT if result.accepted else EventType.ORDER_REJECTED
        elif command.command_type in {CommandType.CANCEL_ALL_PENDING_BY_MAGIC, CommandType.CANCEL_PENDING_BY_SYMBOL_ACCOUNT}:
            result = self._execution_adapter.cancel_pending_orders(session, enriched_request)
            event_type = EventType.ORDER_SENT if result.accepted else EventType.ORDER_REJECTED
        else:
            if self._state_sync is not None:
                result = self._state_sync.sync_once(
                    session,
                    trace_id=command.trace_id,
                    command_id=command.command_id,
                    command_type=command.command_type.value,
                    force=True,
                )
                publish_event_type = False
            else:
                result = self._execution_adapter.sync_state(session)
            event_type = EventType.POSITION_UPDATED
        response_payload = dict(result.payload if hasattr(result, "payload") and isinstance(result.payload, dict) else {})
        response_payload.setdefault("slot_id", slot_contract_id(record.slot_id))
        response_payload.setdefault("runner_state", record.state.value)
        response_payload.setdefault("control_plane_state", slot_control_plane_state(record.state))
        response_payload.setdefault("runtime_generation", runtime_generation)
        response_payload.setdefault("runtime_owner_token_present", bool(runtime_owner_token))
        if hasattr(result, "accepted"):
            accepted = bool(result.accepted)
            response_payload.setdefault("accepted", accepted)
            reason_text = str(getattr(result, "reason", "") or "").strip()
            if reason_text:
                response_payload.setdefault("reason", reason_text)
            if not accepted:
                response_payload.setdefault("reason", reason_text or "execution_rejected")
                response_payload.setdefault("error_code", reason_text or "execution_rejected")
        if publish_event_type:
            self._publisher.publish(
                RunnerEvent(
                    event_type=event_type,
                    trace_id=command.trace_id,
                    command_id=command.command_id,
                    account_id=command.account_id,
                    deployment_id=command.deployment_id,
                    runner_id=self._runner_id,
                    slot_id=slot_contract_id(record.slot_id),
                    command_type=command.command_type.value,
                    state=slot_control_plane_state(record.state),
                    payload=response_payload if response_payload else (result.payload if hasattr(result, "payload") else result),
                    reason=result.reason if hasattr(result, "reason") else "",
                )
            )
        return response_payload if response_payload else (result.payload if hasattr(result, "payload") else result)

    def reconcile_slots(self) -> list[SlotRuntimeRecord]:
        degraded: list[SlotRuntimeRecord] = []
        with self._lock:
            for record in self._candidate_slots():
                if record.state not in {SlotState.PREPARING, SlotState.ACTIVE, SlotState.DEGRADED}:
                    continue
                pid = record.worker_pid
                if not pid and record.state == SlotState.PREPARING:
                    continue
                adapter_pid = int(record.metadata.get("adapter_pid") or 0)
                worker_alive = bool(pid and self._process_manager.is_process_running(pid))
                adapter_alive = bool(adapter_pid and self._process_manager.is_process_running(adapter_pid))
                terminal_pids = terminal_pids_for_path(record.terminal_path) if record.terminal_path else []
                if len(terminal_pids) > 1:
                    reason = "duplicate_slot_terminal"
                    record.metadata["duplicate_terminal_pids"] = terminal_pids
                else:
                    record.metadata.pop("duplicate_terminal_pids", None)
                    if worker_alive and adapter_pid and not adapter_alive:
                        reason = "adapter_missing"
                    elif worker_alive and (not adapter_pid or adapter_alive):
                        continue
                    else:
                        reason = "worker_missing"
                if reason == "worker_missing" and self._is_login_slot_record(record):
                    self._release_login_slot_record(
                        record,
                        reason="login_slot_worker_missing_released",
                        cleanup_runtime=True,
                    )
                    continue
                machine = self._machine(record)
                if record.state == SlotState.DEGRADED:
                    machine.transition(
                        SlotState.BROKEN,
                        reason=f"{reason}_persisted",
                        failure_category=SlotFailureCategory.PROCESS,
                    )
                else:
                    record.metadata["degraded_at"] = time.time()
                    machine.transition(
                        SlotState.DEGRADED,
                        reason=reason,
                        failure_category=SlotFailureCategory.PROCESS,
                    )
                    degraded.append(record.clone())
        return degraded

    def rebuild_broken_slots(self) -> list[SlotRuntimeRecord]:
        rebuilt: list[SlotRuntimeRecord] = []
        with self._lock:
            for record in self._candidate_slots():
                if record.state != SlotState.BROKEN:
                    continue
                if record.binding and record.failure_category == SlotFailureCategory.MT5:
                    continue
                if self._state_sync is not None:
                    self._state_sync.unwatch_slot(record.slot_id)
                self._risk_guards.pop(record.slot_id, None)
                machine = self._machine(record)
                machine.transition(SlotState.REBUILDING, reason="auto_rebuild")
                self._runtime_launcher.cleanup_slot(record)
                login_slot_record = self._is_login_slot_record(record)
                record.clear_binding(keep_sticky=not login_slot_record)
                if login_slot_record:
                    self._clear_login_slot_metadata(record)
                record.metadata.pop("adapter_pid", None)
                machine = self._machine(record)
                machine.transition(SlotState.READY, reason="rebuild_complete")
                rebuilt.append(record.clone())
        return rebuilt

    def recover_mt5_failures(self) -> list[SlotRuntimeRecord]:
        auto_recovery_enabled = bool(getattr(self._env, "mt5_auto_recovery_enabled", True))
        recovered: list[SlotRuntimeRecord] = []
        now = time.time()
        max_recovery_attempts = max(1, int(getattr(self._env, "mt5_recovery_max_attempts", 3) or 3))
        with self._lock:
            for record in self._candidate_slots():
                if not record.binding:
                    continue
                if record.state not in {
                    SlotState.PREPARING,
                    SlotState.READY,
                    SlotState.ACTIVE,
                    SlotState.DEGRADED,
                    SlotState.BROKEN,
                    SlotState.REBUILDING,
                }:
                    continue
                if record.failure_category == SlotFailureCategory.COMMAND and record.state in {
                    SlotState.PREPARING,
                    SlotState.BROKEN,
                }:
                    continue
                if record.state in {SlotState.PREPARING, SlotState.REBUILDING} and bool(
                    record.metadata.get("interactive_handoff_pending")
                ):
                    try:
                        deadline_at = float(record.metadata.get("interactive_handoff_deadline_at") or 0.0)
                    except Exception:
                        deadline_at = 0.0
                    if deadline_at <= 0.0 or now < deadline_at:
                        continue
                report = self._mt5_liveness.inspect_record(record)
                record.metadata["mt5_liveness"] = report.to_debug_dict()
                self._state_store.save(record)
                self._enforce_slot_process_pair_guard(record, report, now=now)

                stale_recovered = self._recover_stale_inactive_execution_record(record, report, now=now)
                if stale_recovered is not None:
                    recovered.append(stale_recovered)
                    continue

                stopped_reason = self._backend_desired_state_not_running_reason(record) if (
                    record.state in {SlotState.BROKEN, SlotState.REBUILDING, SlotState.DEGRADED}
                    and report.state == MT5LivenessState.BROKEN
                ) else ""
                if stopped_reason and self._release_stopped_recovery_slot(
                    record,
                    result=None,
                    report=report,
                    reason=stopped_reason,
                ):
                    recovered.append(record.clone())
                    continue

                if report.state == MT5LivenessState.HEALTHY:
                    record.metadata["mt5_recovery_status"] = "healthy"
                    record.metadata["mt5_recovery_attempts"] = 0
                    record.metadata["mt5_recovery_retry_after"] = 0.0
                    record.metadata["mt5_last_healthy_at"] = now
                    record.metadata["last_mt5_recovery_error"] = ""
                    if report.worker_pid:
                        record.worker_pid = int(report.worker_pid)
                    if report.terminal_path:
                        record.terminal_path = report.terminal_path
                    self._clear_interactive_handoff_metadata(record)
                    if record.binding and record.state in {SlotState.DEGRADED, SlotState.BROKEN, SlotState.REBUILDING, SlotState.PREPARING, SlotState.READY}:
                        machine = self._machine(record)
                        if record.state == SlotState.BROKEN:
                            machine.transition(SlotState.REBUILDING, reason="mt5_liveness_recovered_from_broken")
                        if record.state in {SlotState.REBUILDING, SlotState.PREPARING}:
                            machine.transition(SlotState.READY, reason="mt5_liveness_restored_ready")
                        if record.state in {SlotState.READY, SlotState.DEGRADED}:
                            machine.transition(SlotState.ACTIVE, reason="mt5_liveness_restored")
                    elif not record.binding and record.state == SlotState.DEGRADED:
                        machine = self._machine(record)
                        machine.transition(SlotState.READY, reason="mt5_liveness_restored")
                    self._state_store.save(record)
                    continue

                if not report.should_recycle:
                    record.metadata["mt5_recovery_status"] = "degraded"
                    record.metadata["last_mt5_recovery_reason"] = report.reason
                    self._state_store.save(record)
                    if report.state == MT5LivenessState.DEGRADED and record.state == SlotState.ACTIVE:
                        machine = self._machine(record)
                        machine.transition(
                            SlotState.DEGRADED,
                            reason=report.reason,
                            failure_category=SlotFailureCategory.MT5,
                            metadata={"mt5_liveness": report.to_debug_dict()},
                        )
                    continue

                if not auto_recovery_enabled:
                    self._defer_mt5_recovery_to_backend(record, report, now=now)
                    continue

                retry_after = float(record.metadata.get("mt5_recovery_retry_after") or 0.0)
                if retry_after > now:
                    continue

                attempts = int(record.metadata.get("mt5_recovery_attempts") or 0)
                if attempts >= max_recovery_attempts:
                    if record.state != SlotState.BROKEN:
                        machine = self._machine(record)
                        machine.transition(
                            SlotState.BROKEN,
                            reason="mt5_recovery_budget_exhausted",
                            failure_category=SlotFailureCategory.MT5,
                            metadata={"mt5_liveness": report.to_debug_dict()},
                        )
                    record.metadata["mt5_recovery_status"] = "failed"
                    record.metadata["mt5_recovery_retry_after"] = 0.0
                    record.metadata["last_mt5_recovery_reason"] = report.reason
                    record.metadata["last_mt5_recovery_error"] = "recovery_budget_exhausted"
                    record.metadata["mt5_recovery_last_failed_at"] = now
                    self._state_store.save(record)
                    self._runtime_log(
                        record,
                        status="mt5_recovery_budget_exhausted",
                        reason=report.reason,
                        message="MT5 auto recovery budget exhausted",
                        payload={
                            "report": report.to_debug_dict(),
                            "attempts": attempts,
                            "max_attempts": max_recovery_attempts,
                        },
                    )
                    continue

                if self._state_sync is not None:
                    self._state_sync.unwatch_slot(record.slot_id)

                if record.state != SlotState.BROKEN:
                    machine = self._machine(record)
                    machine.transition(
                        SlotState.BROKEN,
                        reason=report.reason,
                        failure_category=SlotFailureCategory.MT5,
                        metadata={"mt5_liveness": report.to_debug_dict()},
                    )

                record.metadata["mt5_recovery_status"] = "recovering"
                record.metadata["mt5_recovery_attempts"] = int(record.metadata.get("mt5_recovery_attempts") or 0) + 1
                record.metadata["mt5_recovery_last_attempt_at"] = now
                record.metadata["mt5_recovery_retry_after"] = now + float(getattr(self._env, "mt5_recovery_cooldown_sec", 15.0))
                record.metadata["last_mt5_recovery_reason"] = report.reason
                self._state_store.save(record)
                result = self._mt5_recovery.recover_record(record.clone(), report)
                if result.handoff_pending:
                    record.metadata["mt5_recovery_status"] = "handoff_pending"
                    record.metadata["interactive_handoff_pending"] = True
                    record.metadata["interactive_handoff_requested_at"] = time.time()
                    record.metadata["interactive_handoff_deadline_at"] = self._interactive_handoff_deadline(
                        request_type="recover_mt5_slot"
                    )
                    record.metadata["interactive_handoff_target_session_id"] = result.target_session_id
                    record.metadata["last_mt5_recovery_error"] = ""
                    machine = self._machine(record)
                    machine.transition(SlotState.REBUILDING, reason="mt5_auto_recovery_interactive_handoff")
                    self._runtime_log(
                        record,
                        status="mt5_recovery_interactive_handoff_pending",
                        reason=report.reason,
                        message="MT5 auto recovery queued for interactive session",
                        payload={
                            "report": report.to_debug_dict(),
                            "plan": result.plan.to_dict(),
                            "target_session_id": result.target_session_id,
                        },
                    )
                    continue
                if not result.recovered:
                    if self._release_stopped_recovery_slot(record, result=result, report=report):
                        recovered.append(record.clone())
                        continue
                    record.metadata["mt5_recovery_status"] = "failed"
                    record.metadata["mt5_recovery_last_failed_at"] = time.time()
                    record.metadata["last_mt5_recovery_error"] = result.error or result.reason
                    self._state_store.save(record)
                    self._runtime_log(
                        record,
                        status="mt5_recovery_failed",
                        reason=result.reason or report.reason,
                        message="MT5 auto recovery failed",
                        payload={"report": report.to_debug_dict(), "plan": result.plan.to_dict()},
                    )
                    continue

                record.worker_pid = result.worker_pid
                if result.adapter_pid:
                    record.metadata["adapter_pid"] = result.adapter_pid
                machine = self._machine(record)
                machine.transition(SlotState.REBUILDING, reason="mt5_auto_recovery_started")
                try:
                    recovered.append(
                        self._activate_recovered_slot(
                            record=record,
                            launch=result,
                            reason=report.reason,
                            plan_payload={"report": report.to_debug_dict(), "plan": result.plan.to_dict()},
                        )
                    )
                except Exception as exc:
                    record.metadata["mt5_recovery_status"] = "failed"
                    record.metadata["mt5_recovery_last_failed_at"] = time.time()
                    record.metadata["last_mt5_recovery_error"] = str(exc) or "recovery_activation_failed"
                    record.metadata["last_mt5_recovery_reason"] = report.reason
                    machine = self._machine(record)
                    if record.state != SlotState.BROKEN:
                        machine.transition(
                            SlotState.BROKEN,
                            reason="mt5_auto_recovery_activation_failed",
                            error=str(exc),
                            failure_category=SlotFailureCategory.MT5,
                            metadata={"mt5_liveness": report.to_debug_dict()},
                        )
                    else:
                        self._state_store.save(record)
                    self._runtime_log(
                        record=record,
                        status="mt5_recovery_activation_failed",
                        reason=report.reason,
                        message="MT5 auto recovery started but the recovered runtime did not become healthy",
                        payload={"report": report.to_debug_dict(), "plan": result.plan.to_dict(), "error": str(exc)},
                    )
                    continue
        return recovered

    def _defer_mt5_recovery_to_backend(
        self,
        record: SlotRuntimeRecord,
        report: MT5LivenessReport,
        *,
        now: float,
    ) -> None:
        report_payload = report.to_debug_dict()
        if self._state_sync is not None:
            self._state_sync.unwatch_slot(record.slot_id)

        previous_signature = str(record.metadata.get("mt5_recovery_backend_deferred_signature") or "")
        signature = f"{record.state.value if hasattr(record.state, 'value') else record.state}:{report.reason}:{report.recycle.scope}"
        should_log = previous_signature != signature

        record.metadata["mt5_recovery_status"] = "backend_controlled"
        record.metadata["mt5_recovery_backend_required_at"] = now
        record.metadata["mt5_recovery_backend_required_reason"] = report.reason
        record.metadata["mt5_recovery_backend_deferred_signature"] = signature
        record.metadata["mt5_recovery_retry_after"] = 0.0
        record.metadata["last_mt5_recovery_reason"] = report.reason
        record.metadata["last_mt5_recovery_error"] = "auto_recovery_disabled"

        if record.state != SlotState.BROKEN:
            machine = self._machine(record)
            machine.transition(
                SlotState.BROKEN,
                reason=report.reason,
                failure_category=SlotFailureCategory.MT5,
                metadata={"mt5_liveness": report_payload},
            )
            should_log = True
        else:
            record.metadata["mt5_liveness"] = report_payload
            self._state_store.save(record)

        if should_log:
            self._runtime_log(
                record,
                status="mt5_recovery_deferred_to_backend",
                reason=report.reason,
                message="MT5 liveness failure detected; backend must issue a restart command.",
                payload={
                    "auto_recovery_enabled": False,
                    "backend_restart_required": True,
                    "report": report_payload,
                },
            )

    def _release_stopped_recovery_slot(
        self,
        record: SlotRuntimeRecord,
        *,
        result,
        report: MT5LivenessReport,
        reason: str = "",
    ) -> bool:
        reason = str(reason or getattr(result, "reason", "") or "").strip()
        if not reason.startswith("backend_desired_state_not_running:"):
            return False
        payload = {"report": report.to_debug_dict()}
        plan = getattr(result, "plan", None)
        if plan is not None:
            payload["plan"] = plan.to_dict()
        self._runtime_log(
            record,
            status="mt5_recovery_stopped_by_backend_desired_state",
            reason=reason,
            message="MT5 recovery stopped because backend desired state is no longer running",
            payload=payload,
        )
        if self._state_sync is not None:
            self._state_sync.unwatch_slot(record.slot_id)
        self._risk_guards.pop(record.slot_id, None)
        self._runtime_launcher.cleanup_slot(record, clear_runtime_snapshot=True)
        machine = self._machine(record)
        if record.state != SlotState.REBUILDING:
            machine.transition(
                SlotState.REBUILDING,
                reason="mt5_recovery_stopped_by_backend_desired_state",
                metadata={"mt5_liveness": report.to_debug_dict()},
            )
        record.clear_binding(keep_sticky=True)
        record.metadata["mt5_recovery_status"] = "stopped_by_backend"
        record.metadata["mt5_recovery_stopped_reason"] = reason
        record.metadata["mt5_recovery_stopped_at"] = time.time()
        machine = self._machine(record)
        machine.transition(SlotState.READY, reason="mt5_recovery_stopped_by_backend_desired_state")
        return True

    def _backend_desired_state_not_running_reason(self, record: SlotRuntimeRecord) -> str:
        client = self._backend_client
        if client is None or not bool(getattr(client, "enabled", False)):
            return ""
        deployment_id = str(record.deployment_id or "").strip()
        if not deployment_id:
            return ""
        try:
            package = client.fetch_deployment_package(deployment_id)
        except Exception:
            return ""
        if isinstance(package.get("data"), dict):
            package = {**package["data"], **package}
        deployment = dict(package.get("deployment") or {})
        states = [
            str(deployment.get(key) or package.get(key) or "").strip().lower()
            for key in ("desired_state", "state", "status", "runtime_status")
        ]
        if "running" in states:
            return ""
        observed = ",".join(state for state in states if state) or "missing"
        return f"backend_desired_state_not_running:{observed}"
