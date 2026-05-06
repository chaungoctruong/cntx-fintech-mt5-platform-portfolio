from __future__ import annotations

from typing import Any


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
    try:
        recorded_pid_int = int(recorded_pid) if recorded_pid is not None else 0
    except Exception:
        recorded_pid_int = 0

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

    if recorded_pid_int <= 0 or recorded_pid_int == int(my_pid or 0):
        return True, recorded_pid_int, False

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
