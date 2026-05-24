from __future__ import annotations

import argparse
import json
import os
import sys
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Iterable

try:
    import psutil
except ImportError:  # pragma: no cover - production runner includes psutil.
    psutil = None

APP = Path(__file__).resolve().parent
if str(APP) not in sys.path:
    sys.path.insert(0, str(APP))

try:
    from shared.event_contract import normalize_slot_id
    from shared.execution_artifacts import clear_slot_execution_artifacts
    from shared.terminal_process import kill_exact_terminal_path, terminal_pids_for_path
except Exception:
    from runner.app.shared.event_contract import normalize_slot_id
    from runner.app.shared.execution_artifacts import clear_slot_execution_artifacts
    from runner.app.shared.terminal_process import kill_exact_terminal_path, terminal_pids_for_path

from runner.models.slot_runtime import SlotRuntimeRecord, SlotState
from runner.slot_manager.state_store import SlotStateStore


_IDLE_REAP_STATES = {
    SlotState.EMPTY,
    SlotState.READY,
    SlotState.STOPPED,
    SlotState.DEGRADED,
    SlotState.BROKEN,
}

_LIVE_RUNTIME_STATES = {
    "running",
    "bootstrapping",
    "bootstrapping_attached_terminal",
    "prepared_waiting",
    "recovery_pending",
}

_TERMINAL_RUNTIME_STATES = {
    "detached",
    "detaching",
    "stopped",
    "stopping",
    "released",
}


@dataclass(slots=True)
class OrphanReapCandidate:
    slot_id: str
    terminal_path: str
    pids: list[int]
    reason: str
    account_id: str = ""
    active_elsewhere_slot_id: str = ""
    active_elsewhere_deployment_id: str = ""
    record_state: str = ""


@dataclass(slots=True)
class OrphanReapAction:
    slot_id: str
    terminal_path: str
    pids: list[int]
    killed_pids: list[int]
    remaining_pids: list[int]
    reason: str
    account_id: str = ""
    active_elsewhere_slot_id: str = ""
    active_elsewhere_deployment_id: str = ""
    dry_run: bool = False
    success: bool = False
    error: str = ""


@dataclass(slots=True)
class OrphanReapResult:
    enabled: bool
    dry_run: bool
    observed_at: float
    selected_slots: list[str]
    candidates: list[OrphanReapCandidate]
    actions: list[OrphanReapAction]
    skipped: dict[str, str]

    @property
    def reaped_count(self) -> int:
        return sum(1 for action in self.actions if action.success and not action.dry_run)

    def to_dict(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "dry_run": self.dry_run,
            "observed_at": self.observed_at,
            "selected_slots": list(self.selected_slots),
            "candidates": [asdict(candidate) for candidate in self.candidates],
            "actions": [asdict(action) for action in self.actions],
            "skipped": dict(self.skipped),
            "reaped_count": self.reaped_count,
        }


def _runner_profile() -> str:
    return str(os.getenv("RUNNER_PROFILE_CLASS", "normal") or "normal").strip().lower() or "normal"


def _read_json(path: Path) -> dict[str, Any]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8-sig"))
    except Exception:
        return {}
    return payload if isinstance(payload, dict) else {}


def _slot_key(value: Any) -> str:
    return normalize_slot_id(value)


def _slot_names(max_slots: int, selected_slots: Iterable[str] | None = None) -> list[str]:
    if selected_slots is not None:
        out = []
        for raw in selected_slots:
            slot_id = _slot_key(raw)
            if slot_id and slot_id not in out:
                out.append(slot_id)
        return out
    return [f"slot_{idx:02d}" for idx in range(1, max(1, int(max_slots)) + 1)]


def _active_jobs(env: Any) -> list[dict[str, Any]]:
    directory = env.active_jobs_dir()
    if not directory.is_dir():
        return []
    jobs: list[dict[str, Any]] = []
    for path in sorted(directory.glob("*.json")):
        payload = _read_json(path)
        if not payload:
            continue
        payload["_active_job_path_name"] = path.name
        jobs.append(payload)
    return jobs


def _pending_job_slots(env: Any) -> set[str]:
    directory = env.pending_jobs_dir()
    if not directory.is_dir():
        return set()
    slots: set[str] = set()
    for path in sorted(directory.glob("*.json")):
        payload = _read_json(path)
        slot_id = _slot_key(payload.get("slot_id") or payload.get("assigned_slot_id"))
        if slot_id:
            slots.add(slot_id)
        else:
            # Fail closed when a pending job cannot be tied to a slot.
            slots.add("*")
    return slots


def _process_exists(pid: int) -> bool:
    if pid <= 0:
        return False
    if psutil is None:
        return True
    try:
        return bool(psutil.pid_exists(int(pid)))
    except Exception:
        return True


def _job_pids(payload: dict[str, Any]) -> list[int]:
    pids: list[int] = []
    for key in ("pid", "worker_pid", "runtime_worker_pid", "interactive_worker_pid", "adapter_pid"):
        try:
            pid = int(payload.get(key) or 0)
        except Exception:
            pid = 0
        if pid > 0 and pid not in pids:
            pids.append(pid)
    return pids


def _job_is_liveish(payload: dict[str, Any]) -> bool:
    if any(_process_exists(pid) for pid in _job_pids(payload)):
        return True
    runtime_state = str(payload.get("runtime_state") or "").strip().lower()
    if runtime_state.startswith("fatal_") or runtime_state in _TERMINAL_RUNTIME_STATES:
        return False
    return runtime_state in _LIVE_RUNTIME_STATES


def _job_account_id(payload: dict[str, Any]) -> str:
    return str(payload.get("account_id") or payload.get("profile_id") or "").strip()


def _job_slot_id(payload: dict[str, Any]) -> str:
    return _slot_key(payload.get("slot_id") or payload.get("assigned_slot_id"))


def _active_jobs_by_slot(jobs: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for job in jobs:
        slot_id = _job_slot_id(job)
        if slot_id:
            out[slot_id] = job
    return out


def _live_jobs_by_account(jobs: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for job in jobs:
        account_id = _job_account_id(job)
        if account_id and _job_is_liveish(job):
            out[account_id] = job
    return out


def _slots_root(env: Any) -> Path:
    configured = str(getattr(env, "mt5_instances_dir", "") or "").strip()
    if configured:
        return Path(configured).resolve()
    return (APP.parents[1] / "engineer" / "slots").resolve()


def _terminal_path_for_slot(env: Any, slot_id: str) -> str:
    return str((_slots_root(env) / slot_id / "terminal64.exe").resolve())


def _candidate_account_id(record: SlotRuntimeRecord) -> str:
    metadata = dict(record.metadata or {})
    for key in (
        "execution_snapshot_stale_recovered_account_id",
        "terminal_preserved_account_id",
        "always_on_previous_account_id",
        "sticky_released_account_id",
    ):
        value = str(metadata.get(key) or "").strip()
        if value:
            return value
    return str(record.sticky_account_id or "").strip()


def _record_has_resident_owner(record: SlotRuntimeRecord) -> bool:
    metadata = dict(record.metadata or {})
    return bool(metadata.get("resident_worker_owner")) or bool(metadata.get("ipc_ready"))


def _orphan_reason(
    record: SlotRuntimeRecord,
    *,
    active_elsewhere: dict[str, Any] | None,
) -> str:
    metadata = dict(record.metadata or {})
    if active_elsewhere:
        return "account_active_elsewhere"
    if str(record.last_reason or "") == "execution_snapshot_stale_recovered":
        return "stale_execution_snapshot_recovered"
    if metadata.get("execution_snapshot_stale_recovered_at"):
        return "stale_execution_snapshot_recovered"
    return ""


def find_orphan_slot_terminals(
    env: Any,
    *,
    selected_slots: Iterable[str] | None = None,
    records: dict[str, SlotRuntimeRecord] | None = None,
) -> tuple[list[OrphanReapCandidate], dict[str, str]]:
    slots = _slot_names(int(getattr(env, "max_slots", 1) or 1), selected_slots)
    store = SlotStateStore(env.storage_dir / "slot_registry", getattr(env, "node_id", ""), _runner_profile())
    loaded = records or {record.slot_id: record for record in store.iter_records()}
    jobs = _active_jobs(env)
    jobs_by_slot = _active_jobs_by_slot(jobs)
    live_by_account = _live_jobs_by_account(jobs)
    pending_slots = _pending_job_slots(env)
    candidates: list[OrphanReapCandidate] = []
    skipped: dict[str, str] = {}

    for slot_id in slots:
        record = loaded.get(slot_id) or store.load(slot_id)
        if record is None:
            skipped[slot_id] = "missing_slot_record"
            continue
        terminal_path = str(record.terminal_path or "").strip() or _terminal_path_for_slot(env, slot_id)
        try:
            pids = terminal_pids_for_path(terminal_path)
        except Exception:
            pids = []
        if not pids:
            skipped[slot_id] = "terminal_not_running"
            continue
        if record.binding is not None:
            skipped[slot_id] = "slot_has_binding"
            continue
        if record.state not in _IDLE_REAP_STATES:
            skipped[slot_id] = f"slot_state_{record.state.value.lower()}"
            continue
        if slot_id in jobs_by_slot:
            skipped[slot_id] = "active_job_present_for_slot"
            continue
        if "*" in pending_slots or slot_id in pending_slots:
            skipped[slot_id] = "pending_job_present_for_slot"
            continue
        if _record_has_resident_owner(record):
            skipped[slot_id] = "resident_or_ipc_warm_slot"
            continue

        account_id = _candidate_account_id(record)
        active_elsewhere = live_by_account.get(account_id) if account_id else None
        if active_elsewhere and _job_slot_id(active_elsewhere) == slot_id:
            active_elsewhere = None
        reason = _orphan_reason(record, active_elsewhere=active_elsewhere)
        if not reason:
            skipped[slot_id] = "no_high_confidence_orphan_signal"
            continue

        candidates.append(
            OrphanReapCandidate(
                slot_id=slot_id,
                terminal_path=terminal_path,
                pids=sorted(set(int(pid) for pid in pids)),
                reason=reason,
                account_id=account_id,
                active_elsewhere_slot_id=_job_slot_id(active_elsewhere or {}),
                active_elsewhere_deployment_id=str((active_elsewhere or {}).get("deployment_id") or "").strip(),
                record_state=record.state.value,
            )
        )
    return candidates, skipped


def _clear_warm_registry(env: Any, slot_id: str) -> None:
    try:
        env.warm_registry_dir().joinpath(f"{slot_id}.json").unlink(missing_ok=True)
    except Exception:
        pass


def _clear_interactive_handoff(env: Any, slot_id: str) -> None:
    try:
        env.interactive_launch_requests_dir().joinpath(f"{slot_id}.json").unlink(missing_ok=True)
        env.interactive_launch_responses_dir().joinpath(f"{slot_id}.json").unlink(missing_ok=True)
    except Exception:
        pass


def _mark_record_reaped(env: Any, action: OrphanReapAction) -> None:
    store = SlotStateStore(env.storage_dir / "slot_registry", getattr(env, "node_id", ""), _runner_profile())
    record = store.load(action.slot_id)
    if record is None or record.binding is not None:
        return
    for key in (
        "terminal_pid",
        "terminal_preserved",
        "terminal_preserved_at",
        "terminal_preserved_account_id",
        "terminal_preserved_deployment_id",
        "duplicate_terminal_pids",
        "resident_worker_owner",
        "resident_worker_pid",
        "resident_worker_heartbeat_at",
        "ipc_ready",
        "runtime_owner_token_present",
    ):
        record.metadata.pop(key, None)
    record.terminal_path = ""
    record.worker_pid = None
    record.metadata["orphan_terminal_reaped_at"] = time.time()
    record.metadata["orphan_terminal_reaped_reason"] = action.reason
    record.metadata["orphan_terminal_reaped_pids"] = list(action.killed_pids)
    if action.account_id:
        record.metadata["orphan_terminal_reaped_account_id"] = action.account_id
    if action.active_elsewhere_slot_id:
        record.metadata["orphan_terminal_active_elsewhere_slot_id"] = action.active_elsewhere_slot_id
    record.last_reason = "orphan_terminal_reaped"
    record.updated_at = time.time()
    record.state_version += 1
    store.save(record)


def reap_orphan_slot_terminals(
    env: Any,
    *,
    selected_slots: Iterable[str] | None = None,
    dry_run: bool | None = None,
    log: Any = None,
) -> OrphanReapResult:
    enabled = str(os.getenv("RUNNER_REAP_ORPHAN_SLOT_TERMINALS", "1")).strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }
    effective_dry_run = (
        str(os.getenv("RUNNER_REAP_ORPHAN_SLOT_TERMINALS_DRY_RUN", "0")).strip().lower()
        in {"1", "true", "yes", "on"}
    )
    if dry_run is not None:
        effective_dry_run = bool(dry_run)
    slots = _slot_names(int(getattr(env, "max_slots", 1) or 1), selected_slots)
    if not enabled:
        return OrphanReapResult(
            enabled=False,
            dry_run=effective_dry_run,
            observed_at=time.time(),
            selected_slots=slots,
            candidates=[],
            actions=[],
            skipped={},
        )

    candidates, skipped = find_orphan_slot_terminals(env, selected_slots=slots)
    actions: list[OrphanReapAction] = []
    for candidate in candidates:
        action = OrphanReapAction(
            slot_id=candidate.slot_id,
            terminal_path=candidate.terminal_path,
            pids=list(candidate.pids),
            killed_pids=[],
            remaining_pids=list(candidate.pids),
            reason=candidate.reason,
            account_id=candidate.account_id,
            active_elsewhere_slot_id=candidate.active_elsewhere_slot_id,
            active_elsewhere_deployment_id=candidate.active_elsewhere_deployment_id,
            dry_run=effective_dry_run,
        )
        try:
            if effective_dry_run:
                action.success = True
            else:
                action.killed_pids = kill_exact_terminal_path(candidate.terminal_path, timeout_sec=5.0)
                action.remaining_pids = terminal_pids_for_path(candidate.terminal_path)
                action.success = not action.remaining_pids
                if action.success:
                    clear_slot_execution_artifacts(env, candidate.slot_id)
                    _clear_warm_registry(env, candidate.slot_id)
                    _clear_interactive_handoff(env, candidate.slot_id)
                    _mark_record_reaped(env, action)
            if log is not None:
                level = getattr(log, "info", None) if action.success else getattr(log, "warning", None)
                if callable(level):
                    level(
                        "[ORPHAN_TERMINAL_REAPER] slot_id=%s reason=%s pids=%s killed_pids=%s remaining_pids=%s dry_run=%s success=%s",
                        action.slot_id,
                        action.reason,
                        action.pids,
                        action.killed_pids,
                        action.remaining_pids,
                        action.dry_run,
                        action.success,
                    )
        except Exception as exc:
            action.error = f"{type(exc).__name__}:{exc}"
            action.success = False
            if log is not None:
                try:
                    log.warning(
                        "[ORPHAN_TERMINAL_REAPER] failed slot_id=%s reason=%s err=%s",
                        action.slot_id,
                        action.reason,
                        action.error,
                    )
                except Exception:
                    pass
        actions.append(action)

    return OrphanReapResult(
        enabled=True,
        dry_run=effective_dry_run,
        observed_at=time.time(),
        selected_slots=slots,
        candidates=candidates,
        actions=actions,
        skipped=skipped,
    )


def main() -> int:
    try:
        from shared.config import RunnerEnv, ensure_required_env, load_env
    except Exception:
        from runner.app.shared.config import RunnerEnv, ensure_required_env, load_env

    load_env()
    ensure_required_env()
    env = RunnerEnv()

    parser = argparse.ArgumentParser(description="Reap high-confidence orphan MT5 slot terminals.")
    parser.add_argument("--slot-ids", default="", help="Comma-separated slots, e.g. slot_01,slot_02")
    parser.add_argument("--dry-run", action="store_true", help="Report candidates without killing terminals.")
    parser.add_argument("--pretty", action="store_true", help="Pretty-print JSON.")
    args = parser.parse_args()

    selected = [item.strip() for item in str(args.slot_ids or "").split(",") if item.strip()] or None
    result = reap_orphan_slot_terminals(env, selected_slots=selected, dry_run=bool(args.dry_run))
    payload = result.to_dict()
    print(json.dumps(payload, ensure_ascii=False, indent=2 if args.pretty else None))
    return 0 if all(action.success for action in result.actions) else 1


if __name__ == "__main__":
    raise SystemExit(main())
