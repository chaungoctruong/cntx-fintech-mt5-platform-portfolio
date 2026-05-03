from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from runner.app.interactive_mt5_handoff import load_launch_response, write_launch_request
from runner.app.shared.runner_paths import canonical_broker_name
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
from runner.monitoring.mt5_liveness import MT5LivenessState, MT5TerminalLivenessWatchdog
from runner.services.mt5_recovery_coordinator import MT5RecoveryCoordinator


@dataclass(slots=True)
class SlotCommandResult:
    record: SlotRuntimeRecord
    message: str = ""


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
        self._mt5_liveness = mt5_liveness or MT5TerminalLivenessWatchdog(self._env)
        self._mt5_recovery = mt5_recovery or MT5RecoveryCoordinator(
            self._env,
            process_manager=self._process_manager,
            runtime_launcher=self._runtime_launcher,
            execution_adapter=self._execution_adapter,
            publisher=self._publisher,
            state_sync=self._state_sync,
            log=self._log,
        )
        self._lock = threading.RLock()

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
            "verification_job_id": str(record.metadata.get("verification_job_id") or "").strip(),
            "verification_account_id": str(record.metadata.get("verification_account_id") or "").strip(),
            "verification_status": str(record.metadata.get("verification_status") or "").strip(),
            "verification_attempt": int(record.metadata.get("verification_attempt") or 0),
        }
        self._publisher.publish(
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
            self._publisher.publish(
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
            self._publisher.publish(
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
        threading.Thread(
            target=self._publish_state_change,
            args=(record, previous, reason),
            daemon=True,
            name=f"slot_state_change_publish_{record.slot_id}_{record.state.value}",
        ).start()

    def _machine(self, record: SlotRuntimeRecord) -> SlotStateMachine:
        return SlotStateMachine(record, persist=self._state_store.save, emit=self._publish_state_change)

    def metrics_snapshot(self) -> dict[str, Any]:
        from runner.monitoring.log_metrics import LogMetricsCollector

        self._refresh_records_from_store()
        records = self.list_records()
        observed_at = time.time()
        recent_recovery_window_sec = max(60.0, float(getattr(self._env, "mt5_recovery_cooldown_sec", 15.0)) * 4.0)
        counts = LogMetricsCollector().collect(records)
        counts["slot_inventory"] = [
            slot_inventory_entry(
                record,
                now=observed_at,
                recent_recovery_window_sec=recent_recovery_window_sec,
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
        if bool(getattr(self._env, "require_ipc_ready_for_start", True)) and int(counts["slots_start_eligible"]) <= 0:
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

    def _runtime_log(self, record: SlotRuntimeRecord, *, status: str, reason: str = "", message: str = "", payload: dict[str, Any] | None = None) -> None:
        self._publisher.publish(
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

    def _candidate_slots(self) -> list[SlotRuntimeRecord]:
        self._refresh_records_from_store()
        return [self._records[f"slot_{idx:02d}"] for idx in range(1, self._env.max_slots + 1)]

    def _find_active_for_account(self, account_id: str) -> SlotRuntimeRecord | None:
        for record in self._candidate_slots():
            if not record.binding:
                continue
            if record.binding.account_id != account_id:
                continue
            if record.state in {SlotState.PREPARING, SlotState.VERIFYING, SlotState.READY, SlotState.ACTIVE, SlotState.RUNNING, SlotState.DEGRADED, SlotState.STOPPING}:
                return record
        return None

    @staticmethod
    def _requested_broker(command: RunnerCommand | None) -> str:
        if command is None:
            return ""
        broker_metadata = dict(command.broker_metadata or {})
        raw_broker = str(
            command.account.broker
            or broker_metadata.get("broker")
            or broker_metadata.get("broker_name")
            or ""
        ).strip()
        raw_server = str(
            command.server
            or broker_metadata.get("server")
            or broker_metadata.get("mt5_server")
            or ""
        ).strip()
        return canonical_broker_name(broker=raw_broker, server=raw_server)

    @staticmethod
    def _slot_broker(record: SlotRuntimeRecord) -> str:
        raw_broker = str(record.metadata.get("broker") or "").strip()
        raw_server = str(record.metadata.get("server") or "").strip()
        return canonical_broker_name(broker=raw_broker, server=raw_server)

    def _ipc_ready_status(self, record: SlotRuntimeRecord, command: RunnerCommand | None = None) -> tuple[bool, str]:
        if not bool(getattr(self._env, "require_ipc_ready_for_start", True)):
            return True, ""
        # Scale safety boundary:
        # START_BOT must never allocate a user to a clean/unowned MT5 terminal.
        # The only acceptable runtime path is resident-worker-owned readiness:
        # 1 account -> 1 slot -> 1 terminal64.exe -> 1 worker owns MT5.
        # Account verification is only DB/control-plane credential evidence;
        # it is not proof that this runtime terminal is holding a user session.
        # START_BOT must login through the selected slot worker and then prove
        # terminal_info/account_info on that exact slot before user runtime.
        # If IPC still fails (-10003/-10005), the worker marks the slot
        # DEGRADED/REJECTED and this guard keeps it out of the user pool.
        if record.state in {SlotState.DEGRADED, SlotState.BROKEN, SlotState.REJECTED, SlotState.REBUILDING}:
            return False, "slot_degraded" if record.state == SlotState.DEGRADED else f"slot_unavailable_state:{record.state.value}"
        if record.state not in {SlotState.IPC_READY, SlotState.WARM_IDLE, SlotState.READY, SlotState.STOPPED, SlotState.PREPARING}:
            return False, "slot_not_ipc_ready"
        if not bool(record.metadata.get("ipc_ready", False)):
            return False, "slot_not_ipc_ready"
        if bool(getattr(self._env, "require_resident_worker_for_start", True)):
            if not bool(record.metadata.get("resident_worker_owner", False)):
                return False, "slot_resident_worker_missing"
            resident_pid = int(record.metadata.get("resident_worker_pid") or 0)
            if resident_pid <= 0:
                return False, "slot_resident_worker_missing"
            freshness_sec = float(getattr(self._env, "resident_worker_freshness_sec", 0.0) or 0.0)
            if freshness_sec > 0.0:
                try:
                    resident_heartbeat = float(record.metadata.get("resident_worker_heartbeat_at") or 0.0)
                except Exception:
                    resident_heartbeat = 0.0
                if resident_heartbeat <= 0.0 or (time.time() - resident_heartbeat) > freshness_sec:
                    return False, "slot_resident_worker_stale"
        requested_broker = self._requested_broker(command).lower()
        slot_broker = self._slot_broker(record).strip().lower()
        if requested_broker and slot_broker and requested_broker != slot_broker:
            return False, "slot_broker_mismatch"
        requested_server = str(command.server or "").strip().lower() if command is not None else ""
        slot_server = str(record.metadata.get("server") or "").strip().lower()
        if requested_server and slot_server and requested_server != slot_server:
            return False, "slot_broker_mismatch"
        freshness_sec = float(getattr(self._env, "ipc_ready_freshness_sec", 0.0) or 0.0)
        if freshness_sec > 0.0:
            try:
                last_health = float(record.metadata.get("last_ipc_healthcheck_at") or 0.0)
            except Exception:
                last_health = 0.0
            if last_health <= 0.0 or (time.time() - last_health) > freshness_sec:
                return False, "slot_ipc_ready_stale"
        return True, ""

    def _start_availability_reason(
        self,
        record: SlotRuntimeRecord,
        account_id: str,
        command: RunnerCommand | None = None,
    ) -> str:
        if record.state in {
            SlotState.BROKEN,
            SlotState.REJECTED,
            SlotState.REBUILDING,
            SlotState.PROVISIONING,
            SlotState.RESIDENT_STARTING,
            SlotState.TERMINAL_LAUNCHED,
            SlotState.IPC_CHECKING,
            SlotState.RESERVED,
            SlotState.PREPARING,
            SlotState.VERIFYING,
            SlotState.ACTIVE,
            SlotState.RUNNING,
            SlotState.STOPPING,
            SlotState.DEGRADED,
        }:
            return "slot_degraded" if record.state == SlotState.DEGRADED else f"slot_unavailable_state:{record.state.value}"
        if record.binding and record.account_id and record.account_id != account_id:
            return "slot_has_active_binding"
        if self._verification_slot_retry_after(record) > time.time():
            return "slot_verification_cooldown"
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
                "verification_gate_store_refresh_failed slot=%s source_path=%s err=%s",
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
            "verification_gate_store_refreshed slot=%s from_state=%s to_state=%s "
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

    def _log_verification_gate_reject(
        self,
        *,
        slot_id: str,
        requested_account_id: str,
        record: SlotRuntimeRecord,
        reason: str,
        source: str,
        gate: str = "SlotManager.can_run_verification",
    ) -> None:
        self._log.warning(
            "verification_gate_reject gate=%s slot=%s source=%s state=%s last_error=%s "
            "last_reason=%s updated_at=%s state_version=%s sticky_account_id=%s "
            "binding_account_id=%s requested_account_id=%s reason=%s source_path=%s",
            gate,
            slot_contract_id(slot_id),
            source,
            record.state.value,
            record.last_error,
            record.last_reason,
            float(record.updated_at or 0.0),
            int(record.state_version or 0),
            str(record.sticky_account_id or "").strip(),
            str(record.account_id or "").strip(),
            str(requested_account_id or "").strip(),
            str(reason or "").strip(),
            self._slot_state_source_path(slot_id),
        )

    def _select_slot(self, command: RunnerCommand) -> SlotRuntimeRecord:
        account_id = command.account_id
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
            if reusable is None:
                reusable = record
        if sticky is not None:
            return sticky
        if neutral is not None:
            return neutral
        if reusable is not None:
            return reusable
        if reject_reasons and bool(getattr(self._env, "require_ipc_ready_for_start", True)):
            priority = (
                "slot_not_ipc_ready",
                "slot_resident_worker_missing",
                "slot_resident_worker_stale",
                "slot_ipc_ready_stale",
                "slot_broker_mismatch",
                "slot_degraded",
            )
            for reason in priority:
                if reason in reject_reasons:
                    raise RuntimeError(reason)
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

    def _verification_slot_retry_after(self, record: SlotRuntimeRecord) -> float:
        try:
            return max(0.0, float(record.metadata.get("verification_retry_after") or 0.0))
        except Exception:
            return 0.0

    def _interactive_handoff_deadline(self, *, request_type: str = "") -> float:
        is_recovery = str(request_type or "").strip().lower() == "recover_mt5_slot"
        timeout_sec = max(
            30.0,
            float(getattr(self._env, "mt5_boot_timeout_sec", 30.0) or 30.0),
            float(getattr(self._env, "command_execution_timeout_sec", 30.0) or 30.0),
        )
        if is_recovery:
            timeout_sec = max(
                timeout_sec,
                float(getattr(self._env, "mt5_recovery_boot_timeout_sec", timeout_sec) or timeout_sec),
            )
        return time.time() + timeout_sec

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
        session = self._execution_adapter.start_or_attach(record, timeout_sec=self._env.mt5_boot_timeout_sec)
        binding = record.binding
        if binding is None:
            raise RuntimeError("slot_binding_missing")
        with self._lock:
            machine = self._machine(record)
            self._clear_interactive_handoff_metadata(record)
            machine.transition(SlotState.READY, reason="terminal_attached")
            machine.transition(SlotState.ACTIVE, reason="bot_runtime_started")
            self._risk_guards[record.slot_id] = LocalRiskGuard(risk_policy)
        if self._state_sync is not None:
            self._state_sync.watch_slot(session)
            self._state_sync.sync_once(
                session,
                trace_id=trace_id,
                command_id=command_id,
                command_type=command_type,
                force=True,
            )
        self._publisher.publish(
            RunnerEvent(
                event_type=EventType.BOT_STARTED,
                trace_id=trace_id,
                command_id=command_id,
                account_id=record.account_id,
                deployment_id=record.deployment_id,
                runner_id=self._runner_id,
                slot_id=slot_contract_id(record.slot_id),
                command_type=command_type,
                state=slot_control_plane_state(record.state),
                payload={
                    "terminal_path": launch.terminal_path,
                    "worker_pid": launch.worker_pid,
                    "adapter_pid": launch.adapter_pid,
                    "profile_class": binding.profile_class,
                    "runner_state": record.state.value,
                    "storage_slot_id": record.slot_id,
                    "attach_existing_terminal": bool(getattr(launch, "attach_existing_terminal", False)),
                },
            )
        )
        return SlotCommandResult(record=record.clone(), message="bot_started")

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

    def can_run_verification(self, slot_id: str, account_id: str = "") -> tuple[bool, str]:
        with self._lock:
            record, source = self._refresh_record_from_store(slot_id)
            if record.state in {SlotState.PREPARING, SlotState.VERIFYING, SlotState.ACTIVE, SlotState.STOPPING}:
                reason = f"slot_busy:{record.state.value.lower()}"
                self._log_verification_gate_reject(
                    slot_id=slot_id,
                    requested_account_id=account_id,
                    record=record,
                    reason=reason,
                    source=source,
                )
                return False, reason
            if record.state in {SlotState.DEGRADED, SlotState.BROKEN, SlotState.REBUILDING}:
                reason = f"slot_unhealthy:{record.state.value.lower()}"
                self._log_verification_gate_reject(
                    slot_id=slot_id,
                    requested_account_id=account_id,
                    record=record,
                    reason=reason,
                    source=source,
                )
                return False, reason
            if record.binding is not None:
                reason = "slot_has_active_binding"
                self._log_verification_gate_reject(
                    slot_id=slot_id,
                    requested_account_id=account_id,
                    record=record,
                    reason=reason,
                    source=source,
                )
                return False, reason
            requested_account_id = str(account_id or "").strip()
            sticky_account_id = str(record.sticky_account_id or "").strip()
            if sticky_account_id and sticky_account_id != requested_account_id:
                reason = "slot_reserved_for_sticky_account"
                self._log_verification_gate_reject(
                    slot_id=slot_id,
                    requested_account_id=requested_account_id,
                    record=record,
                    reason=reason,
                    source=source,
                )
                return False, reason
            retry_after = self._verification_slot_retry_after(record)
            if retry_after > time.time():
                reason = "slot_verification_cooldown"
                self._log_verification_gate_reject(
                    slot_id=slot_id,
                    requested_account_id=requested_account_id,
                    record=record,
                    reason=reason,
                    source=source,
                )
                return False, reason
            return True, "ok"

    def begin_verification(
        self,
        *,
        slot_id: str,
        account_id: str,
        trace_id: str = "",
        job_id: str = "",
        attempt: int = 0,
        terminal_path: str = "",
    ) -> SlotRuntimeRecord:
        publish_record: SlotRuntimeRecord | None = None
        publish_previous: SlotState | None = None
        publish_reason = ""
        with self._lock:
            record = self._record_for_slot(slot_id)
            verification_job_id = str(record.metadata.get("verification_job_id") or "").strip()
            if record.state == SlotState.VERIFYING and verification_job_id == str(job_id or "").strip():
                return record.clone()
            allowed, reason = self.can_run_verification(slot_id, account_id=account_id)
            if not allowed:
                raise RuntimeError(reason)
            if terminal_path:
                record.terminal_path = str(terminal_path).strip()
            publish_previous = record.state
            machine = SlotStateMachine(record, persist=self._state_store.save, emit=None)
            machine.transition(
                SlotState.VERIFYING,
                reason="verification_started",
                metadata={
                    "verification_job_id": str(job_id or "").strip(),
                    "verification_account_id": str(account_id or "").strip(),
                    "verification_trace_id": str(trace_id or "").strip(),
                    "verification_status": "running",
                    "verification_attempt": int(attempt or 0),
                    "verification_started_at": time.time(),
                },
            )
            publish_record = record.clone()
            publish_reason = "verification_started"
            result = record.clone()
        if publish_record is not None and publish_previous is not None:
            self._publish_state_change_async(publish_record, publish_previous, publish_reason)
        return result

    def finish_verification(
        self,
        *,
        slot_id: str,
        success: bool,
        reason: str = "",
        error: str = "",
        failure_category: str = "",
    ) -> SlotRuntimeRecord:
        publish_record: SlotRuntimeRecord | None = None
        publish_previous: SlotState | None = None
        publish_reason = ""
        with self._lock:
            record = self._record_for_slot(slot_id)
            failure_count = int(record.metadata.get("verification_failure_count") or 0)
            completed_at = time.time()
            failure_category_value = str(getattr(failure_category, "value", failure_category or "") or "")
            verification_meta = {
                "verification_job_id": "",
                "verification_account_id": "",
                "verification_trace_id": "",
                "verification_status": "verified" if success else "failed",
                "verification_attempt": int(record.metadata.get("verification_attempt") or 0),
                "verification_completed_at": completed_at,
            }
            machine = SlotStateMachine(record, persist=self._state_store.save, emit=None)

            def transition(new_state: SlotState, *, transition_reason: str, **fields: Any) -> None:
                nonlocal publish_record, publish_previous, publish_reason
                publish_previous = record.state
                machine.transition(new_state, reason=transition_reason, **fields)
                publish_record = record.clone()
                publish_reason = transition_reason

            if success:
                verification_meta["verification_failure_count"] = 0
                verification_meta["verification_retry_after"] = 0.0
                verification_meta["verification_last_failed_at"] = 0.0
                verification_meta["verification_quarantine_reason"] = ""
                transition(
                    SlotState.READY,
                    transition_reason=reason or "verification_succeeded",
                    metadata=verification_meta,
                )
                record.last_error = ""
                record.failure_category = ""
            elif failure_category_value == SlotFailureCategory.CREDENTIAL.value:
                verification_meta["verification_status"] = "credential_failed"
                verification_meta["verification_failure_count"] = failure_count
                verification_meta["verification_last_failed_at"] = completed_at
                verification_meta["verification_retry_after"] = 0.0
                verification_meta["verification_quarantine_reason"] = ""
                transition(
                    SlotState.READY,
                    transition_reason=reason or "verification_credential_failed",
                    metadata=verification_meta,
                )
                record.last_error = ""
                record.failure_category = ""
            else:
                failure_count += 1
                verification_meta["verification_failure_count"] = failure_count
                verification_meta["verification_last_failed_at"] = completed_at
                if failure_category_value == SlotFailureCategory.MT5.value:
                    verification_meta["verification_retry_after"] = completed_at + float(
                        getattr(self._env, "verification_slot_cooldown_sec", getattr(self._env, "slot_respawn_cooldown_sec", 120.0))
                    )
                    verification_meta["verification_quarantine_reason"] = "mt5_failure"
                else:
                    verification_meta["verification_retry_after"] = 0.0
                    verification_meta["verification_quarantine_reason"] = ""
                if failure_count >= 3 and failure_category_value == SlotFailureCategory.MT5.value:
                    transition(
                        SlotState.BROKEN,
                        transition_reason=reason or "verification_failed",
                        error=error,
                        failure_category=failure_category_value or SlotFailureCategory.MT5,
                        metadata=verification_meta,
                    )
                else:
                    transition(
                        SlotState.DEGRADED,
                        transition_reason=reason or "verification_failed",
                        error=error,
                        failure_category=failure_category_value or SlotFailureCategory.UNKNOWN,
                        metadata=verification_meta,
                    )
            record.worker_pid = None
            record.heartbeat_at = 0.0
            if not record.binding:
                record.terminal_path = ""
            result = record.clone()
        if publish_record is not None and publish_previous is not None:
            self._publish_state_change(publish_record, publish_previous, publish_reason)
        return result

    def recover_verification(
        self,
        *,
        slot_id: str,
        job_id: str = "",
        reason: str = "",
        error: str = "",
    ) -> SlotRuntimeRecord | None:
        with self._lock:
            record = self._record_for_slot(slot_id)
            if record.state != SlotState.VERIFYING:
                return None
            current_job_id = str(record.metadata.get("verification_job_id") or "").strip()
            requested_job_id = str(job_id or "").strip()
            recovery_reason = str(reason or "").strip() or "verification_recovered"
            recovery_error = str(error or "").strip()
            status = "abandoned"
            if requested_job_id and current_job_id and current_job_id != requested_job_id:
                status = "abandoned_mismatch"
                recovery_reason = recovery_reason or "verification_recovered_job_mismatch"
            verification_meta = {
                "verification_job_id": "",
                "verification_account_id": "",
                "verification_trace_id": "",
                "verification_status": status,
                "verification_attempt": int(record.metadata.get("verification_attempt") or 0),
                "verification_completed_at": time.time(),
                "verification_recovered_at": time.time(),
                "verification_recovered_reason": recovery_reason,
                "verification_retry_after": 0.0,
                "verification_last_failed_at": 0.0,
                "verification_quarantine_reason": "",
            }
            machine = self._machine(record)
            machine.transition(
                SlotState.READY,
                reason=recovery_reason,
                error=recovery_error,
                metadata=verification_meta,
            )
            record.worker_pid = None
            record.heartbeat_at = 0.0
            if not record.binding:
                record.terminal_path = ""
            return record.clone()

    def request_verification_recovery(
        self,
        *,
        slot_id: str,
        job_id: str = "",
        account_id: str = "",
        trace_id: str = "",
        reason: str = "",
        error: str = "",
    ) -> SlotRuntimeRecord | None:
        requested_at = time.time()
        with self._lock:
            record = self._record_for_slot(slot_id)
            if record.binding is not None:
                return None
            if record.state not in {SlotState.DEGRADED, SlotState.BROKEN, SlotState.READY, SlotState.STOPPED, SlotState.EMPTY}:
                return None
            recovery_reason = str(reason or "verification_slot_recovery_requested").strip()
            record.metadata.update(
                {
                    "warm_guard_recovery_status": "REQUESTED",
                    "warm_guard_recovery_requested_at": requested_at,
                    "warm_guard_recovery_reason": recovery_reason,
                    "warm_guard_recovery_job_id": str(job_id or "").strip(),
                    "warm_guard_recovery_trace_id": str(trace_id or "").strip(),
                }
            )
            record.updated_at = requested_at
            self._state_store.save(record)
            result = record.clone()

        try:
            write_launch_request(
                self._env,
                result.slot_id,
                request_type="recover_verification_slot",
                profile_id=str(account_id or job_id or result.slot_id),
                command_id=str(job_id or ""),
                trace_id=str(trace_id or ""),
                reason=recovery_reason,
                source="slot_manager.request_verification_recovery",
                relaunch_slot=True,
                attempts=2,
                stagger_sec=0.5,
                settle_sec=2.0,
                stable_sec=2.0,
                final_settle_sec=5.0,
                expires_at=requested_at + float(getattr(self._env, "verification_recovery_request_timeout_sec", 90.0)),
            )
        except Exception as exc:
            self._runtime_log(
                result,
                status="verification_recovery_request_failed",
                reason=str(exc),
                message="verification_recovery_request_failed",
                payload={"job_id": str(job_id or ""), "trace_id": str(trace_id or ""), "error": str(exc)},
            )
            return result

        self._runtime_log(
            result,
            status="verification_recovery_requested",
            reason=recovery_reason,
            message="verification_recovery_requested",
            payload={"job_id": str(job_id or ""), "trace_id": str(trace_id or ""), "error": str(error or "")},
        )
        return result

    def _scale_vps_decision(self, account_id: str = "") -> dict[str, Any]:
        return evaluate_scale_vps(
            records=self._candidate_slots(),
            runner_id=self._runner_id,
            max_slots=self._env.max_slots,
            soft_redirect_at=self._env.scale_vps_redirect_at,
            hard_limit=self._env.scale_vps_hard_limit,
            account_id=account_id,
        )

    def start_bot(self, command: RunnerCommand) -> SlotCommandResult:
        if command.command_type != CommandType.START_BOT:
            raise ValueError("start_bot only accepts START_BOT")
        if not runner_profile_supports(command.bot.profile_class.value if command.bot else "", self._runner_profile):
            raise RuntimeError("runner_profile_capacity_exceeded")

        with self._lock:
            existing = self._find_active_for_account(command.account_id)
            if existing is not None:
                if existing.deployment_id and existing.deployment_id != command.deployment_id:
                    raise RuntimeError("account_has_active_deployment")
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

            record = self._select_slot(command)
            previous_record = record.clone()
            binding = self._build_binding(command)
            terminal_path = self._execution_adapter.resolve_terminal_path(record.slot_id)
            try:
                record.set_binding(binding, terminal_path)
                record.metadata["resource_policy"] = resolve_runner_resource_policy(
                    self._runner_profile,
                    self._env.max_slots,
                ).to_dict()
                machine = self._machine(record)
                machine.transition(SlotState.PREPARING, reason="start_bot_requested")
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
                if launch.adapter_pid:
                    record.metadata["adapter_pid"] = launch.adapter_pid
                if launch.handoff_pending:
                    record.metadata.update(self._interactive_handoff_metadata(record))
                    record.metadata["interactive_handoff_deadline_at"] = self._interactive_handoff_deadline(
                        request_type="start_bot"
                    )
                    record.metadata["interactive_handoff_target_session_id"] = launch.target_session_id
                    record.metadata["interactive_handoff_error"] = ""
                self._state_store.save(record)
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
                return SlotCommandResult(record=record.clone(), message="interactive_handoff_pending")
            return self._activate_started_slot(
                record=record,
                launch=launch,
                trace_id=command.trace_id,
                command_id=command.command_id,
                command_type=command.command_type.value,
                risk_policy=command.risk_policy,
            )
        except Exception as exc:
            with self._lock:
                machine = self._machine(record)
                machine.transition(
                    SlotState.BROKEN,
                    reason="start_bot_failed",
                    error=str(exc),
                    failure_category=SlotFailureCategory.COMMAND,
                )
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
                pending_slot_ids.append(record.slot_id)

        for slot_id in pending_slot_ids:
            try:
                with self._lock:
                    record = self._record_for_slot(slot_id)
                    if record.state != expected_state or not record.binding:
                        continue
                    response = load_launch_response(self._env, slot_id)
                    deadline_at = float(record.metadata.get("interactive_handoff_deadline_at") or 0.0)
                    requested_at = float(record.metadata.get("interactive_handoff_requested_at") or 0.0)
                    try:
                        processed_at = float(response.get("processed_at") or 0.0)
                    except Exception:
                        processed_at = 0.0
                    response_is_current = bool(response) and (
                        requested_at <= 0.0 or processed_at >= requested_at
                    )
                    if not (response_is_current and bool(response.get("accepted")) and bool(response.get("ready"))):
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
                        if failure_category != SlotFailureCategory.MT5:
                            self._runtime_launcher.cleanup_slot(record)
                        continue

                launch = self._runtime_launcher.resume_interactive_start(record)
                with self._lock:
                    record = self._record_for_slot(slot_id)
                    if record.state != expected_state or not record.binding:
                        continue
                    record.worker_pid = launch.worker_pid
                    if launch.adapter_pid:
                        record.metadata["adapter_pid"] = launch.adapter_pid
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
                        self._runtime_launcher.cleanup_slot(record)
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
                    if failure_category != SlotFailureCategory.MT5:
                        self._runtime_launcher.cleanup_slot(record)
        return resumed

    def stop_bot(self, command: RunnerCommand, *, keep_sticky: bool = True) -> SlotCommandResult:
        with self._lock:
            record = self._find_active_for_account(command.account_id)
            if record is None:
                raise RuntimeError("account_not_active")
            machine = self._machine(record)
            machine.transition(SlotState.STOPPING, reason="stop_bot_requested")
        stopped = self._runtime_launcher.stop(record, keep_sticky=keep_sticky)
        if self._state_sync is not None:
            self._state_sync.unwatch_slot(record.slot_id)
        with self._lock:
            if stopped:
                record.clear_binding(keep_sticky=keep_sticky)
            machine = self._machine(record)
            if (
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
            machine.transition(target_state, reason="stop_bot_completed" if stopped else "stop_bot_noop")
            self._risk_guards.pop(record.slot_id, None)
        self._publisher.publish(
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
                payload={"stopped": stopped, "keep_sticky": keep_sticky},
            )
        )
        return SlotCommandResult(record=record.clone(), message="bot_stopped")

    def route_execution_command(self, command: RunnerCommand, request: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            record = self._find_active_for_account(command.account_id)
            if record is None or record.state != SlotState.ACTIVE:
                raise RuntimeError("slot_not_active")
            guard = self._risk_guards.setdefault(record.slot_id, LocalRiskGuard(command.risk_policy))
        decision = guard.validate_command(command.command_type.value, basket_count=int(request.get("basket_count") or 0))
        if not decision.allowed:
            raise RuntimeError(decision.reason)
        session = MT5SlotSession(
            slot_id=record.slot_id,
            terminal_path=record.terminal_path,
            worker_pid=record.worker_pid,
            account_id=record.account_id,
            deployment_id=record.deployment_id,
            binding_snapshot=record.binding.to_dict() if record.binding else {},
        )
        publish_event_type = True
        if command.command_type == CommandType.PLACE_ORDER:
            result = self._execution_adapter.place_order(session, request)
            event_type = EventType.ORDER_SENT if result.accepted else EventType.ORDER_REJECTED
        elif command.command_type == CommandType.MODIFY_ORDER:
            result = self._execution_adapter.modify_order(session, request)
            event_type = EventType.ORDER_SENT if result.accepted else EventType.ORDER_REJECTED
        elif command.command_type == CommandType.CLOSE_ORDER:
            result = self._execution_adapter.close_order(session, request)
            event_type = EventType.ORDER_FILLED if result.accepted else EventType.ORDER_REJECTED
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
        if hasattr(result, "accepted"):
            response_payload.setdefault("accepted", bool(result.accepted))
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
                if not pid:
                    continue
                adapter_pid = int(record.metadata.get("adapter_pid") or 0)
                worker_alive = bool(pid and self._process_manager.is_process_running(pid))
                adapter_alive = bool(adapter_pid and self._process_manager.is_process_running(adapter_pid))
                if worker_alive and (not adapter_pid or adapter_alive):
                    continue
                reason = "worker_missing"
                if worker_alive and adapter_pid and not adapter_alive:
                    reason = "adapter_missing"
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
                record.clear_binding(keep_sticky=True)
                record.metadata.pop("adapter_pid", None)
                machine = self._machine(record)
                machine.transition(SlotState.READY, reason="rebuild_complete")
                rebuilt.append(record.clone())
        return rebuilt

    def recover_mt5_failures(self) -> list[SlotRuntimeRecord]:
        if not bool(getattr(self._env, "mt5_auto_recovery_enabled", True)):
            return []
        recovered: list[SlotRuntimeRecord] = []
        now = time.time()
        max_recovery_attempts = max(1, int(getattr(self._env, "mt5_recovery_max_attempts", 3) or 3))
        with self._lock:
            for record in self._candidate_slots():
                if not record.binding:
                    continue
                if record.state not in {SlotState.PREPARING, SlotState.READY, SlotState.ACTIVE, SlotState.DEGRADED, SlotState.BROKEN}:
                    continue
                report = self._mt5_liveness.inspect_record(record)
                record.metadata["mt5_liveness"] = report.to_debug_dict()
                self._state_store.save(record)

                if report.state == MT5LivenessState.HEALTHY:
                    record.metadata["mt5_recovery_status"] = "healthy"
                    record.metadata["mt5_recovery_attempts"] = 0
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
                recovered.append(
                    self._activate_recovered_slot(
                        record=record,
                        launch=result,
                        reason=report.reason,
                        plan_payload={"report": report.to_debug_dict(), "plan": result.plan.to_dict()},
                    )
                )
        return recovered
