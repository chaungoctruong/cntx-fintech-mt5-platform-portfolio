from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
import uuid
from pathlib import Path
from typing import Any

APP = Path(__file__).resolve().parent
if str(APP) not in sys.path:
    sys.path.insert(0, str(APP))

try:
    from interactive_mt5_handoff import clear_launch_request, list_pending_requests, update_launch_request, write_launch_response
    from interactive_verification_handoff import (
        clear_verification_request,
        list_pending_verification_requests,
        update_verification_request,
        write_verification_response,
    )
    from interactive_prewarm import _selected_slot_names
    from session_shards import current_report_suffix, current_shard_name, suffixed_path
    from shared.config import RunnerEnv, ensure_required_env, load_env
    from runner_live_status import _current_process_session_id, _policy_target_session_id
    from warm_pool_report import build_report
except Exception:
    from runner.app.interactive_mt5_handoff import clear_launch_request, list_pending_requests, update_launch_request, write_launch_response
    from runner.app.interactive_verification_handoff import (
        clear_verification_request,
        list_pending_verification_requests,
        update_verification_request,
        write_verification_response,
    )
    from runner.app.interactive_prewarm import _selected_slot_names
    from runner.app.session_shards import current_report_suffix, current_shard_name, suffixed_path
    from runner.app.shared.config import RunnerEnv, ensure_required_env, load_env
    from runner.app.runner_live_status import _current_process_session_id, _policy_target_session_id
    from runner.app.warm_pool_report import build_report

from runner.models.slot_runtime import SlotFailureCategory, SlotRuntimeRecord, SlotState, SlotStateMachine
from runner.slot_manager.state_store import SlotStateStore


_IDLE_WARM_SLOT_STATES = frozenset({"", "READY", "EMPTY", "STOPPED", "DEGRADED", "BROKEN", "WARM_IDLE"})
_STALE_MT5_RECOVERY_METADATA_KEYS = (
    "mt5_liveness",
    "mt5_recovery_retry_after",
    "mt5_recovery_retry_pending",
    "mt5_recovery_last_attempt_at",
    "mt5_recovery_last_failed_at",
    "last_mt5_recovery_reason",
    "last_mt5_recovery_error",
)


def _pause_path(report_suffix: str = "") -> Path:
    return suffixed_path((APP.parents[1] / "logs" / "warm_guard.pause").resolve(), report_suffix)


def _status_path(report_suffix: str = "") -> Path:
    return suffixed_path((APP.parents[1] / "logs" / "warm_slot_guard_status.json").resolve(), report_suffix)


def _history_path(report_suffix: str = "") -> Path:
    return suffixed_path((APP.parents[1] / "logs" / "warm_slot_guard_history.jsonl").resolve(), report_suffix)


def _warm_pool_report_path(report_suffix: str = "") -> Path:
    return suffixed_path((APP.parents[1] / "logs" / "warm_pool_report.json").resolve(), report_suffix)


def _runner_profile() -> str:
    return str(os.getenv("RUNNER_PROFILE_CLASS") or "normal").strip().lower() or "normal"


def _slot_state_store(env: RunnerEnv) -> SlotStateStore:
    return SlotStateStore(env.storage_dir / "slot_registry", env.node_id, _runner_profile())


def _transition_slot_record(
    store: SlotStateStore,
    record: SlotRuntimeRecord,
    new_state: SlotState,
    *,
    reason: str,
    error: str = "",
    failure_category: str = "",
    metadata: dict[str, Any] | None = None,
) -> bool:
    machine = SlotStateMachine(record, persist=store.save)
    if new_state == SlotState.READY and record.state in {SlotState.BROKEN, SlotState.EMPTY}:
        intermediate = SlotState.REBUILDING if record.state == SlotState.BROKEN else SlotState.PREPARING
        if machine.can_transition(intermediate):
            machine.transition(
                intermediate,
                reason=f"{reason}_pre_ready",
                error=error,
                failure_category=failure_category,
                metadata=metadata,
            )
            machine = SlotStateMachine(record, persist=store.save)
    if not machine.can_transition(new_state):
        record.metadata.update(metadata or {})
        record.last_reason = str(reason or "").strip()
        record.last_error = str(error or "").strip()
        if failure_category:
            record.failure_category = str(failure_category)
        record.updated_at = time.time()
        store.save(record)
        return False
    machine.transition(
        new_state,
        reason=reason,
        error=error,
        failure_category=failure_category,
        metadata=metadata,
    )
    return True


def _clear_stale_mt5_recovery_metadata(record: SlotRuntimeRecord, *, recovered_at: float) -> None:
    for key in _STALE_MT5_RECOVERY_METADATA_KEYS:
        record.metadata.pop(key, None)
    record.metadata["mt5_recovery_status"] = "recovered"
    record.metadata["mt5_recovery_attempts"] = 0
    record.metadata["mt5_recovery_last_recovered_at"] = recovered_at


def _cleanup_warm_mql_surfaces(rows: list[dict[str, Any]], selected_slots: list[str]) -> int:
    selected = {str(slot_id).strip().lower() for slot_id in selected_slots}
    cleaned = 0
    try:
        from runner.app.worker.mt5_surgeon import clear_slot_mql5_runtime_surface
    except Exception:
        try:
            from worker.mt5_surgeon import clear_slot_mql5_runtime_surface
        except Exception:
            return 0
    for row in rows:
        slot_id = str(row.get("slot_id") or "").strip().lower()
        if slot_id not in selected:
            continue
        if not bool(row.get("running")):
            continue
        if bool(row.get("active_job")) or bool(row.get("has_binding")):
            continue
        terminal_path = str(row.get("path") or row.get("terminal_path") or "").strip()
        if not terminal_path:
            continue
        try:
            clear_slot_mql5_runtime_surface(terminal_path)
            cleaned += 1
        except Exception:
            continue
    return cleaned


def _mark_repair_candidates_degraded(
    env: RunnerEnv,
    candidates: list[str],
    row_map: dict[str, dict[str, Any]],
    *,
    observed_at: float,
) -> None:
    if not candidates:
        return
    store = _slot_state_store(env)
    for slot_id in candidates:
        record = store.load(slot_id)
        if record is None or record.binding is not None:
            continue
        metadata = {
            "warm_guard_detected_missing_at": observed_at,
            "warm_guard_recovery_status": "DEGRADED",
            "warm_guard_missing_pid": int((row_map.get(slot_id) or {}).get("pid") or 0),
        }
        row = row_map.get(slot_id) or {}
        repair_reason = str(row.get("repair_reason") or "warm_guard_missing_terminal")
        repair_error = str(row.get("repair_error") or "terminal_process_missing")
        if record.state == SlotState.READY:
            _transition_slot_record(
                store,
                record,
                SlotState.DEGRADED,
                reason=repair_reason,
                error=repair_error,
                failure_category=SlotFailureCategory.PROCESS.value,
                metadata=metadata,
            )
        else:
            record.metadata.update(metadata)
            record.last_reason = repair_reason
            record.last_error = repair_error
            record.failure_category = SlotFailureCategory.PROCESS.value
            record.updated_at = time.time()
            store.save(record)


def _mark_repair_started(env: RunnerEnv, slot_ids: list[str], *, observed_at: float) -> None:
    if not slot_ids:
        return
    store = _slot_state_store(env)
    for slot_id in slot_ids:
        record = store.load(slot_id)
        if record is None or record.binding is not None:
            continue
        record.metadata.update(
            {
                "warm_guard_recovery_status": "RECOVERING",
                "warm_guard_recovery_started_at": observed_at,
            }
        )
        record.updated_at = time.time()
        store.save(record)


def _mark_repair_finished(
    env: RunnerEnv,
    slot_ids: list[str],
    *,
    missing_after: list[str],
    repair_exit_code: int,
    finished_at: float,
) -> None:
    if not slot_ids:
        return
    missing = {str(slot_id).lower() for slot_id in missing_after}
    store = _slot_state_store(env)
    for slot_id in slot_ids:
        record = store.load(slot_id)
        if record is None or record.binding is not None:
            continue
        recovered = repair_exit_code == 0 and slot_id.lower() not in missing
        if recovered:
            _clear_stale_mt5_recovery_metadata(record, recovered_at=finished_at)
            _transition_slot_record(
                store,
                record,
                SlotState.READY,
                reason="warm_guard_slot_recovered",
                metadata={
                    "warm_guard_recovery_status": "READY",
                    "warm_guard_recovered_at": finished_at,
                    "warm_guard_repair_exit_code": int(repair_exit_code),
                    "warm_guard_repair_fail_count": 0,
                },
            )
            continue

        fail_count = int(record.metadata.get("warm_guard_repair_fail_count") or 0) + 1
        target_state = SlotState.BROKEN if fail_count >= 3 else SlotState.DEGRADED
        _transition_slot_record(
            store,
            record,
            target_state,
            reason="warm_guard_slot_repair_failed",
            error=f"repair_exit_code_{repair_exit_code}" if repair_exit_code else "terminal_still_missing",
            failure_category=SlotFailureCategory.PROCESS.value,
            metadata={
                "warm_guard_recovery_status": target_state.value,
                "warm_guard_repair_failed_at": finished_at,
                "warm_guard_repair_exit_code": int(repair_exit_code),
                "warm_guard_repair_fail_count": fail_count,
            },
        )


def _mark_running_recovered_slots(
    env: RunnerEnv,
    rows: list[dict[str, Any]],
    selected_slots: list[str],
    *,
    recovered_at: float,
) -> list[str]:
    row_map = {str(row.get("slot_id") or "").strip().lower(): dict(row) for row in rows}
    store = _slot_state_store(env)
    recovered_slots: list[str] = []
    for slot_id in selected_slots:
        row = row_map.get(slot_id.lower()) or {}
        if not bool(row.get("running")):
            continue
        if bool(row.get("active_job")) or bool(row.get("has_binding")):
            continue
        if str(row.get("mode") or "warm").strip().lower() != "warm":
            continue
        record = store.load(slot_id)
        if record is None or record.binding is not None or record.state not in {SlotState.DEGRADED, SlotState.BROKEN}:
            continue
        current_pid = int(row.get("pid") or 0)
        missing_pid = int(record.metadata.get("warm_guard_missing_pid") or 0)
        recovery_status = str(record.metadata.get("warm_guard_recovery_status") or "").strip().upper()
        if recovery_status == "RECOVERING" and missing_pid and current_pid and current_pid == missing_pid:
            continue
        _clear_stale_mt5_recovery_metadata(record, recovered_at=recovered_at)
        _transition_slot_record(
            store,
            record,
            SlotState.READY,
            reason="warm_guard_running_slot_recovered",
            metadata={
                "warm_guard_recovery_status": "READY",
                "warm_guard_recovered_at": recovered_at,
                "warm_guard_running_recovered_at": recovered_at,
                "warm_guard_repair_exit_code": 0,
                "warm_guard_repair_fail_count": 0,
            },
        )
        recovered_slots.append(slot_id)
    return recovered_slots


def _env_slot_is_always_on(env: RunnerEnv, slot_id: str) -> bool:
    checker = getattr(env, "slot_is_always_on", None)
    if not callable(checker):
        return False
    try:
        return bool(checker(slot_id))
    except Exception:
        return False


def _clear_stale_always_on_idle_bindings(
    env: RunnerEnv,
    rows: list[dict[str, Any]],
    selected_slots: list[str],
    *,
    observed_at: float,
) -> list[str]:
    store = _slot_state_store(env)
    cleared: list[str] = []
    selected = {str(slot_id).strip().lower() for slot_id in selected_slots}
    eligible_states = {
        SlotState.EMPTY,
        SlotState.READY,
        SlotState.STOPPED,
        SlotState.DEGRADED,
        SlotState.BROKEN,
    }
    for row in rows:
        slot_id = str(row.get("slot_id") or "").strip()
        if slot_id.lower() not in selected:
            continue
        if not _env_slot_is_always_on(env, slot_id):
            continue
        if not bool(row.get("running")):
            continue
        if bool(row.get("active_job")):
            continue
        if not bool(row.get("has_binding")):
            continue
        record = store.load(slot_id)
        if record is None or record.binding is None:
            continue
        if record.state not in eligible_states:
            continue
        previous_account_id = record.binding.account_id
        previous_deployment_id = record.binding.deployment_id
        terminal_path = str(row.get("path") or record.terminal_path or "").strip()
        record.clear_binding(keep_sticky=True)
        if terminal_path:
            record.terminal_path = terminal_path
        record.metadata.update(
            {
                "always_on_stale_binding_cleared_at": observed_at,
                "always_on_previous_account_id": previous_account_id,
                "always_on_previous_deployment_id": previous_deployment_id,
            }
        )
        _transition_slot_record(
            store,
            record,
            SlotState.READY,
            reason="always_on_stale_binding_cleared",
            metadata={
                "always_on_terminal_running": True,
                "warm_guard_recovery_status": "READY",
            },
        )
        cleared.append(slot_id)
    return cleared


def _publish_repair_health(env: RunnerEnv, slot_ids: list[str], *, reason: str) -> None:
    if not slot_ids or not str(getattr(env, "backend_url", "") or "").strip():
        return
    try:
        from runner.control_plane.client import LinuxBackendClient
        from runner.control_plane.service import BackendIntegratedEventPublisher
        from runner.models.slot_contract import slot_contract_id, slot_control_plane_state, slot_inventory_entry, summarize_mt5_recovery
        from runner.schemas.events import EventType, RunnerEvent
    except Exception:
        return
    try:
        store = _slot_state_store(env)
        records = list(store.load_all(int(getattr(env, "max_slots", 0) or 0)).values())
        ready = sum(1 for record in records if record.state == SlotState.READY)
        degraded = sum(1 for record in records if record.state == SlotState.DEGRADED)
        broken = sum(1 for record in records if record.state == SlotState.BROKEN)
        verifying = sum(1 for record in records if record.state == SlotState.VERIFYING)
        active = sum(1 for record in records if record.state == SlotState.ACTIVE)
        accepts_new_work = ready > 0 and degraded == 0 and broken == 0 and verifying == 0
        observed_at = time.time()
        inventory = [slot_inventory_entry(record, now=observed_at) for record in records]
        publisher = BackendIntegratedEventPublisher(env, LinuxBackendClient(env))
        trace_id = f"warm-guard-repair-{int(observed_at)}"
        snapshot = {
            "runner_id": env.node_id,
            "observed_at": observed_at,
            "ready_slots": ready,
            "degraded_slots": degraded,
            "broken_slots": broken,
            "verifying_slots": verifying,
            "active_slots": active,
            "accepts_new_work": accepts_new_work,
            "slots_ready": ready,
            "slots_degraded": degraded,
            "slots_broken": broken,
            "slots_verifying": verifying,
            "slots_active": active,
            "slot_inventory": inventory,
            "mt5_recovery": summarize_mt5_recovery(records, now=observed_at),
        }
        publisher.publish(
            RunnerEvent(
                event_type=EventType.HEARTBEAT,
                runner_id=env.node_id,
                trace_id=trace_id,
                payload=snapshot,
            )
        )
        requested = {str(slot_id).strip().lower() for slot_id in slot_ids}
        for record in records:
            if record.slot_id.lower() not in requested:
                continue
            state = slot_control_plane_state(record.state)
            publisher.publish(
                RunnerEvent(
                    event_type=EventType.SLOT_STATE_CHANGED,
                    runner_id=env.node_id,
                    slot_id=slot_contract_id(record.slot_id),
                    trace_id=trace_id,
                    state=state,
                    status=state,
                    reason=reason,
                    message="warm_guard_slot_recovered",
                    payload={
                        **snapshot,
                        "slot_id": slot_contract_id(record.slot_id),
                        "storage_slot_id": record.slot_id,
                        "current_runner_state": record.state.value,
                        "current_state": record.state.value,
                        "current_control_plane_state": state,
                        "last_reason": record.last_reason,
                        "last_error": record.last_error,
                    },
                )
            )
    except Exception:
        return


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def _read_json(path: Path) -> dict[str, Any]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}
    return dict(payload) if isinstance(payload, dict) else {}


def _append_jsonl(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(payload, ensure_ascii=False) + "\n")


def _slot_is_idle_warm_candidate(row: dict[str, Any]) -> tuple[bool, str]:
    if bool(row.get("running")):
        return False, "already_running"
    if bool(row.get("active_job")):
        return False, "active_job"
    if bool(row.get("has_binding")):
        return False, "has_binding"
    if str(row.get("mode") or "warm").strip().lower() != "warm":
        return False, "non_warm_mode"
    slot_state = str(row.get("slot_state") or "").strip().upper()
    if slot_state not in _IDLE_WARM_SLOT_STATES:
        return False, f"state_{slot_state.lower()}"
    return True, "repairable"


def _missing_repair_candidates(
    rows: list[dict[str, Any]],
    selected_slots: list[str],
    *,
    last_repair_at: dict[str, float] | None = None,
    now: float | None = None,
    cooldown_sec: float = 30.0,
) -> tuple[list[str], dict[str, str]]:
    row_map = {str(row.get("slot_id") or "").strip().lower(): row for row in rows}
    timestamps = dict(last_repair_at or {})
    observed_at = float(now if now is not None else time.time())

    repairable: list[str] = []
    skipped: dict[str, str] = {}
    for slot_id in selected_slots:
        row = dict(row_map.get(slot_id.lower()) or {})
        if not row:
            row = {
                "slot_id": slot_id,
                "running": False,
                "active_job": False,
                "has_binding": False,
                "mode": "warm",
                "slot_state": "",
            }

        ok, reason = _slot_is_idle_warm_candidate(row)
        if not ok:
            skipped[slot_id] = reason
            continue

        last_at = float(timestamps.get(slot_id) or 0.0)
        if last_at > 0.0 and (observed_at - last_at) < max(1.0, float(cooldown_sec)):
            skipped[slot_id] = "repair_cooldown"
            continue
        repairable.append(slot_id)

    return repairable, skipped


def _request_forces_repair(request: dict[str, Any]) -> bool:
    request_type = str((request or {}).get("request_type") or "").strip().lower()
    if request_type in {"recover_verification_slot", "repair_slot", "relaunch_slot"}:
        return True
    return bool((request or {}).get("relaunch_slot"))


def _requested_repair_candidates(
    pending_requests: dict[str, dict[str, Any]],
    rows: list[dict[str, Any]],
    selected_slots: list[str],
    skipped: dict[str, str],
) -> tuple[list[str], dict[str, dict[str, Any]]]:
    row_map = {str(row.get("slot_id") or "").strip().lower(): row for row in rows}
    repairable: list[str] = []
    forced_rows: dict[str, dict[str, Any]] = {}
    for slot_id, request in sorted((pending_requests or {}).items()):
        if slot_id not in selected_slots or not _request_forces_repair(dict(request or {})):
            continue
        row = dict(row_map.get(slot_id.lower()) or {})
        if not row:
            row = {
                "slot_id": slot_id,
                "running": False,
                "active_job": False,
                "has_binding": False,
                "mode": "warm",
                "slot_state": "",
            }
        if bool(row.get("active_job")):
            skipped[slot_id] = "active_job"
            continue
        if bool(row.get("has_binding")):
            skipped[slot_id] = "has_binding"
            continue
        state = str(row.get("slot_state") or "").strip().upper()
        if state not in _IDLE_WARM_SLOT_STATES:
            skipped[slot_id] = f"state:{state or 'unknown'}"
            continue
        row["repair_reason"] = str(request.get("reason") or "verification_recovery_requested")
        row["repair_error"] = str(request.get("error") or "verification_recovery_requested")
        forced_rows[slot_id] = row
        repairable.append(slot_id)
    return repairable, forced_rows


def _run_repair(
    slot_ids: list[str],
    *,
    env: RunnerEnv | None = None,
    stagger_sec: float,
    settle_sec: float,
    stable_sec: float,
    final_settle_sec: float,
    attempts: int,
) -> int:
    if not slot_ids:
        return 0
    cmd = [
        sys.executable,
        "-m",
        "runner.app.interactive_prewarm",
        "--slot-ids",
        ",".join(slot_ids),
        "--slots",
        str(len(slot_ids)),
        "--stagger-sec",
        str(float(stagger_sec)),
        "--settle-sec",
        str(float(settle_sec)),
        "--stable-sec",
        str(max(0.0, float(stable_sec))),
        "--final-settle-sec",
        str(float(final_settle_sec)),
        "--attempts",
        str(max(1, int(attempts))),
    ]
    if env is None:
        return int(subprocess.call(cmd, cwd=str(APP.parents[1])))

    proc = subprocess.Popen(cmd, cwd=str(APP.parents[1]))
    while True:
        exit_code = proc.poll()
        if exit_code is not None:
            return int(exit_code)
        if list_pending_verification_requests(env):
            try:
                proc.terminate()
            except Exception:
                pass
            try:
                proc.wait(timeout=5.0)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
                try:
                    proc.wait(timeout=2.0)
                except Exception:
                    pass
            return 124
        time.sleep(0.5)


def _effective_repair_batch(candidate_count: int, configured_batch: int) -> int:
    if int(candidate_count or 0) <= 0:
        return 0
    batch = max(1, int(configured_batch or 1))
    if batch > 1:
        return min(batch, max(1, int(candidate_count or 0)))
    if int(candidate_count or 0) >= 4:
        return min(2, int(candidate_count or 0))
    return min(batch, max(1, int(candidate_count or 0)))


def _process_running(pid: object) -> bool:
    try:
        pid_int = int(pid or 0)
    except Exception:
        return False
    if pid_int <= 0:
        return False
    try:
        import psutil

        return bool(psutil.pid_exists(pid_int))
    except Exception:
        try:
            os.kill(pid_int, 0)
            return True
        except Exception:
            return False


def _terminal_running_for_path(terminal_path: object) -> bool:
    raw = str(terminal_path or "").strip()
    if not raw:
        return False
    try:
        expected = str(Path(raw).resolve()).lower()
    except Exception:
        expected = raw.lower()
    try:
        import psutil

        for proc in psutil.process_iter(["name", "exe", "cmdline"]):
            try:
                if str(proc.info.get("name") or "").lower() != "terminal64.exe":
                    continue
                exe = str(proc.info.get("exe") or "").strip()
                if exe:
                    try:
                        if str(Path(exe).resolve()).lower() == expected:
                            return True
                    except Exception:
                        if exe.lower() == expected:
                            return True
                cmdline = " ".join(str(part) for part in (proc.info.get("cmdline") or []))
                if expected in cmdline.lower():
                    return True
            except Exception:
                continue
    except Exception:
        return False
    return False


def _session_allows_mt5(current_session_id: int | None, target_session_id: int | None) -> tuple[bool, str]:
    try:
        current = int(current_session_id or 0)
    except Exception:
        current = 0
    if current <= 0:
        return False, f"interactive_session_required:{current}"
    try:
        target = int(target_session_id or 0)
    except Exception:
        target = 0
    if target > 0 and current != target:
        return False, f"interactive_session_mismatch:{current}!={target}"
    return True, ""


def _request_needs_runtime_worker(request: dict[str, Any]) -> bool:
    request_type = str((request or {}).get("request_type") or "").strip().lower()
    reason = str((request or {}).get("reason") or "").strip().lower()
    return request_type in {"start_bot", "prepare_account", "recover_mt5_slot"} or reason in {
        "start_bot",
        "prepare_account",
        "recover_mt5_slot",
    }


def _active_job_path(env: RunnerEnv, profile_id: str) -> Path:
    return env.active_jobs_dir().resolve() / f"{profile_id}.json"


def _runtime_worker_log_path(env: RunnerEnv, slot_id: str, profile_id: str) -> Path:
    safe_slot = "".join(ch if ch.isalnum() or ch in {"_", "-"} else "_" for ch in str(slot_id or "slot"))
    safe_profile = "".join(ch if ch.isalnum() or ch in {"_", "-"} else "_" for ch in str(profile_id or "profile"))
    return (env.logs_dir / "interactive_runtime_workers" / f"{safe_slot}_{safe_profile}.log").resolve()


def _spawn_runtime_worker_in_current_session(
    env: RunnerEnv,
    *,
    slot_id: str,
    profile_id: str,
    target_session_id: int | None,
    runtime_owner_token: str = "",
    runtime_generation: object = None,
) -> int:
    python = str(getattr(env, "worker_python", "") or sys.executable)
    cmd = [python, "-m", "worker.bootstrap", str(slot_id), str(profile_id)]
    child_env = os.environ.copy()
    child_env["RUNNER_SLOT_ID"] = str(slot_id)
    child_env["RUNNER_PROFILE_ID"] = str(profile_id)
    child_env["RUNNER_INTERACTIVE_WORKER"] = "1"
    if str(runtime_owner_token or "").strip():
        child_env["RUNNER_RUNTIME_OWNER_TOKEN"] = str(runtime_owner_token).strip()
    if str(runtime_generation or "").strip():
        child_env["RUNNER_RUNTIME_GENERATION"] = str(runtime_generation).strip()
    if target_session_id is not None:
        child_env["RUNNER_MT5_TARGET_SESSION_ID"] = str(target_session_id)
    log_path = _runtime_worker_log_path(env, slot_id, profile_id)
    log_path.parent.mkdir(parents=True, exist_ok=True)
    popen_kwargs: dict[str, Any] = {}
    if os.name == "nt":
        popen_kwargs["creationflags"] = 0x00000008 | 0x00000200  # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
    with log_path.open("ab") as stream:
        proc = subprocess.Popen(
            cmd,
            cwd=str(APP),
            env=child_env,
            stdout=stream,
            stderr=stream,
            **popen_kwargs,
        )
    return int(proc.pid)


def _ensure_interactive_runtime_worker(
    env: RunnerEnv,
    *,
    slot_id: str,
    request: dict[str, Any],
    current_session_id: int | None,
    target_session_id: int | None,
) -> dict[str, Any]:
    if not _request_needs_runtime_worker(request):
        return {}

    session_allowed, session_error = _session_allows_mt5(current_session_id, target_session_id)
    if not session_allowed:
        return {"error": session_error, "runtime_state": "interactive_worker_session_blocked"}

    profile_id = str((request or {}).get("profile_id") or "").strip()
    if not profile_id:
        return {"error": "interactive_worker_missing_profile_id", "runtime_state": "interactive_worker_spawn_failed"}

    request_type = str((request or {}).get("request_type") or "").strip().lower()
    is_recovery_request = request_type == "recover_mt5_slot"
    active_path = _active_job_path(env, profile_id)
    payload = _read_json(active_path)
    if not payload:
        return {
            "error": "interactive_worker_missing_active_job",
            "active_job_path": str(active_path),
            "runtime_state": "interactive_worker_spawn_failed",
        }

    try:
        existing_pid = int(payload.get("pid") or payload.get("worker_pid") or 0)
    except (TypeError, ValueError):
        existing_pid = 0
    terminal_running = _terminal_running_for_path(payload.get("terminal_path"))
    clean_slot_start = str(payload.get("clean_slot_start") or "").strip().lower() in (
        "1",
        "true",
        "yes",
        "on",
    )
    attach_existing_terminal = not clean_slot_start
    already_initialized = not clean_slot_start
    if clean_slot_start:
        payload["force_spawn_terminal"] = True
        payload["force_cleanup_on_ipc_retry"] = True
    if is_recovery_request and not terminal_running:
        attach_existing_terminal = False
        already_initialized = False
        payload["force_spawn_terminal"] = True
        payload["force_cleanup_on_ipc_retry"] = True
        payload["mt5_recovery_mode"] = "terminal_missing"
    now = time.time()
    if existing_pid > 0 and _process_running(existing_pid) and not (is_recovery_request and not terminal_running):
        payload.update(
            {
                "spawn_pending": False,
                "attach_existing_terminal": attach_existing_terminal,
                "already_initialized": already_initialized,
                "interactive_worker_session_id": current_session_id,
                "interactive_mt5_target_session_id": target_session_id,
                "updated_at": now,
                "runtime_state": str(payload.get("runtime_state") or "bootstrapping_attached_terminal"),
            }
        )
        _write_json(active_path, payload)
        return {
            "worker_pid": existing_pid,
            "active_job_path": str(active_path),
            "runtime_state": str(payload.get("runtime_state") or "bootstrapping_attached_terminal"),
        }

    if not str(payload.get("runtime_owner_token") or "").strip():
        payload["runtime_owner_token"] = uuid.uuid4().hex
        try:
            payload["runtime_generation"] = int(payload.get("runtime_generation") or 0) + 1
        except Exception:
            payload["runtime_generation"] = 1
        payload["runtime_owner_issued_at"] = now

    payload.update(
        {
            "slot_id": str(slot_id),
            "profile_id": profile_id,
            "spawn_pending": True,
            "attach_existing_terminal": attach_existing_terminal,
            "already_initialized": already_initialized,
            "interactive_worker_requested_at": now,
            "interactive_worker_session_id": current_session_id,
            "interactive_mt5_target_session_id": target_session_id,
            "runtime_state": "interactive_worker_spawning",
            "updated_at": now,
        }
    )
    _write_json(active_path, payload)
    try:
        worker_pid = _spawn_runtime_worker_in_current_session(
            env,
            slot_id=slot_id,
            profile_id=profile_id,
            target_session_id=target_session_id,
            runtime_owner_token=str(payload.get("runtime_owner_token") or "").strip(),
            runtime_generation=payload.get("runtime_generation"),
        )
    except Exception as exc:
        payload.update(
            {
                "spawn_pending": False,
                "runtime_state": "fatal_interactive_worker_spawn_failed",
                "interactive_worker_error": str(exc),
            }
        )
        _write_json(active_path, payload)
        return {
            "error": f"interactive_worker_spawn_failed:{exc}",
            "active_job_path": str(active_path),
            "runtime_state": "fatal_interactive_worker_spawn_failed",
        }

    started_at = time.time()
    payload.update(
        {
            "pid": worker_pid,
            "worker_pid": worker_pid,
            "spawn_pending": False,
            "runtime_state": "bootstrapping_attached_terminal" if attach_existing_terminal else "bootstrapping",
            "attach_existing_terminal": attach_existing_terminal,
            "already_initialized": already_initialized,
            "force_spawn_terminal": bool(payload.get("force_spawn_terminal")),
            "force_cleanup_on_ipc_retry": bool(payload.get("force_cleanup_on_ipc_retry")),
            "force_templates_root": str(payload.get("force_templates_root") or ""),
            "mt5_recovery_mode": str(payload.get("mt5_recovery_mode") or ""),
            "interactive_worker_started_at": started_at,
            "started_at": started_at,
            "updated_at": started_at,
            "execution_bridge_owner": "worker_inline",
        }
    )
    _write_json(active_path, payload)
    return {
        "worker_pid": worker_pid,
        "active_job_path": str(active_path),
        "runtime_state": "bootstrapping_attached_terminal" if attach_existing_terminal else "bootstrapping",
    }


def _terminate_process(pid: object) -> None:
    try:
        pid_int = int(pid or 0)
    except Exception:
        return
    if pid_int <= 0:
        return
    try:
        import psutil

        proc = psutil.Process(pid_int)
        children = proc.children(recursive=True)
        for child in children:
            try:
                child.terminate()
            except Exception:
                pass
        proc.terminate()
        return
    except Exception:
        pass
    try:
        os.kill(pid_int, 15)
    except Exception:
        pass


def _verification_worker_log_path(env: RunnerEnv) -> Path:
    return (env.logs_dir / "interactive_verification_worker.log").resolve()


def _interactive_start_worker_log_path(env: RunnerEnv) -> Path:
    return (env.logs_dir / "interactive_start_worker.log").resolve()


def _active_job_path_for_launch_request(env: RunnerEnv, request: dict[str, Any]) -> Path:
    profile_id = str(request.get("profile_id") or request.get("account_id") or "").strip()
    return env.active_jobs_dir().resolve() / f"{profile_id}.json" if profile_id else Path()


def _active_job_worker_pid(path: Path) -> int:
    if not path or not path.is_file():
        return 0
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return 0
    try:
        return int(payload.get("pid") or 0) if isinstance(payload, dict) else 0
    except Exception:
        return 0


def _start_interactive_start_worker(env: RunnerEnv, slot_id: str, request: dict[str, Any]) -> tuple[int, str, str, str]:
    request = dict(request or {})
    active_job_path = _active_job_path_for_launch_request(env, request)
    active_job_path_text = str(active_job_path) if active_job_path else ""
    profile_id = str(request.get("profile_id") or request.get("account_id") or "").strip()
    if not profile_id:
        return 0, "profile_id_missing", "profile_id_missing", active_job_path_text
    if not active_job_path or not active_job_path.is_file():
        return 0, "active_job_missing", "active_job_missing", active_job_path_text

    existing_pid = _active_job_worker_pid(active_job_path)
    if existing_pid and _process_running(existing_pid):
        update_launch_request(
            env,
            slot_id,
            {
                "worker_pid": existing_pid,
                "worker_status": "running",
                "worker_attached_from": "active_job",
            },
        )
        return existing_pid, "running", "", active_job_path_text

    try:
        request_pid = int(request.get("worker_pid") or 0)
    except Exception:
        request_pid = 0
    if request_pid and _process_running(request_pid):
        return request_pid, "running", "", active_job_path_text

    enabled = str(os.getenv("START_BOT_INTERACTIVE_WORKER_ENABLED", "1")).strip().lower() in (
        "1",
        "true",
        "yes",
        "on",
    )
    if not enabled:
        return 0, "interactive_worker_disabled", "interactive_worker_disabled", active_job_path_text

    attempts = int(request.get("worker_start_attempts") or 0)
    if attempts >= 1 and request_pid:
        return 0, "worker_exited_before_response", "worker_exited_before_response", active_job_path_text

    log_path = _interactive_start_worker_log_path(env)
    log_path.parent.mkdir(parents=True, exist_ok=True)
    # This is the per-user bot worker/cmd process. It attaches to the existing slot MT5;
    # STOP_BOT terminates this worker so no bot can keep placing orders after the user turns it off.
    python = str(getattr(env, "worker_python", "") or sys.executable)
    cmd = [python, "-m", "runner.app.worker.bootstrap", str(slot_id), profile_id]
    proc_env = os.environ.copy()
    proc_env["RUNNER_SLOT_ID"] = str(slot_id)
    proc_env["RUNNER_PROFILE_ID"] = profile_id
    proc_env["RUNNER_START_SOURCE"] = "interactive_launch_request"
    proc_env["RUNNER_REQUIRE_INTERACTIVE_MT5_SESSION"] = "1"
    target_session_id = request.get("target_session_id")
    if target_session_id is not None:
        proc_env["RUNNER_MT5_TARGET_SESSION_ID"] = str(target_session_id)
    kwargs: dict[str, Any] = {}
    visible_console = str(os.getenv("START_BOT_VISIBLE_WORKER_CONSOLE", "1")).strip().lower() in (
        "1",
        "true",
        "yes",
        "on",
    )
    if os.name == "nt":
        # START_BOT owns a visible per-user bot cmd process. STOP_BOT kills this
        # worker process tree only; the existing slot MT5 terminal is preserved.
        kwargs["creationflags"] = (0x00000010 if visible_console else 0x00000008) | 0x00000200
    stdout_target: Any = None
    stderr_target: Any = None
    stream = None
    if not visible_console:
        stream = log_path.open("ab")
        stdout_target = stream
        stderr_target = stream
    try:
        proc = subprocess.Popen(
            cmd,
            cwd=str(APP.parents[1]),
            stdout=stdout_target,
            stderr=stderr_target,
            env=proc_env,
            **kwargs,
        )
    finally:
        if stream is not None:
            stream.close()
    worker_pid = int(proc.pid)
    try:
        confirm_sec = max(0.0, float(os.getenv("START_BOT_INTERACTIVE_WORKER_CONFIRM_SEC", "1.0") or 1.0))
    except Exception:
        confirm_sec = 1.0
    exit_code = None
    if confirm_sec > 0:
        time.sleep(confirm_sec)
        exit_code = proc.poll()
    if exit_code is not None:
        payload = _read_json(active_job_path)
        if payload:
            payload.update(
                {
                    "pid": worker_pid,
                    "worker_pid": worker_pid,
                    "spawn_pending": False,
                    "runtime_state": "fatal_interactive_worker_exited_before_ready",
                    "interactive_worker_error": "worker_exited_before_response",
                    "interactive_worker_exit_code": int(exit_code),
                    "updated_at": time.time(),
                }
            )
            _write_json(active_job_path, payload)
        update_launch_request(
            env,
            slot_id,
            {
                "worker_pid": worker_pid,
                "worker_started_at": time.time(),
                "worker_status": "exited",
                "worker_exit_code": int(exit_code),
                "worker_start_attempts": attempts + 1,
                "active_job_path": active_job_path_text,
            },
        )
        return 0, "worker_exited_before_response", "worker_exited_before_response", active_job_path_text
    update_launch_request(
        env,
        slot_id,
        {
            "worker_pid": worker_pid,
            "worker_started_at": time.time(),
            "worker_status": "started",
            "worker_start_attempts": attempts + 1,
            "active_job_path": active_job_path_text,
        },
    )
    return worker_pid, "started", "", active_job_path_text


def _start_verification_worker(env: RunnerEnv, job_id: str, request: dict[str, Any] | None = None) -> int:
    request = dict(request or {})
    try:
        expires_at = float(request.get("expires_at") or 0.0)
    except Exception:
        expires_at = 0.0
    if expires_at > 0.0:
        timeout_sec = max(1.0, expires_at - time.time())
    else:
        timeout_sec = max(
            1.0,
            float(getattr(env, "verification_subprocess_timeout_sec", 10.0) or 10.0)
            + float(getattr(env, "verification_warm_attach_timeout_sec", 5.0) or 5.0),
        )
    log_path = _verification_worker_log_path(env)
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with log_path.open("ab") as stream:
        proc = subprocess.Popen(
            [sys.executable, "-m", "runner.app.interactive_verification_worker", "--job-id", str(job_id)],
            cwd=str(APP.parents[1]),
            stdout=stream,
            stderr=stream,
        )
    update_verification_request(
        env,
        job_id,
        {
            "worker_pid": int(proc.pid),
            "worker_started_at": time.time(),
            "worker_deadline_at": time.time() + timeout_sec,
            "worker_status": "running",
        },
    )
    return int(proc.pid)


def _dedicated_template_verification_worker_enabled(env: RunnerEnv, request: dict[str, Any]) -> bool:
    if not bool(getattr(env, "template_verification_worker_enabled", False)):
        return False
    if not bool(getattr(env, "verification_use_template", False)):
        return False
    template_slot = str(getattr(env, "verification_template_slot_id", "template") or "template").strip().lower()
    bundle = dict((request or {}).get("bundle") or {})
    slot_id = str((request or {}).get("slot_id") or bundle.get("slot_id") or "").strip().lower()
    return bool(template_slot and slot_id == template_slot)


def _process_verification_requests(
    env: RunnerEnv,
    *,
    paused: bool,
    pause_reason: str,
    current_session_id: int | None,
    target_session_id: int | None,
) -> list[str]:
    pending = list_pending_verification_requests(env)
    if not pending:
        return []
    processed: list[str] = []
    session_allowed, session_error = _session_allows_mt5(current_session_id, target_session_id)
    for job_id, request in sorted(
        pending.items(),
        key=lambda item: (
            float((item[1] or {}).get("requested_at") or 0.0),
            str(item[0]),
        ),
    ):
        if paused or not session_allowed:
            write_verification_response(
                env,
                job_id,
                accepted=False,
                result={},
                error=session_error if not session_allowed else pause_reason or "warm_guard_paused",
                current_session_id=current_session_id,
                target_session_id=target_session_id,
            )
            clear_verification_request(env, job_id)
            processed.append(job_id)
            continue

        worker_pid = request.get("worker_pid")
        deadline_at = 0.0
        try:
            deadline_at = float(request.get("worker_deadline_at") or 0.0)
        except Exception:
            deadline_at = 0.0
        if deadline_at > 0.0 and time.time() >= deadline_at:
            _terminate_process(worker_pid)
            write_verification_response(
                env,
                job_id,
                accepted=True,
                result={
                    "account_id": str(request.get("account_id") or ""),
                    "slot_id": str(request.get("slot_id") or ""),
                    "runner_id": env.node_id,
                    "verified": False,
                    "reason": "interactive_verification_worker_timeout",
                    "phase": "interactive_verification_worker_timeout",
                },
                error="",
                current_session_id=current_session_id,
                target_session_id=target_session_id,
            )
            clear_verification_request(env, job_id)
            processed.append(f"{job_id}:timeout")
            continue
        if _process_running(worker_pid):
            processed.append(f"{job_id}:running")
            continue

        if _dedicated_template_verification_worker_enabled(env, request):
            update_verification_request(
                env,
                job_id,
                {
                    "template_worker_expected": True,
                    "template_worker_waiting_at": time.time(),
                    "worker_status": "waiting_for_template_worker",
                },
            )
            processed.append(f"{job_id}:template-worker")
            continue

        bundle = dict(request.get("bundle") or {})
        if not bundle:
            write_verification_response(
                env,
                job_id,
                accepted=True,
                result={
                    "account_id": str(request.get("account_id") or ""),
                    "slot_id": str(request.get("slot_id") or ""),
                    "runner_id": env.node_id,
                    "verified": False,
                    "reason": "verification_bundle_missing",
                    "phase": "verification_bundle_missing",
                },
                error="",
                current_session_id=current_session_id,
                target_session_id=target_session_id,
            )
            clear_verification_request(env, job_id)
            processed.append(job_id)
            continue

        pid = _start_verification_worker(env, job_id, request)
        processed.append(f"{job_id}:queued:{pid}")
    return processed


def _guard_cycle(
    env: RunnerEnv,
    *,
    selected_slots: list[str],
    last_repair_at: dict[str, float],
    missing_since: dict[str, float],
    shard_name: str,
    report_suffix: str,
    repair_batch: int,
    repair_cooldown_sec: float,
    stagger_sec: float,
    settle_sec: float,
    stable_sec: float,
    final_settle_sec: float,
    attempts: int,
) -> dict[str, Any]:
    observed_at = time.time()
    pause_file = _pause_path(report_suffix)
    paused = pause_file.is_file()
    current_session_id = _current_process_session_id()
    target_session_id = _policy_target_session_id([])
    pending_requests = list_pending_requests(env, selected_slots)
    requested_slots = sorted(pending_requests)
    pause_reason = ""
    session_allowed, session_error = _session_allows_mt5(current_session_id, target_session_id)
    if not session_allowed:
        paused = True
        pause_reason = session_error
    elif paused:
        try:
            pause_reason = pause_file.read_text(encoding="utf-8", errors="ignore").strip()
        except Exception:
            pause_reason = "pause_file_present"
    processed_verification_jobs = _process_verification_requests(
        env,
        paused=paused,
        pause_reason=pause_reason,
        current_session_id=current_session_id,
        target_session_id=target_session_id,
    )

    initial_report = build_report(
        env,
        slots=len(selected_slots),
        slot_ids=",".join(selected_slots),
        shard_name=shard_name,
        report_suffix=report_suffix,
    )
    initial_rows = list(initial_report.get("slots") or [])
    stale_bindings_cleared = _clear_stale_always_on_idle_bindings(
        env,
        initial_rows,
        selected_slots,
        observed_at=observed_at,
    )
    if stale_bindings_cleared:
        initial_report = build_report(
            env,
            slots=len(selected_slots),
            slot_ids=",".join(selected_slots),
            shard_name=shard_name,
            report_suffix=report_suffix,
        )
        initial_rows = list(initial_report.get("slots") or [])
    initial_row_map = {str(row.get("slot_id") or "").strip().lower(): dict(row) for row in initial_rows}
    initially_running = int(initial_report.get("running_slots") or 0)
    for slot_id in list(selected_slots):
        if slot_id in set(initial_report.get("missing_slots") or []):
            missing_since.setdefault(slot_id, observed_at)
        else:
            missing_since.pop(slot_id, None)
    candidates, skipped = _missing_repair_candidates(
        initial_rows,
        selected_slots,
        last_repair_at=last_repair_at,
        now=observed_at,
        cooldown_sec=repair_cooldown_sec,
    )
    requested_candidates, requested_rows = _requested_repair_candidates(
        pending_requests,
        initial_rows,
        selected_slots,
        skipped,
    )
    for slot_id, row in requested_rows.items():
        initial_row_map[slot_id.lower()] = row
    candidates = list(dict.fromkeys(list(requested_candidates) + list(candidates)))
    candidates = sorted(
        candidates,
        key=lambda slot_id: (
            0 if slot_id in pending_requests else 1,
            float(missing_since.get(slot_id) or observed_at),
            selected_slots.index(slot_id) if slot_id in selected_slots else 10**9,
        ),
    )

    repair_slots: list[str] = []
    repair_exit_code = 0
    if paused:
        for slot_id in candidates:
            skipped[slot_id] = "paused"
        candidates = []
    elif candidates:
        _mark_repair_candidates_degraded(env, candidates, initial_row_map, observed_at=observed_at)
        repair_slots = list(candidates[: _effective_repair_batch(len(candidates), repair_batch)])
        _mark_repair_started(env, repair_slots, observed_at=time.time())
        repair_exit_code = _run_repair(
            repair_slots,
            env=env,
            stagger_sec=stagger_sec,
            settle_sec=settle_sec,
            stable_sec=stable_sec,
            final_settle_sec=final_settle_sec,
            attempts=attempts,
        )
        repaired_at = time.time()
        for slot_id in repair_slots:
            last_repair_at[slot_id] = repaired_at

    final_report = build_report(
        env,
        slots=len(selected_slots),
        slot_ids=",".join(selected_slots),
        shard_name=shard_name,
        report_suffix=report_suffix,
    )
    final_running = int(final_report.get("running_slots") or 0)
    for slot_id in list(selected_slots):
        if slot_id in set(final_report.get("missing_slots") or []):
            missing_since.setdefault(slot_id, observed_at)
        else:
            missing_since.pop(slot_id, None)
    missing_after = list(final_report.get("missing_slots") or [])
    running_after = int(final_report.get("running_slots") or 0)
    if repair_slots:
        _mark_repair_finished(
            env,
            repair_slots,
            missing_after=missing_after,
            repair_exit_code=repair_exit_code,
            finished_at=time.time(),
        )
        recovered_slots = [slot_id for slot_id in repair_slots if repair_exit_code == 0 and slot_id.lower() not in {str(item).lower() for item in missing_after}]
        if recovered_slots:
            _publish_repair_health(env, recovered_slots, reason="warm_guard_slot_recovered")
        final_report = build_report(
            env,
            slots=len(selected_slots),
            slot_ids=",".join(selected_slots),
            shard_name=shard_name,
            report_suffix=report_suffix,
        )
        final_running = int(final_report.get("running_slots") or 0)
        missing_after = list(final_report.get("missing_slots") or [])
        running_after = int(final_report.get("running_slots") or 0)
    running_recovered_slots = _mark_running_recovered_slots(
        env,
        list(final_report.get("slots") or []),
        selected_slots,
        recovered_at=time.time(),
    )
    if running_recovered_slots:
        _publish_repair_health(env, running_recovered_slots, reason="warm_guard_running_slot_recovered")
        final_report = build_report(
            env,
            slots=len(selected_slots),
            slot_ids=",".join(selected_slots),
            shard_name=shard_name,
            report_suffix=report_suffix,
        )
        final_running = int(final_report.get("running_slots") or 0)
        missing_after = list(final_report.get("missing_slots") or [])
        running_after = int(final_report.get("running_slots") or 0)
    mql_surface_cleanup_count = _cleanup_warm_mql_surfaces(
        list(final_report.get("slots") or []),
        selected_slots,
    )
    report_path_value = str(
        suffixed_path(
            (APP.parents[1] / "logs" / "interactive_prewarm_report.json").resolve(),
            report_suffix,
        )
    )
    processed_runtime_requests: list[str] = []
    for slot_id, request in pending_requests.items():
        ready = slot_id not in missing_after
        error = ""
        worker_pid = 0
        worker_status = ""
        active_job_path_value = ""
        if paused:
            error = pause_reason or "warm_guard_paused"
        elif not ready and repair_slots and slot_id in repair_slots and repair_exit_code:
            error = f"repair_exit_code_{repair_exit_code}"
        elif ready and str((request or {}).get("request_type") or "").strip().lower() == "start_bot":
            worker_pid, worker_status, worker_error, active_job_path_value = _start_interactive_start_worker(
                env,
                slot_id,
                request,
            )
            if not worker_pid:
                ready = False
                error = worker_error or "interactive_start_worker_failed"
        write_launch_response(
            env,
            slot_id,
            accepted=not paused,
            ready=ready,
            running_slots_after=running_after,
            missing_slots_after=missing_after,
            report_path_value=report_path_value,
            error=error,
            current_session_id=current_session_id,
            target_session_id=target_session_id,
            request=request,
            worker_pid=worker_pid,
            worker_status=worker_status,
            active_job_path=active_job_path_value,
        )
        if ready:
            clear_launch_request(env, slot_id)
    _write_json(_warm_pool_report_path(report_suffix), final_report)
    status = {
        "runner_id": env.node_id,
        "guard_pid": os.getpid(),
        "shard_name": current_shard_name(shard_name),
        "report_suffix": current_report_suffix(report_suffix),
        "selected_slots": list(selected_slots),
        "observed_at": observed_at,
        "cycle_finished_at": time.time(),
        "requested_slots": requested_slots,
        "processed_verification_jobs": processed_verification_jobs,
        "processed_runtime_requests": processed_runtime_requests,
        "paused": paused,
        "pause_reason": pause_reason,
        "initial_running_slots": initially_running,
        "repair_candidates": candidates,
        "effective_repair_batch": _effective_repair_batch(len(candidates), repair_batch),
        "repair_slots": repair_slots,
        "repair_exit_code": repair_exit_code,
        "stale_bindings_cleared": stale_bindings_cleared,
        "running_recovered_slots": running_recovered_slots,
        "mql_surface_cleanup_count": mql_surface_cleanup_count,
        "skipped": skipped,
        "running_slots": final_running,
        "running_delta": final_running - initially_running,
        "missing_slots": list(final_report.get("missing_slots") or []),
        "missing_count": int(final_report.get("missing_count") or 0),
        "total_rss_mb": float(final_report.get("total_rss_mb") or 0.0),
        "total_private_mb": float(final_report.get("total_private_mb") or 0.0),
        "slots": list(final_report.get("slots") or []),
        "last_repair_at": {slot_id: float(ts) for slot_id, ts in sorted(last_repair_at.items())},
        "missing_since": {slot_id: float(ts) for slot_id, ts in sorted(missing_since.items())},
    }
    return status


def _sleep_between_guard_cycles(env: RunnerEnv, *, poll_sec: float, elapsed_sec: float, verification_wake_poll_sec: float) -> None:
    remaining = max(1.0, float(poll_sec) - float(elapsed_sec))
    wake_poll_sec = max(0.1, min(float(verification_wake_poll_sec), remaining))
    deadline = time.monotonic() + remaining
    while time.monotonic() < deadline:
        if list_pending_verification_requests(env) or list_pending_requests(env):
            return
        time.sleep(min(wake_poll_sec, max(0.0, deadline - time.monotonic())))


def main() -> int:
    load_env()
    ensure_required_env()
    env = RunnerEnv()

    parser = argparse.ArgumentParser(description="Guard idle warm MT5 slots and re-prewarm crashed terminals.")
    parser.add_argument("--slots", type=int, default=int(env.max_slots), help="Number of slots to watch.")
    parser.add_argument("--slot-ids", default="", help="Comma-separated explicit slot ids, e.g. slot_01,slot_03,5")
    parser.add_argument("--shard-name", default="", help="Optional shard name for product multi-session partitioning.")
    parser.add_argument("--report-suffix", default="", help="Optional suffix for per-shard guard/report files.")
    parser.add_argument("--poll-sec", type=float, default=2.0, help="Seconds between guard scans.")
    parser.add_argument(
        "--verification-wake-poll-sec",
        type=float,
        default=0.1,
        help="During the guard sleep window, wake early when an interactive verification or launch request appears.",
    )
    parser.add_argument("--repair-batch", type=int, default=1, help="Maximum missing warm slots to repair per cycle.")
    parser.add_argument("--repair-cooldown-sec", type=float, default=5.0, help="Per-slot cooldown before retrying repair.")
    parser.add_argument("--stagger-sec", type=float, default=1.0, help="Pause between slot launches during repair.")
    parser.add_argument("--settle-sec", type=float, default=2.0, help="Wait after slot launch before checking liveness.")
    parser.add_argument("--stable-sec", type=float, default=5.0, help="Extra stability window for repaired slots before they count as healthy.")
    parser.add_argument("--final-settle-sec", type=float, default=2.0, help="Wait after repair batch before final liveness check.")
    parser.add_argument("--attempts", type=int, default=2, help="Launch attempts per repaired slot.")
    parser.add_argument("--once", action="store_true", help="Run one guard cycle and exit.")
    args = parser.parse_args()

    effective_slot_ids = str(args.slot_ids or ",".join(list(getattr(env, "session_shard_slot_ids", []) or [])))
    selected_slots = _selected_slot_names(int(env.max_slots), int(args.slots), effective_slot_ids)
    last_repair_at: dict[str, float] = {}
    missing_since: dict[str, float] = {}
    shard_name = str(args.shard_name or "")
    report_suffix = str(args.report_suffix or "")
    status_file = _status_path(report_suffix)
    history_file = _history_path(report_suffix)

    if not selected_slots:
        _write_json(
            status_file,
            {
                "runner_id": env.node_id,
                "guard_pid": os.getpid(),
                "selected_slots": [],
                "observed_at": time.time(),
                "cycle_finished_at": time.time(),
                "paused": False,
                "pause_reason": "",
                "repair_candidates": [],
                "repair_slots": [],
                "repair_exit_code": 0,
                "skipped": {},
                "running_slots": 0,
                "missing_slots": [],
                "missing_count": 0,
                "slots": [],
                "error": "no_selected_slots",
                "fatal_error": "no_selected_slots",
                "missing_since": {},
            },
        )
        return 1

    while True:
        loop_started = time.monotonic()
        try:
            status = _guard_cycle(
                env,
                selected_slots=selected_slots,
                last_repair_at=last_repair_at,
                missing_since=missing_since,
                shard_name=shard_name,
                report_suffix=report_suffix,
                repair_batch=max(1, int(args.repair_batch)),
                repair_cooldown_sec=max(1.0, float(args.repair_cooldown_sec)),
                stagger_sec=max(0.1, float(args.stagger_sec)),
                settle_sec=max(0.1, float(args.settle_sec)),
                stable_sec=max(0.0, float(args.stable_sec)),
                final_settle_sec=max(0.1, float(args.final_settle_sec)),
                attempts=max(1, int(args.attempts)),
            )
        except Exception as exc:
            status = {
                "runner_id": env.node_id,
                "guard_pid": os.getpid(),
                "selected_slots": list(selected_slots),
                "observed_at": time.time(),
                "cycle_finished_at": time.time(),
                "paused": _pause_path(report_suffix).is_file(),
                "pause_reason": "",
                "repair_candidates": [],
                "repair_slots": [],
                "repair_exit_code": 1,
                "skipped": {},
                "running_slots": 0,
                "missing_slots": [],
                "missing_count": 0,
                "slots": [],
                "error": f"{type(exc).__name__}:{exc}",
                "fatal_error": f"{type(exc).__name__}:{exc}",
                "last_repair_at": {slot_id: float(ts) for slot_id, ts in sorted(last_repair_at.items())},
                "missing_since": {slot_id: float(ts) for slot_id, ts in sorted(missing_since.items())},
            }

        _write_json(status_file, status)
        _append_jsonl(history_file, status)
        print(
            "[warm-guard] running=%s missing=%s repaired=%s delta=%s paused=%s"
            % (
                status.get("running_slots"),
                status.get("missing_count"),
                ",".join(status.get("repair_slots") or []) or "-",
                status.get("running_delta"),
                "yes" if status.get("paused") else "no",
            )
        )

        if args.once:
            return int(status.get("repair_exit_code") or 0)

        elapsed = time.monotonic() - loop_started
        _sleep_between_guard_cycles(
            env,
            poll_sec=float(args.poll_sec),
            elapsed_sec=elapsed,
            verification_wake_poll_sec=float(args.verification_wake_poll_sec),
        )


if __name__ == "__main__":
    raise SystemExit(main())
