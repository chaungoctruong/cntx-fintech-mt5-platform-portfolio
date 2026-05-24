from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable

from runner.app.shared.terminal_process import kill_exact_terminal_path, terminal_pids_for_path
from runner.models.slot_runtime import SlotRuntimeRecord
from runner.monitoring.mt5_liveness import MT5LivenessReport


@dataclass(slots=True)
class SlotProcessPairGuardAction:
    slot_id: str
    reason: str
    account_id: str = ""
    terminal_path: str = ""
    worker_pid: int | None = None
    adapter_pid: int | None = None
    killed_terminal_pids: list[int] = field(default_factory=list)
    remaining_terminal_pids: list[int] = field(default_factory=list)
    stopped_worker: bool = False
    stopped_adapter: bool = False
    success: bool = False
    error: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "slot_id": self.slot_id,
            "reason": self.reason,
            "account_id": self.account_id,
            "terminal_path": self.terminal_path,
            "worker_pid": self.worker_pid,
            "adapter_pid": self.adapter_pid,
            "killed_terminal_pids": list(self.killed_terminal_pids),
            "remaining_terminal_pids": list(self.remaining_terminal_pids),
            "stopped_worker": self.stopped_worker,
            "stopped_adapter": self.stopped_adapter,
            "success": self.success,
            "error": self.error,
        }


class SlotProcessPairGuardian:
    """Keeps the worker/MT5/adapter process group from drifting into orphan states."""

    def __init__(
        self,
        process_manager: Any,
        *,
        log: Any = None,
        terminal_killer: Callable[..., list[int]] = kill_exact_terminal_path,
        terminal_pids: Callable[[str], list[int]] = terminal_pids_for_path,
    ) -> None:
        self._process_manager = process_manager
        self._log = log
        self._terminal_killer = terminal_killer
        self._terminal_pids = terminal_pids

    def enforce(
        self,
        record: SlotRuntimeRecord,
        report: MT5LivenessReport,
    ) -> list[SlotProcessPairGuardAction]:
        if not self._is_active_bound_runtime(record, report):
            return []
        reasons = set(report.reasons or ())
        actions: list[SlotProcessPairGuardAction] = []

        if "worker_process_missing" in reasons:
            if report.adapter_alive and report.adapter_pid:
                actions.append(self._stop_adapter(record, report, "worker_process_missing_adapter_orphan"))
            if report.terminal_running and report.terminal_path:
                actions.append(self._kill_terminal(record, report, "worker_process_missing_terminal_orphan"))

        if "mt5_terminal_not_running" in reasons:
            if report.adapter_alive and report.adapter_pid:
                actions.append(self._stop_adapter(record, report, "mt5_terminal_missing_adapter_orphan"))
            if report.worker_alive and report.worker_pid:
                actions.append(self._stop_worker(record, report, "mt5_terminal_missing_worker_orphan"))

        return actions

    def _is_active_bound_runtime(self, record: SlotRuntimeRecord, report: MT5LivenessReport) -> bool:
        if record.binding is None:
            return False
        if not report.active_job_present:
            return False
        return bool(report.should_recycle)

    def _base_action(
        self,
        record: SlotRuntimeRecord,
        report: MT5LivenessReport,
        reason: str,
    ) -> SlotProcessPairGuardAction:
        return SlotProcessPairGuardAction(
            slot_id=record.slot_id,
            reason=reason,
            account_id=str(record.account_id or report.account_id or "").strip(),
            terminal_path=str(report.terminal_path or record.terminal_path or "").strip(),
            worker_pid=report.worker_pid,
            adapter_pid=report.adapter_pid,
        )

    def _stop_adapter(
        self,
        record: SlotRuntimeRecord,
        report: MT5LivenessReport,
        reason: str,
    ) -> SlotProcessPairGuardAction:
        action = self._base_action(record, report, reason)
        try:
            self._process_manager.stop_pid(int(report.adapter_pid or 0))
            action.stopped_adapter = True
            action.success = True
            self._log_action(action)
        except Exception as exc:
            action.error = f"{type(exc).__name__}:{exc}"
            self._log_action(action)
        return action

    def _stop_worker(
        self,
        record: SlotRuntimeRecord,
        report: MT5LivenessReport,
        reason: str,
    ) -> SlotProcessPairGuardAction:
        action = self._base_action(record, report, reason)
        try:
            self._process_manager.stop_by_profile(
                str(record.account_id or report.account_id or "").strip(),
                slot_id_override=record.slot_id,
                pid_override=int(report.worker_pid or 0),
                clear_sticky=False,
            )
            action.stopped_worker = True
            action.success = True
            self._log_action(action)
        except Exception as exc:
            action.error = f"{type(exc).__name__}:{exc}"
            self._log_action(action)
        return action

    def _kill_terminal(
        self,
        record: SlotRuntimeRecord,
        report: MT5LivenessReport,
        reason: str,
    ) -> SlotProcessPairGuardAction:
        action = self._base_action(record, report, reason)
        try:
            action.killed_terminal_pids = self._terminal_killer(action.terminal_path, timeout_sec=5.0)
            action.remaining_terminal_pids = self._terminal_pids(action.terminal_path)
            action.success = not action.remaining_terminal_pids
            self._log_action(action)
        except Exception as exc:
            action.error = f"{type(exc).__name__}:{exc}"
            self._log_action(action)
        return action

    def _log_action(self, action: SlotProcessPairGuardAction) -> None:
        if self._log is None:
            return
        level = getattr(self._log, "info", None) if action.success else getattr(self._log, "warning", None)
        if not callable(level):
            return
        try:
            level(
                "[SLOT_PROCESS_PAIR_GUARD] slot_id=%s reason=%s worker_pid=%s adapter_pid=%s terminal_path=%s killed_terminal_pids=%s remaining_terminal_pids=%s stopped_worker=%s stopped_adapter=%s success=%s error=%s",
                action.slot_id,
                action.reason,
                action.worker_pid,
                action.adapter_pid,
                action.terminal_path,
                action.killed_terminal_pids,
                action.remaining_terminal_pids,
                action.stopped_worker,
                action.stopped_adapter,
                action.success,
                action.error,
            )
        except Exception:
            pass
