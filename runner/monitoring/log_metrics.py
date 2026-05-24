from __future__ import annotations

from runner.app.shared.terminal_process import terminal_pids_for_path
from runner.models.slot_runtime import SlotState


class LogMetricsCollector:
    def __init__(self, env=None) -> None:
        self._env = env

    def collect(self, records) -> dict[str, int]:
        counts = {
            "slots_total": 0,
            "slots_active": 0,
            "slots_degraded": 0,
            "slots_broken": 0,
            "slots_ready": 0,
            "slots_empty": 0,
            "slots_preparing": 0,
            "slots_stopping": 0,
            "slots_rebuilding": 0,
            "slots_ipc_ready": 0,
            "slots_warm_idle": 0,
            "active_users": 0,
            "capacity_soft_limit": int(getattr(self._env, "scale_vps_redirect_at", 0) or 0),
            "capacity_hard_limit": int(getattr(self._env, "scale_vps_hard_limit", 0) or 0),
            "capacity_soft_remaining": 0,
            "capacity_hard_remaining": 0,
            "duplicate_terminal_slots": 0,
            "resident_worker_slots": 0,
            "ipc_ready_metadata_slots": 0,
            "runtime_generation_slots": 0,
            "runtime_owner_token_present_slots": 0,
        }
        active_accounts: set[str] = set()
        for record in records:
            counts["slots_total"] += 1
            if record.state == SlotState.ACTIVE:
                counts["slots_active"] += 1
                account_id = str(getattr(record, "account_id", "") or "").strip()
                if account_id:
                    active_accounts.add(account_id)
            elif record.state == SlotState.DEGRADED:
                counts["slots_degraded"] += 1
            elif record.state == SlotState.BROKEN:
                counts["slots_broken"] += 1
            elif record.state == SlotState.READY:
                counts["slots_ready"] += 1
            elif record.state == SlotState.EMPTY:
                counts["slots_empty"] += 1
            elif record.state == SlotState.PREPARING:
                counts["slots_preparing"] += 1
            elif record.state == SlotState.STOPPING:
                counts["slots_stopping"] += 1
            elif record.state == SlotState.REBUILDING:
                counts["slots_rebuilding"] += 1
            elif record.state == SlotState.IPC_READY:
                counts["slots_ipc_ready"] += 1
            elif record.state == SlotState.WARM_IDLE:
                counts["slots_warm_idle"] += 1
            metadata = dict(getattr(record, "metadata", {}) or {})
            terminal_path = str(getattr(record, "terminal_path", "") or "").strip()
            try:
                duplicate_terminal_pids = terminal_pids_for_path(terminal_path) if terminal_path else []
            except Exception:
                duplicate_terminal_pids = list(metadata.get("duplicate_terminal_pids") or [])
            if len(duplicate_terminal_pids) > 1:
                counts["duplicate_terminal_slots"] += 1
            if metadata.get("resident_worker_owner") or metadata.get("resident_worker_pid"):
                counts["resident_worker_slots"] += 1
            if metadata.get("ipc_ready"):
                counts["ipc_ready_metadata_slots"] += 1
            if metadata.get("runtime_generation"):
                counts["runtime_generation_slots"] += 1
            if metadata.get("runtime_owner_token_present"):
                counts["runtime_owner_token_present_slots"] += 1
        counts["active_users"] = len(active_accounts)
        if counts["capacity_soft_limit"] > 0:
            counts["capacity_soft_remaining"] = max(0, counts["capacity_soft_limit"] - counts["active_users"])
        if counts["capacity_hard_limit"] > 0:
            counts["capacity_hard_remaining"] = max(0, counts["capacity_hard_limit"] - counts["active_users"])
        return counts
