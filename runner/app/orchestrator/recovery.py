from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any

try:
    from shared.event_contract import normalize_slot_id as _normalize_slot_id
except Exception:
    from runner.app.shared.event_contract import normalize_slot_id as _normalize_slot_id

try:
    import psutil
except ImportError:
    psutil = None


_INTENTIONAL_STOP_TYPES = {
    "stop_bot",
    "soft_detach",
    "disconnect_account",
    "disconnect",
    "delete_profile",
    "profile_purge",
    "remove_profile",
    "unlink",
    "purge_profile",
}
_FATAL_RECOVERY_STATES = {"fatal_error", "fatal_auth_error", "fatal_login_error", "fatal_prepare_error"}


def _read_json_file(path: Path) -> dict[str, Any]:
    with open(path, "r", encoding="utf-8") as fp:
        data = json.load(fp)
    return data if isinstance(data, dict) else {}


def _job_cmd_type(job: dict[str, Any]) -> str:
    return str(job.get("cmd_type") or "").strip().lower()
def _job_age_sec(path: Path, job: dict[str, Any]) -> float:
    for key in ("started_at", "spawn_requested_at", "created_at", "ts"):
        value = job.get(key)
        if value in (None, ""):
            continue
        try:
            return max(0.0, time.time() - float(value))
        except Exception:
            continue
    try:
        return max(0.0, time.time() - float(path.stat().st_mtime))
    except Exception:
        return 999999.0


def _terminal_status(terminal_path: str) -> bool | None:
    tp = str(terminal_path or "").strip().lower()
    if not tp:
        return False
    if psutil is None:
        return None
    try:
        for proc in psutil.process_iter(["name", "cmdline"]):
            try:
                if str(proc.info.get("name") or "").lower() != "terminal64.exe":
                    continue
                cmdline = " ".join(proc.info.get("cmdline") or [])
                if tp in cmdline.lower():
                    return True
            except Exception:
                continue
    except Exception:
        return False
    return False


def _has_intentional_stop(env, profile_id: str) -> bool:
    pending_dir = env.pending_jobs_dir().resolve()
    if not pending_dir.is_dir():
        return False
    for fp in pending_dir.iterdir():
        if not fp.is_file() or fp.suffix.lower() != ".json":
            continue
        try:
            data = _read_json_file(fp)
        except Exception:
            continue
        if str(data.get("profile_id") or "").strip() != profile_id:
            continue
        if _job_cmd_type(data) in _INTENTIONAL_STOP_TYPES:
            return True
    return False


def _has_recent_intentional_stop(state: dict[str, Any], profile_id: str) -> bool:
    markers = state.get("intentional_stop_until")
    if not isinstance(markers, dict):
        return False
    try:
        until_ts = float(markers.get(profile_id) or 0.0)
    except Exception:
        until_ts = 0.0
    if until_ts <= 0.0:
        return False
    if time.monotonic() <= until_ts:
        return True
    try:
        markers.pop(profile_id, None)
    except Exception:
        pass
    return False


def _write_json_file(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with open(tmp, "w", encoding="utf-8") as fp:
        json.dump(data, fp, ensure_ascii=False)
    os.replace(str(tmp), str(path))


def _kill_terminal_for_job(terminal_path: str) -> None:
    tp = str(terminal_path or "").strip()
    if not tp:
        return
    try:
        slot_dir = str(Path(tp).parent.resolve())
    except Exception:
        return
    try:
        from worker.mt5_surgeon import kill_existing_terminal
    except Exception:
        try:
            from runner.app.worker.mt5_surgeon import kill_existing_terminal
        except Exception:
            return
    try:
        kill_existing_terminal(slot_dir)
    except Exception:
        pass


def recover_mt5_jobs_once(env, mgr, log, state: dict[str, Any]) -> int:
    """Rescue active jobs whose worker or MT5 terminal died unexpectedly."""
    if str(os.getenv("MT5_AUTO_RECOVERY", "1")).strip().lower() not in ("1", "true", "yes", "on"):
        return 0

    spacing_sec = max(5.0, float(os.getenv("MT5_AUTO_RECOVERY_SPACING_SEC", "5") or 5.0))
    min_age_sec = max(10.0, float(os.getenv("MT5_AUTO_RECOVERY_MIN_AGE_SEC", "15") or 15.0))
    now = time.monotonic()
    next_global = float(state.get("next_global_ts", 0.0) or 0.0)
    if now < next_global:
        return 0

    active_dir = env.active_jobs_dir().resolve()
    if not active_dir.is_dir():
        return 0

    candidates: list[tuple[float, str, str, dict[str, Any], str]] = []
    for fp in sorted(active_dir.iterdir()):
        if not fp.is_file() or fp.suffix.lower() != ".json":
            continue
        try:
            job = _read_json_file(fp)
        except Exception:
            continue
        cmd_type = _job_cmd_type(job)
        if cmd_type not in {"start_bot", "prepare_account"}:
            continue
        profile_id = str(job.get("profile_id") or fp.stem).strip() or fp.stem
        if fp.stem != profile_id:
            continue
        if _has_intentional_stop(env, profile_id):
            continue
        if _has_recent_intentional_stop(state, profile_id):
            continue
        runtime_state = str(job.get("runtime_state") or "").strip().lower()
        if runtime_state in {"detaching", "detached", "stopping", "stopped"}:
            continue
        if runtime_state in _FATAL_RECOVERY_STATES:
            continue
        try:
            fatal_block_until = float(job.get("fatal_recovery_block_until") or 0.0)
        except Exception:
            fatal_block_until = 0.0
        if fatal_block_until > time.time():
            continue

        age_sec = _job_age_sec(fp, job)
        if age_sec < min_age_sec:
            continue

        pid = 0
        try:
            pid = int(job.get("pid") or 0)
        except Exception:
            pid = 0

        slot_id = _normalize_slot_id(job.get("slot_id"))
        terminal_path = str(job.get("terminal_path") or "").strip()
        worker_alive = mgr.is_process_running(pid)
        terminal_alive = _terminal_status(terminal_path)
        if terminal_alive is None:
            continue

        if terminal_alive:
            continue

        if not worker_alive:
            reason = "worker_and_terminal_missing"
        else:
            reason = "terminal_missing"

        candidates.append((age_sec, profile_id, slot_id, {**job, "_file": str(fp)}, reason))

    if not candidates:
        return 0

    candidates.sort(key=lambda item: (item[0], item[1]))
    _, profile_id, slot_id, job, reason = candidates[0]
    fp = Path(str(job.pop("_file")))
    pid = 0
    try:
        pid = int(job.get("pid") or 0)
    except Exception:
        pid = 0
    terminal_path = str(job.get("terminal_path") or "").strip()

    state["next_global_ts"] = now + spacing_sec
    log.warning(
        "[AUTO_RECOVERY] profile_id=%s slot_id=%s reason=%s worker_pid=%s terminal=%s",
        profile_id,
        slot_id,
        reason,
        pid,
        terminal_path,
    )

    if pid > 0 and mgr.is_process_running(pid):
        try:
            mgr.stop_by_profile(profile_id, slot_id_override=slot_id, pid_override=pid)
        except Exception as e:
            log.debug("[AUTO_RECOVERY] stop_by_profile err profile_id=%s err=%s", profile_id, e)
    else:
        try:
            mgr.forget_profile(profile_id)
        except Exception:
            pass

    _kill_terminal_for_job(terminal_path)
    time.sleep(1.0)

    rescue_ts = time.time()
    job.update(
        {
            "pid": 0,
            "worker_pid": 0,
            "launcher_pid": 0,
            "runtime_worker_pid": 0,
            "spawn_pending": True,
            "spawn_requested_at": rescue_ts,
            "runtime_state": "rescue_pending",
            "rescue_reason": reason,
            "rescue_requested_at": rescue_ts,
            "rescue_count": int(job.get("rescue_count") or 0) + 1,
        }
    )
    try:
        _write_json_file(fp, job)
    except Exception as e:
        log.warning("[AUTO_RECOVERY] failed to stage rescue profile_id=%s err=%s", profile_id, e)
        return 0

    new_pid = mgr.spawn_worker(slot_id, profile_id)
    if not new_pid:
        log.warning("[AUTO_RECOVERY] spawn failed profile_id=%s slot_id=%s reason=%s", profile_id, slot_id, reason)
        return 0

    job.update(
        {
            "pid": new_pid,
            "worker_pid": new_pid,
            "launcher_pid": new_pid,
            "started_at": time.time(),
            "spawn_pending": False,
            "runtime_state": "bootstrapping",
            "rescue_applied_at": time.time(),
        }
    )
    try:
        _write_json_file(fp, job)
    except Exception as e:
        log.debug("[AUTO_RECOVERY] failed to persist new pid profile_id=%s err=%s", profile_id, e)

    log.info(
        "[AUTO_RECOVERY] restarted profile_id=%s slot_id=%s pid=%s reason=%s",
        profile_id,
        slot_id,
        new_pid,
        reason,
    )
    return 1
