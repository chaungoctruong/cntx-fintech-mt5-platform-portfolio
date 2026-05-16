from __future__ import annotations

from typing import Any

try:
    import psutil
except Exception:  # pragma: no cover - psutil is a runtime dependency, but keep a safe fallback.
    psutil = None


INTERACTIVE_BOOTSTRAP_STATES = {
    "bootstrapping",
    "interactive_mt5_pending",
    "interactive_worker_pending_clean_slot",
    "interactive_worker_spawning",
    "bootstrapping_attached_terminal",
    "preparing",
    "spawn_pending_attached_terminal",
    "starting_from_prepared",
}


def _pid(value: Any) -> int:
    try:
        return int(value or 0)
    except Exception:
        return 0


def _parent_pid(pid: int) -> int:
    pid_int = _pid(pid)
    if pid_int <= 0:
        return 0
    if psutil is not None:
        try:
            return int(psutil.Process(pid_int).ppid() or 0)
        except Exception:
            return 0
    return 0


def _is_direct_child_pid(*, child_pid: int, parent_pid: int) -> bool:
    child_pid_int = _pid(child_pid)
    parent_pid_int = _pid(parent_pid)
    if child_pid_int <= 0 or parent_pid_int <= 0 or child_pid_int == parent_pid_int:
        return False
    return _parent_pid(child_pid_int) == parent_pid_int


def active_job_pid_matches_current_process(data: dict[str, Any], *, my_pid: int) -> bool:
    """Return whether the current worker matches the active-job owner PID.

    On Windows Python 3.14 venvs, ``.venv\\Scripts\\python.exe`` is a launcher
    process that stays alive while the real interpreter runs as its child. The
    orchestrator records the launcher PID from ``Popen.pid``; worker code sees
    the child PID from ``os.getpid()``. Treat that direct child as the same
    runtime owner, while still preserving the launcher PID for process-tree stop.
    """
    my_pid_int = _pid(my_pid)
    if my_pid_int <= 0:
        return False

    recorded_pid_int = _pid(data.get("pid"))
    runtime_worker_pid_int = _pid(data.get("runtime_worker_pid"))
    worker_pid_int = _pid(data.get("worker_pid"))
    launcher_pid_int = _pid(data.get("launcher_pid")) or recorded_pid_int

    if recorded_pid_int <= 0 and runtime_worker_pid_int <= 0 and worker_pid_int <= 0 and launcher_pid_int <= 0:
        return True
    if my_pid_int in {recorded_pid_int, runtime_worker_pid_int, worker_pid_int, launcher_pid_int}:
        return True
    if _is_direct_child_pid(child_pid=my_pid_int, parent_pid=recorded_pid_int):
        return True
    if launcher_pid_int != recorded_pid_int and _is_direct_child_pid(child_pid=my_pid_int, parent_pid=launcher_pid_int):
        return True
    if worker_pid_int not in {recorded_pid_int, launcher_pid_int} and _is_direct_child_pid(
        child_pid=my_pid_int,
        parent_pid=worker_pid_int,
    ):
        return True
    return False


def _slot_key(value: Any) -> str:
    return str(value or "").strip().lower().replace("-", "_")


def _owner_token(value: Any) -> str:
    return str(value or "").strip()


def _runtime_generation(value: Any) -> int:
    try:
        return int(value or 0)
    except Exception:
        return 0


def can_update_active_job_from_worker(
    data: dict[str, Any],
    *,
    profile_id: str,
    slot_id: str = "",
    my_pid: int,
    runtime_owner_token: str = "",
    runtime_generation: Any = None,
) -> tuple[bool, int, bool]:
    """Return whether this worker may update an active job file.

    Interactive handoff starts a visible-session Python launcher, which may then
    chain into the actual runtime Python process. The active job initially stores
    the launcher PID, so the child worker must be allowed to advance the state to
    running/fatal without stealing the launcher PID used for process-tree stop.
    """
    recorded_pid = data.get("pid")
    recorded_pid_int = _pid(recorded_pid)

    recorded_token = _owner_token(data.get("runtime_owner_token"))
    supplied_token = _owner_token(runtime_owner_token)
    if recorded_token and recorded_token != supplied_token:
        return False, recorded_pid_int, True

    recorded_generation = _runtime_generation(data.get("runtime_generation"))
    supplied_generation = _runtime_generation(runtime_generation)
    if recorded_generation > 0 and supplied_generation <= 0:
        return False, recorded_pid_int, True
    if recorded_generation > 0 and supplied_generation > 0 and recorded_generation != supplied_generation:
        return False, recorded_pid_int, True

    my_pid_int = _pid(my_pid)
    if active_job_pid_matches_current_process(data, my_pid=my_pid_int):
        return True, recorded_pid_int, bool(recorded_pid_int > 0 and recorded_pid_int != my_pid_int)

    data_profile = str(data.get("profile_id") or profile_id or "").strip()
    if profile_id and data_profile and data_profile != profile_id:
        return False, recorded_pid_int, True

    wanted_slot = _slot_key(slot_id)
    data_slot = _slot_key(data.get("slot_id"))
    if wanted_slot and data_slot and wanted_slot != data_slot:
        return False, recorded_pid_int, True

    runtime_state = str(data.get("runtime_state") or "").strip().lower()
    interactive = bool(data.get("attach_existing_terminal") or data.get("already_initialized"))
    if interactive or runtime_state in INTERACTIVE_BOOTSTRAP_STATES:
        return True, recorded_pid_int, True

    return False, recorded_pid_int, True


def preserve_launcher_pid_on_foreign_update(
    data: dict[str, Any],
    *,
    my_pid: int,
    recorded_pid: int,
    foreign_owner: bool,
) -> None:
    if not foreign_owner:
        if recorded_pid <= 0:
            data["pid"] = int(my_pid or 0)
        return
    data.setdefault("launcher_pid", recorded_pid)
    data["runtime_worker_pid"] = int(my_pid or 0)
    data["worker_pid"] = int(my_pid or 0)
