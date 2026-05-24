from __future__ import annotations

import hashlib
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from runner.app.mt5_recovery_probe import _guarded_terminal_dir
from runner.app.shared.execution_artifacts import clear_slot_execution_artifacts
from runner.models.slot_contract import slot_contract_id
from runner.models.slot_runtime import SlotRuntimeRecord
from runner.monitoring.mt5_liveness import MT5LivenessReport
from runner.mt5_adapter.base import MT5SlotSession
from runner.schemas.events import EventType, RunnerEvent
from runner.runtime_launcher.snapshot_store import peek_snapshot_metadata

_app = Path(__file__).resolve().parents[1] / "app"
if str(_app) not in sys.path:
    sys.path.insert(0, str(_app))

try:
    from worker.mt5_surgeon import kill_existing_terminal
except Exception:
    from runner.app.worker.mt5_surgeon import kill_existing_terminal


@dataclass(slots=True, frozen=True)
class MT5RecoveryStep:
    action: str
    details: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class MT5RecoveryPlan:
    plan_id: str
    runner_id: str
    slot_id: str
    storage_slot_id: str
    account_id: str
    deployment_id: str
    scope: str
    reason: str
    steps: list[MT5RecoveryStep] = field(default_factory=list)
    snapshot_metadata: dict[str, Any] = field(default_factory=dict)
    payload: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "plan_id": self.plan_id,
            "runner_id": self.runner_id,
            "slot_id": self.slot_id,
            "storage_slot_id": self.storage_slot_id,
            "account_id": self.account_id,
            "deployment_id": self.deployment_id,
            "scope": self.scope,
            "reason": self.reason,
            "steps": [{"action": step.action, "details": dict(step.details)} for step in self.steps],
            "snapshot_metadata": dict(self.snapshot_metadata),
            "payload": dict(self.payload),
        }


@dataclass(slots=True)
class MT5RecoveryResult:
    recovered: bool
    plan: MT5RecoveryPlan
    session: MT5SlotSession | None = None
    worker_pid: int | None = None
    adapter_pid: int | None = None
    handoff_pending: bool = False
    target_session_id: int | None = None
    reason: str = ""
    error: str = ""


class MT5RecoveryCoordinator:
    def __init__(
        self,
        env,
        *,
        process_manager,
        runtime_launcher,
        execution_adapter,
        publisher=None,
        state_sync=None,
        backend_client=None,
        log=None,
        sleeper=time.sleep,
    ) -> None:
        self._env = env
        self._process_manager = process_manager
        if runtime_launcher is None:
            from runner.runtime_launcher.launcher import RuntimeLauncher

            runtime_launcher = RuntimeLauncher(env, process_manager, log)
        self._runtime_launcher = runtime_launcher
        self._execution_adapter = execution_adapter
        self._publisher = publisher
        self._state_sync = state_sync
        self._backend_client = backend_client
        self._log = log
        self._sleep = sleeper

    def plan_recovery(self, record: SlotRuntimeRecord, liveness: MT5LivenessReport) -> MT5RecoveryPlan | None:
        if not liveness.should_recycle:
            return None
        active_job = self._runtime_launcher.load_active_job(record.account_id)
        snapshot_metadata = peek_snapshot_metadata(active_job) or {}
        scope = {
            "deployment": "full_stack",
            "terminal_adapter": "terminal_and_adapter",
            "terminal": "terminal_only",
            "adapter": "adapter_only",
            "worker": "worker_only",
        }.get(liveness.recycle.scope, "manual")
        fingerprint = "|".join(
            [
                str(record.runner_id or ""),
                str(record.slot_id or ""),
                str(record.account_id or ""),
                str(record.deployment_id or ""),
                str(scope or ""),
                str(liveness.reason or ""),
            ]
        )
        plan_id = hashlib.sha1(fingerprint.encode("utf-8")).hexdigest()[:16]
        steps: list[MT5RecoveryStep] = []
        if snapshot_metadata:
            steps.append(MT5RecoveryStep("capture_snapshot", {"snapshot_key": snapshot_metadata.get("snapshot_key", "")}))
        if liveness.recycle.recycle_adapter:
            steps.append(MT5RecoveryStep("stop_adapter"))
        if liveness.recycle.recycle_worker:
            steps.append(MT5RecoveryStep("stop_worker"))
        if liveness.recycle.recycle_terminal:
            steps.append(MT5RecoveryStep("stop_terminal"))
        steps.append(MT5RecoveryStep("clear_execution_bridge"))
        if liveness.recycle.recycle_terminal:
            steps.append(MT5RecoveryStep("start_terminal"))
        if liveness.recycle.recycle_adapter:
            steps.append(MT5RecoveryStep("start_adapter"))
        if liveness.recycle.recycle_worker:
            steps.append(MT5RecoveryStep("start_worker"))
        if snapshot_metadata:
            steps.append(MT5RecoveryStep("restore_snapshot", {"snapshot_key": snapshot_metadata.get("snapshot_key", "")}))
        steps.append(MT5RecoveryStep("sync_state"))
        return MT5RecoveryPlan(
            plan_id=plan_id,
            runner_id=record.runner_id,
            slot_id=slot_contract_id(record.slot_id),
            storage_slot_id=record.slot_id,
            account_id=record.account_id,
            deployment_id=record.deployment_id,
            scope=scope,
            reason=liveness.reason,
            steps=steps,
            snapshot_metadata=snapshot_metadata,
            payload={"recycle": liveness.recycle.to_dict(), "liveness": liveness.to_debug_dict()},
        )

    def recover_record(self, record: SlotRuntimeRecord, liveness: MT5LivenessReport) -> MT5RecoveryResult:
        plan = self.plan_recovery(record, liveness)
        if plan is None:
            return MT5RecoveryResult(recovered=False, plan=self._noop_plan(record, liveness), reason="recovery_not_required")

        active_job = self._runtime_launcher.load_active_job(record.account_id)
        if not active_job:
            return self._failed(plan, "active_job_missing")
        if not self._identity_matches(record, active_job):
            return self._failed(plan, "identity_mismatch")
        backend_block, backend_package = self._backend_recovery_context(active_job, plan)
        if backend_block:
            return self._blocked(record, plan, backend_block)
        self._refresh_recovery_credentials(active_job, backend_package, plan)
        non_recoverable = self._non_recoverable_active_job(active_job)
        if non_recoverable:
            return self._blocked(record, plan, non_recoverable)

        self._publish_runtime_log(record, plan, "recovery_started", message="MT5 recovery started")
        handoff_required, target_session_id = self._runtime_launcher.interactive_handoff_decision()
        handoff_required, target_session_id = self._recovery_handoff_decision(
            record,
            plan,
            handoff_required=handoff_required,
            target_session_id=target_session_id,
        )
        try:
            self._apply_pre_stop_updates(active_job, plan)
            self._stop_stack(record, active_job, plan, recycle_terminal=not handoff_required)
            self._clear_execution_bridge(record.slot_id)
            self._sleep(1.0)
            payload_updates = self._recovery_payload_updates(
                record,
                plan,
                target_session_id=target_session_id if handoff_required else None,
            )

            if handoff_required:
                launch = self._runtime_launcher.queue_interactive_handoff(
                    record,
                    profile_id=record.account_id,
                    payload={**active_job, **payload_updates},
                    request_type="recover_mt5_slot",
                    command_id=str(active_job.get("cmd_id") or active_job.get("command_id") or "").strip(),
                    trace_id=str(active_job.get("trace_id") or "").strip(),
                    reason=plan.reason or "mt5_auto_recovery",
                    source="mt5_recovery_coordinator.recover_record",
                    target_session_id=target_session_id,
                )
                self._publish_runtime_log(
                    record,
                    plan,
                    "recovery_interactive_handoff_pending",
                    message="MT5 recovery queued for interactive session",
                    payload={"target_session_id": target_session_id},
                )
                return MT5RecoveryResult(
                    recovered=False,
                    plan=plan,
                    handoff_pending=launch.handoff_pending,
                    target_session_id=launch.target_session_id,
                    reason="interactive_handoff_pending",
                )

            launch = self._runtime_launcher.restart_from_active_job(
                record,
                attached_terminal=False,
                payload_updates=payload_updates,
            )

            recovered_record = record.clone()
            recovered_record.worker_pid = int(launch.worker_pid or 0)
            if launch.adapter_pid:
                recovered_record.metadata["adapter_pid"] = launch.adapter_pid
            self._publish_runtime_log(
                recovered_record,
                plan,
                "recovery_completed",
                message="MT5 recovery completed",
                payload={"worker_pid": launch.worker_pid, "adapter_pid": launch.adapter_pid},
            )
            return MT5RecoveryResult(
                recovered=True,
                plan=plan,
                worker_pid=launch.worker_pid,
                adapter_pid=launch.adapter_pid,
                reason="recovered",
            )
        except Exception as exc:
            return self._failed(plan, "recovery_exception", error=str(exc))

    def _recovery_handoff_decision(
        self,
        record: SlotRuntimeRecord,
        plan: MT5RecoveryPlan,
        *,
        handoff_required: bool,
        target_session_id: int | None,
    ) -> tuple[bool, int | None]:
        if bool(getattr(self._env, "mt5_recovery_interactive_handoff_enabled", False)):
            return handoff_required, target_session_id
        plan.payload["interactive_handoff_bypassed"] = {
            "target_session_id": target_session_id,
            "reason": "recovery_direct_restart_preferred",
        }
        if self._log is not None:
            self._log.warning(
                "[MT5_RECOVERY] bypassing interactive handoff for direct service restart slot_id=%s account_id=%s deployment_id=%s target_session_id=%s",
                record.slot_id,
                record.account_id,
                record.deployment_id,
                target_session_id,
            )
        return False, None

    def _noop_plan(self, record: SlotRuntimeRecord, liveness: MT5LivenessReport) -> MT5RecoveryPlan:
        return MT5RecoveryPlan(
            plan_id="noop",
            runner_id=record.runner_id,
            slot_id=slot_contract_id(record.slot_id),
            storage_slot_id=record.slot_id,
            account_id=record.account_id,
            deployment_id=record.deployment_id,
            scope="none",
            reason=liveness.reason,
        )

    def _identity_matches(self, record: SlotRuntimeRecord, active_job: dict[str, Any]) -> bool:
        account_id = str(active_job.get("account_id") or active_job.get("profile_id") or "").strip()
        deployment_id = str(active_job.get("deployment_id") or "").strip()
        slot_id = str(active_job.get("slot_id") or "").strip()
        if account_id and account_id != record.account_id:
            return False
        if deployment_id and record.deployment_id and deployment_id != record.deployment_id:
            return False
        if slot_id and slot_id != record.slot_id:
            return False
        return True

    def _non_recoverable_active_job(self, active_job: dict[str, Any]) -> str:
        runtime_state = str(active_job.get("runtime_state") or "").strip().lower()
        last_failure = str(active_job.get("last_failure_reason") or "").strip().lower()
        credential_ref = active_job.get("credential_ref")
        has_credential_ref = isinstance(credential_ref, dict) and bool(credential_ref.get("path") or credential_ref.get("secret_id"))
        has_plaintext_password = bool(str(active_job.get("account_password") or active_job.get("password") or "").strip())
        credential_consumed = str(active_job.get("credential_ref_consumed") or "").strip().lower() in {
            "1",
            "true",
            "yes",
            "on",
        }
        if credential_consumed and not (has_credential_ref or has_plaintext_password):
            return "runtime_credentials_consumed"
        if last_failure in {
            "missing_runtime_credentials",
            "missing_gsalgo_postgres_dsn",
            "invalid_gsalgo_postgres_dsn",
            "unsafe_gsalgo_postgres_dsn_localhost",
            "direct_gsalgo_postgres_state_disabled",
            "missing_gsalgo_state_backend_url",
            "backend_state_unreachable",
        }:
            return last_failure
        if runtime_state.startswith("fatal_") and not bool(getattr(self._env, "mt5_recover_fatal_runtime_state", False)):
            return "fatal_runtime_state"
        return ""

    def _backend_recovery_context(self, active_job: dict[str, Any], plan: MT5RecoveryPlan) -> tuple[str, dict[str, Any]]:
        client = self._backend_client
        deployment_id = str(plan.deployment_id or active_job.get("deployment_id") or "").strip()
        if not deployment_id:
            return "backend_desired_state_missing_deployment", {}
        if client is None or not bool(getattr(client, "enabled", False)):
            return "backend_desired_state_unavailable", {}
        try:
            package = client.fetch_deployment_package(deployment_id)
        except Exception as exc:
            return f"backend_desired_state_fetch_failed:{type(exc).__name__}", {}
        if isinstance(package.get("data"), dict):
            package = {**package["data"], **package}
        deployment = dict(package.get("deployment") or {})
        states = [
            str(deployment.get(key) or package.get(key) or "").strip().lower()
            for key in ("desired_state", "state", "status", "runtime_status")
        ]
        if "running" in states:
            return "", dict(package)
        observed = ",".join(state for state in states if state) or "missing"
        return f"backend_desired_state_not_running:{observed}", dict(package)

    def _refresh_recovery_credentials(
        self,
        active_job: dict[str, Any],
        package: dict[str, Any],
        plan: MT5RecoveryPlan,
    ) -> None:
        if not package:
            return
        account = dict(package.get("account") or {})
        password = str(account.get("password") or package.get("password") or "").strip()
        if not password:
            return
        login = str(account.get("login") or package.get("login") or active_job.get("login") or "").strip()
        server = str(account.get("server") or package.get("server") or active_job.get("server") or "").strip()
        broker = str(account.get("broker") or package.get("broker") or active_job.get("broker") or "").strip()
        active_job.pop("credential_ref", None)
        active_job["account_password"] = password
        active_job["password_present"] = True
        active_job["account_password_present"] = True
        active_job["credential_ref_consumed"] = False
        active_job["recovery_credentials_refreshed_at"] = time.time()
        active_job["recovery_credentials_source"] = "backend_deployment_package"
        if login:
            active_job["login"] = login
            active_job["account_login"] = login
        if server:
            active_job["server"] = server
            active_job["account_server"] = server
        if broker:
            active_job["broker"] = broker
        if str(active_job.get("last_failure_reason") or "").strip() == "missing_runtime_credentials":
            active_job["last_failure_reason"] = ""
            active_job["last_failure_message"] = ""
        plan.payload["recovery_credentials_refreshed"] = True

    def _apply_pre_stop_updates(self, active_job: dict[str, Any], plan: MT5RecoveryPlan) -> None:
        profile_id = str(active_job.get("profile_id") or active_job.get("account_id") or "").strip()
        if not profile_id:
            return
        updated = dict(active_job)
        updated["recovery_plan_id"] = plan.plan_id
        updated["recovery_scope"] = plan.scope
        updated["recovery_reason"] = plan.reason
        updated["recovery_started_at"] = time.time()
        updated["runtime_state"] = "recovery_pending"
        self._runtime_launcher.save_active_job(profile_id, updated)

    def _recovery_payload_updates(
        self,
        record: SlotRuntimeRecord,
        plan: MT5RecoveryPlan,
        *,
        target_session_id: int | None,
    ) -> dict[str, Any]:
        updated: dict[str, Any] = {
            "profile_id": record.account_id,
            "account_id": record.account_id,
            "deployment_id": record.deployment_id,
            "slot_id": record.slot_id,
            "terminal_path": record.terminal_path,
            "recovery_plan_id": plan.plan_id,
            "recovery_scope": plan.scope,
            "recovery_reason": plan.reason,
            "recovery_restarted_at": time.time(),
        }
        if target_session_id is not None:
            updated["interactive_mt5_target_session_id"] = target_session_id
        return updated

    def _stop_stack(
        self,
        record: SlotRuntimeRecord,
        active_job: dict[str, Any],
        plan: MT5RecoveryPlan,
        *,
        recycle_terminal: bool = True,
    ) -> None:
        recycle = plan.payload.get("recycle") or {}
        adapter_pid = int(active_job.get("adapter_pid") or record.metadata.get("adapter_pid") or 0)
        if recycle.get("recycle_adapter") and adapter_pid > 0:
            try:
                self._process_manager.stop_pid(adapter_pid)
            except Exception:
                pass

        if recycle.get("recycle_worker"):
            try:
                self._process_manager.stop_by_profile(
                    record.account_id,
                    slot_id_override=record.slot_id,
                    pid_override=record.worker_pid,
                    clear_sticky=False,
                )
            except Exception:
                pass

        if recycle_terminal and recycle.get("recycle_terminal"):
            slot_dir = ""
            if record.terminal_path:
                try:
                    slot_dir = str(_guarded_terminal_dir(self._env, record.slot_id, record.terminal_path))
                except Exception:
                    slot_dir = ""
            if slot_dir:
                try:
                    kill_existing_terminal(slot_dir)
                except Exception:
                    pass

    def _clear_execution_bridge(self, slot_id: str) -> None:
        clear_slot_execution_artifacts(self._env, slot_id)

    def _publish_runtime_log(
        self,
        record: SlotRuntimeRecord,
        plan: MT5RecoveryPlan,
        status: str,
        *,
        message: str,
        payload: dict[str, Any] | None = None,
    ) -> None:
        if self._publisher is None:
            return
        self._publisher.publish(
            RunnerEvent(
                event_type=EventType.RUNTIME_LOG,
                runner_id=record.runner_id,
                slot_id=slot_contract_id(record.slot_id),
                account_id=record.account_id,
                deployment_id=record.deployment_id,
                status=status,
                reason=plan.reason,
                message=message,
                payload={"plan": plan.to_dict(), **dict(payload or {})},
            )
        )

    def _failed(self, plan: MT5RecoveryPlan, reason: str, *, error: str = "") -> MT5RecoveryResult:
        if self._log is not None:
            self._log.warning(
                "[MT5_RECOVERY] failed slot_id=%s account_id=%s deployment_id=%s reason=%s err=%s",
                plan.storage_slot_id,
                plan.account_id,
                plan.deployment_id,
                reason,
                error,
            )
        if self._publisher is not None:
            self._publisher.publish(
                RunnerEvent(
                    event_type=EventType.RUNTIME_LOG,
                    runner_id=plan.runner_id,
                    slot_id=plan.slot_id,
                    account_id=plan.account_id,
                    deployment_id=plan.deployment_id,
                    status="recovery_failed",
                    reason=reason,
                    error=error,
                    message="MT5 recovery failed",
                    payload={"plan": plan.to_dict()},
                )
            )
        return MT5RecoveryResult(recovered=False, plan=plan, reason=reason, error=error)

    def _blocked(self, record: SlotRuntimeRecord, plan: MT5RecoveryPlan, reason: str) -> MT5RecoveryResult:
        if self._log is not None:
            self._log.warning(
                "[MT5_RECOVERY] blocked slot_id=%s account_id=%s deployment_id=%s reason=%s",
                plan.storage_slot_id,
                plan.account_id,
                plan.deployment_id,
                reason,
            )
        self._publish_runtime_log(
            record,
            plan,
            "recovery_blocked",
            message="MT5 recovery blocked; new START command required",
            payload={"blocked_reason": reason},
        )
        return MT5RecoveryResult(recovered=False, plan=plan, reason=reason)
