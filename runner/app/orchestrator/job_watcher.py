"""MANDATORY: Read repository-root AGENTS.md before editing architecture, orchestration flow, slot binding, or execution behavior."""

from __future__ import annotations

import json
import os
import sys
import threading
import time
from pathlib import Path
from typing import Any

try:
    import requests
except ImportError:
    requests = None

try:
    import redis as redis_lib
except ImportError:
    redis_lib = None

_app = Path(__file__).resolve().parents[1]
if str(_app) not in sys.path:
    sys.path.insert(0, str(_app))

try:
    from interactive_mt5_handoff import interactive_ready_slots, load_launch_response, write_launch_request
    from runner_live_status import _current_process_session_id, _policy_target_session_id, _session_is_allowed
    from shared.config import load_env, ensure_required_env, RunnerEnv
    from shared.event_contract import _UNSET, build_event, normalize_slot_id as _normalize_slot_id
    from shared.logger import get_orchestrator_logger
    from engine_loader import get_available_bot_codes
    from orchestrator.process_manager import ProcessManager
    from orchestrator.recovery import recover_mt5_jobs_once
except Exception:
    from runner.app.interactive_mt5_handoff import interactive_ready_slots, load_launch_response, write_launch_request
    from runner.app.runner_live_status import _current_process_session_id, _policy_target_session_id, _session_is_allowed
    from runner.app.shared.config import load_env, ensure_required_env, RunnerEnv
    from runner.app.shared.event_contract import _UNSET, build_event, normalize_slot_id as _normalize_slot_id
    from runner.app.shared.logger import get_orchestrator_logger
    from runner.app.engine_loader import get_available_bot_codes
    from runner.app.orchestrator.process_manager import ProcessManager
    from runner.app.orchestrator.recovery import recover_mt5_jobs_once

load_env()
ensure_required_env()
_env = RunnerEnv()
_env.pending_jobs_dir().mkdir(parents=True, exist_ok=True)
_env.active_jobs_dir().mkdir(parents=True, exist_ok=True)
_env.logs_dir.mkdir(parents=True, exist_ok=True)

log = get_orchestrator_logger(_env.logs_dir)
mgr = ProcessManager(_env, log)

if getattr(_env, "idle_template_mode", False):
    log.info("[IDLE_TEMPLATE_MODE] enabled - clean idle-template cleanup after detach/stop")
if getattr(_env, "disable_warm_standby", False):
    log.info("[DISABLE_WARM_STANDBY] enabled â€” no idle MT5 warm workers / rehydrate skipped")
if getattr(_env, "kill_terminal_on_stop", False):
    log.info("[TERMINAL_KILL_CLEANUP] RUNNER_KILL_SLOT_TERMINAL_ON_STOP=1 -> stop_bot uses exact slot terminal cleanup")

try:
    if getattr(_env, "disable_warm_standby", False):
        log.info("[DISABLE_WARM_STANDBY] skipping warm_registry rehydrate on startup")
    else:
        _rh = mgr.rehydrate_warm_from_registry(_env.max_slots)
        if _rh:
            log.info("[WARM_POOL] rehydrated %s warm slot(s) from warm_registry on startup", _rh)
except Exception as _e:
    log.debug("warm rehydrate skipped: %s", _e)

_warm_fail_cooldown: dict[str, float] = {}
_cooldown_lock = threading.Lock()
_recovery_state: dict[str, Any] = {"next_global_ts": 0.0, "intentional_stop_until": {}, "self_heal_log_ts": {}}
_ACCOUNT_GUARD_STOP_COOLDOWN_SEC = max(
    60.0,
    float(os.getenv("ACCOUNT_GUARD_STOP_COOLDOWN_SEC", "300") or 300.0),
)

# --- GLOBAL REDIS CLIENT (Chá»‘ng rÃ² rá»‰ bá»™ nhá»›/káº¹t Port) ---
_redis_client = None

def _get_redis_client():
    global _redis_client
    if _redis_client is None and redis_lib is not None:
        _redis_client = redis_lib.from_url(_env.redis_url, decode_responses=True)
    return _redis_client
def _terminal_path(slot_id: str) -> str:
    base = (_env.mt5_instances_dir or "").strip()
    if not base:
        base = str(Path(__file__).resolve().parents[2] / "engineer" / "slots")
    norm = _normalize_slot_id(slot_id)
    return str(Path(base).resolve() / norm / "terminal64.exe")


def _mt5_slot_roots() -> list[Path]:
    roots: list[Path] = []
    base = (_env.mt5_instances_dir or "").strip()
    if base:
        try:
            roots.append(Path(base).resolve())
        except Exception:
            pass
    try:
        roots.append((Path(__file__).resolve().parents[2] / "engineer" / "slots").resolve())
    except Exception:
        pass
    deduped: list[Path] = []
    seen: set[str] = set()
    for root in roots:
        key = str(root).lower()
        if key in seen:
            continue
        seen.add(key)
        deduped.append(root)
    return deduped


def _interactive_mt5_handoff_required(slot_id: str = "") -> bool:
    if not bool(getattr(_env, "interactive_mt5_handoff_enabled", True)):
        return False
    current_session_id = _current_process_session_id()
    target_session_id = _policy_target_session_id(_mt5_slot_roots())
    if current_session_id is None or int(current_session_id) <= 0:
        return True
    if target_session_id is None:
        return False
    return not _session_is_allowed(current_session_id, target_session_id)


def _reserved_pending_slots(*, exclude_profile_id: str = "") -> set[str]:
    reserved: set[str] = set()
    pending_dir = _env.pending_jobs_dir().resolve()
    for path in pending_dir.glob("*.json"):
        if not path.is_file() or path.suffix.lower() != ".json":
            continue
        try:
            payload = _read_json_file(path)
        except Exception:
            continue
        if _job_cmd_type(payload) not in {"start_bot", "prepare_account"}:
            continue
        profile_id = str(payload.get("profile_id") or path.stem).strip()
        if exclude_profile_id and profile_id == exclude_profile_id:
            continue
        slot_id = _normalize_slot_id(payload.get("slot_id"))
        if slot_id:
            reserved.add(slot_id)
    return reserved


def _interactive_ready_slots() -> list[str]:
    slots = interactive_ready_slots(_env)
    now = time.monotonic()
    with _cooldown_lock:
        return [slot_id for slot_id in slots if now > _warm_fail_cooldown.get(slot_id, 0)]


def _maybe_kill_slot_terminal(terminal_path: str, reason: str) -> None:
    """Kill only the exact slot terminal path when clean-slot policy is enabled."""
    tp = (terminal_path or "").strip()
    if not tp:
        return
    try:
        from runner.app.shared.terminal_process import kill_exact_terminal_path, terminal_pids_for_path

        killed_pids = kill_exact_terminal_path(tp)
        remaining_pids = terminal_pids_for_path(tp)
        log.info(
            "[SLOT_TERMINAL_KILL] source=job_watcher reason=%s terminal_path=%s killed_pids=%s remaining_pids=%s",
            reason,
            tp,
            killed_pids,
            remaining_pids,
        )
    except Exception as exc:
        log.warning("[SLOT_TERMINAL_KILL_FAILED] source=job_watcher reason=%s terminal_path=%s err=%s", reason, tp, exc)


def _csv_slot_set(value: Any) -> set[str]:
    if value is None:
        return set()
    if isinstance(value, (list, tuple, set)):
        raw_items = value
    else:
        raw_items = str(value or "").replace(";", ",").split(",")
    return {_normalize_slot_id(str(item).strip()) for item in raw_items if _normalize_slot_id(str(item).strip())}


def _disabled_user_slots() -> set[str]:
    disabled: set[str] = set()
    for attr in ("disabled_slot_ids", "manual_disabled_slot_ids", "excluded_slot_ids"):
        disabled.update(_csv_slot_set(getattr(_env, attr, "")))
    for env_name in (
        "RUNNER_DISABLED_SLOT_IDS",
        "DISABLED_SLOT_IDS",
        "SESSION_DISABLED_SLOT_IDS",
        "EXCLUDED_SLOT_IDS",
    ):
        disabled.update(_csv_slot_set(os.getenv(env_name, "")))
    # Current go-live policy: slot_03 is manually disabled and must not receive users.
    if os.getenv("RUNNER_ALLOW_SLOT_03", "0").strip().lower() not in {"1", "true", "yes", "on"}:
        disabled.add("slot_03")
    return disabled


def _capacity_slot_set() -> set[str]:
    configured = _csv_slot_set(getattr(_env, "session_shard_slot_ids", ""))
    if configured:
        return configured - _disabled_user_slots()
    try:
        max_slots = int(getattr(_env, "max_slots", 0) or 0)
    except Exception:
        max_slots = 0
    return {f"slot_{idx:02d}" for idx in range(1, max_slots + 1)} - _disabled_user_slots()


def _slot_worker_clean_for_new_user(slot_id: str, *, exclude_profile_id: str = "") -> tuple[bool, str]:
    target = _normalize_slot_id(slot_id)
    exclude = str(exclude_profile_id or "").strip()
    try:
        active_files = list(_env.active_jobs_dir().resolve().glob("*.json"))
    except Exception:
        active_files = []
    for active_path in active_files:
        profile_id = active_path.stem
        if exclude and profile_id == exclude:
            continue
        try:
            active_job = _read_json_file(active_path)
        except Exception:
            continue
        if _normalize_slot_id(active_job.get("slot_id")) != target:
            continue
        try:
            pid_int = int(active_job.get("pid") or 0)
        except Exception:
            pid_int = 0
        if pid_int > 0 and mgr.is_process_running(pid_int):
            return False, f"slot_has_live_worker:{profile_id}:{pid_int}"
        if _active_job_in_spawn_grace(active_job, active_path):
            return False, f"slot_has_spawn_pending:{profile_id}"
    return True, ""


def _slot_terminal_process_count(slot_id: str) -> int:
    try:
        import psutil
    except Exception:
        return 0
    try:
        target = str(Path(_terminal_path(slot_id)).resolve()).casefold()
    except Exception:
        target = str(_terminal_path(slot_id) or "").strip().casefold()
    if not target:
        return 0
    count = 0
    for proc in psutil.process_iter(attrs=["name", "exe"]):
        try:
            if str(proc.info.get("name") or "").casefold() != "terminal64.exe":
                continue
            exe = str(proc.info.get("exe") or "").strip()
            if exe and exe.casefold() == target:
                count += 1
        except Exception:
            continue
    return count


def _slot_accepts_user_job(slot_id: str, *, exclude_profile_id: str = "") -> tuple[bool, str]:
    norm = _normalize_slot_id(slot_id)
    if not norm:
        return False, "slot_id_missing"
    allowed = _capacity_slot_set()
    if norm not in allowed:
        return False, "slot_not_in_user_capacity"
    if mgr.is_slot_unhealthy(norm):
        return False, "slot_unhealthy"
    clean, reason = _slot_worker_clean_for_new_user(norm, exclude_profile_id=exclude_profile_id)
    if not clean:
        return False, reason
    if os.getenv("RUNNER_REQUIRE_READY_SLOT_TERMINAL", "1").strip().lower() in {"1", "true", "yes", "on"}:
        terminal_count = _slot_terminal_process_count(norm)
        if terminal_count <= 0:
            return False, "slot_terminal_not_ready"
        if terminal_count > 1:
            return False, f"slot_terminal_duplicate_processes:{terminal_count}"
    return True, ""


def _push_event(evt: dict) -> None:
    if not redis_lib:
        return

    payload = dict(evt or {})
    event_name = str(payload.get("event") or payload.get("event_type") or "").strip() or "telemetry_update"
    try:
        extra = dict(payload)
        status = extra.pop("status") if "status" in extra else _UNSET
        reason = extra.pop("reason") if "reason" in extra else _UNSET
        error = extra.pop("error") if "error" in extra else _UNSET
        message = extra.pop("message") if "message" in extra else _UNSET
        extra.pop("event", None)
        extra.pop("event_type", None)
        payload = build_event(
            payload,
            event_name,
            node_id=_env.node_id,
            slot_id=payload.get("slot_id"),
            cmd_type=str(payload.get("cmd_type") or ""),
            created_at=payload.get("created_at"),
            status=status,
            reason=reason,
            error=error,
            message=message,
            extra=extra,
        )
        r = _get_redis_client()
        r.xadd(_env.event_stream_key, {"payload": json.dumps(payload)}, maxlen=100000)
    except Exception as e:
        log.warning("Push event failed: %s", e)


_heartbeat_last_report_warn = 0.0
_HEARTBEAT_REPORT_WARN_INTERVAL_SEC = 120.0
_heartbeat_last_ok_log = 0.0
_HEARTBEAT_OK_LOG_INTERVAL_SEC = max(60.0, float(os.getenv("NODES_REPORT_OK_LOG_INTERVAL_SEC", "600") or 600.0))


def _heartbeat_loop() -> None:
    global _heartbeat_last_report_warn, _heartbeat_last_ok_log
    while True:
        try:
            if requests and _env.backend_url:
                active = _env.active_jobs_dir()
                current = sum(1 for x in active.iterdir() if x.suffix == ".json" and x.is_file())
                available_bots = get_available_bot_codes()
                if not available_bots:
                    log.warning("Node heartbeat: available_bots empty (engineer_dir scan returned none)")
                body = {
                    "node_id": _env.node_id,
                    "current_slots": current,
                    "max_slots": _env.max_slots,
                    "status": "ONLINE",
                    "available_bots": available_bots,
                }
                headers = {"X-API-Key": _env.backend_api_key} if _env.backend_api_key else {}
                resp = requests.post(
                    f"{_env.backend_url}/api/nodes/report", json=body, headers=headers, timeout=10
                )
                if resp.status_code < 400:
                    now = time.monotonic()
                    if now - _heartbeat_last_ok_log >= _HEARTBEAT_OK_LOG_INTERVAL_SEC:
                        _heartbeat_last_ok_log = now
                        log.info(
                            "nodes_report ok node_id=%s current_slots=%s max_slots=%s http=%s "
                            "(API can select this node if current_slots < max_slots)",
                            _env.node_id,
                            current,
                            _env.max_slots,
                            resp.status_code,
                        )
                elif resp.status_code >= 400:
                    now = time.monotonic()
                    if now - _heartbeat_last_report_warn >= _HEARTBEAT_REPORT_WARN_INTERVAL_SEC:
                        _heartbeat_last_report_warn = now
                        if resp.status_code in (401, 403):
                            log.warning(
                                "Node heartbeat rejected (HTTP %s): set BACKEND_API_KEY to match "
                                "Linux BACKEND_API_KEY. Without successful /api/nodes/report the API "
                                "drops this node from get_best_node() (no_runner_available).",
                                resp.status_code,
                            )
                        else:
                            log.warning(
                                "Node heartbeat failed: HTTP %s â€” %s",
                                resp.status_code,
                                (resp.text or "")[:400],
                            )
        except Exception as e:
            now = time.monotonic()
            if now - _heartbeat_last_report_warn >= _HEARTBEAT_REPORT_WARN_INTERVAL_SEC:
                _heartbeat_last_report_warn = now
                log.warning(
                    "Node heartbeat exception (no HTTP response): %s â€” check BACKEND_URL, firewall, TLS",
                    e,
                )
        time.sleep(_env.heartbeat_sec)


def _self_heal_orphan_active_jobs() -> None:
    """
    Remove active_jobs/*.json whose worker PID is missing or dead, or file has no pid (stale spawn).
    reap_exited() only cleans profiles still in ProcessManager maps; orphaned files inflate current_slots
    for /api/nodes/report and can make Linux get_best_node() think the node is full.
    Disable: ACTIVE_JOBS_SELF_HEAL=0
    """
    if str(os.getenv("ACTIVE_JOBS_SELF_HEAL", "1")).strip().lower() not in ("1", "true", "yes", "on"):
        return
    active_dir = _env.active_jobs_dir().resolve()
    if not active_dir.is_dir():
        return
    for fp in active_dir.iterdir():
        if not fp.is_file() or fp.suffix.lower() != ".json":
            continue
        file_age = _file_age_sec(fp)
        try:
            data = _read_json_file(fp)
        except Exception as e:
            if file_age < 5.0:
                log.debug("[SELF_HEAL] active_jobs unreadable but fresh path=%s err=%s - skipping", fp.name, e)
                continue
            log.warning("[SELF_HEAL] active_jobs unreadable path=%s err=%s - removing", fp.name, e)
            try:
                fp.unlink(missing_ok=True)
                mgr.forget_profile(fp.stem)
            except Exception:
                pass
            continue
        profile_id = str(data.get("profile_id") or "").strip() or fp.stem
        if fp.stem != profile_id:
            if _file_age_sec(fp) >= 5.0:
                try:
                    fp.unlink(missing_ok=True)
                except Exception:
                    pass
                if _should_log_self_heal(profile_id, "noncanonical_active", interval_sec=60.0):
                    log.warning("[SELF_HEAL] removed non-canonical active job file=%s profile_id=%s", fp.name, profile_id)
            continue
        raw_pid = data.get("pid")
        try:
            pid_int = int(raw_pid) if raw_pid is not None else 0
        except Exception:
            pid_int = 0
        if pid_int <= 0:
            if _active_job_in_spawn_grace(data, fp):
                log.debug("[SELF_HEAL] active_jobs spawn grace profile_id=%s file=%s - keeping", profile_id, fp.name)
                continue
            if _job_needs_terminal_watch(data):
                try:
                    data.update({
                        "pid": 0,
                        "spawn_pending": False,
                        "runtime_state": data.get("runtime_state") or "terminal_only",
                        "watch_mode": "terminal_only",
                        "worker_dead_at": time.time(),
                    })
                    _write_json_file(fp, data)
                    if _should_log_self_heal(profile_id, "pid_missing_terminal_watch"):
                        log.info(
                            "[SELF_HEAL] active_jobs pid missing but terminal watched profile_id=%s file=%s - preserved",
                            profile_id,
                            fp.name,
                        )
                except Exception as e:
                    log.debug("[SELF_HEAL] preserve failed profile_id=%s err=%s", profile_id, e)
                continue
            log.warning(
                "[SELF_HEAL] active_jobs missing/zero pid profile_id=%s file=%s - removing stale",
                profile_id,
                fp.name,
            )
            try:
                fp.unlink(missing_ok=True)
                mgr.forget_profile(profile_id)
            except Exception as e:
                log.debug("[SELF_HEAL] cleanup failed profile_id=%s err=%s", profile_id, e)
            continue
        if not mgr.is_process_running(pid_int):
            if _job_needs_terminal_watch(data):
                try:
                    data.update({
                        "pid": 0,
                        "spawn_pending": False,
                        "runtime_state": data.get("runtime_state") or "terminal_only",
                        "watch_mode": "terminal_only",
                        "worker_dead_at": time.time(),
                    })
                    _write_json_file(fp, data)
                    if _should_log_self_heal(profile_id, "dead_worker_terminal_watch"):
                        log.info(
                            "[SELF_HEAL] active_jobs dead worker profile_id=%s pid=%s file=%s - preserved for terminal watch",
                            profile_id,
                            pid_int,
                            fp.name,
                        )
                except Exception as e:
                    log.debug("[SELF_HEAL] preserve failed profile_id=%s err=%s", profile_id, e)
                continue
            log.info(
                "[SELF_HEAL] active_jobs dead pid profile_id=%s pid=%s file=%s - removing",
                profile_id,
                pid_int,
                fp.name,
            )
            try:
                fp.unlink(missing_ok=True)
                mgr.forget_profile(profile_id)
            except Exception as e:
                log.debug("[SELF_HEAL] cleanup failed profile_id=%s err=%s", profile_id, e)


def _read_json_file(path: Path) -> dict[str, Any]:
    with open(path, "r", encoding="utf-8") as fp:
        data = json.load(fp)
    return data if isinstance(data, dict) else {}


def _write_json_file(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with open(tmp, "w", encoding="utf-8") as fp:
        json.dump(data, fp, ensure_ascii=False)
    os.replace(str(tmp), str(path))


def _job_cmd_type(job: dict[str, Any]) -> str:
    return str(job.get("cmd_type") or "").strip().lower()


def _job_needs_terminal_watch(job: dict[str, Any]) -> bool:
    cmd_type = _job_cmd_type(job)
    if cmd_type not in {"start_bot", "prepare_account"}:
        return False
    runtime_state = str(job.get("runtime_state") or "").strip().lower()
    if runtime_state in {"detaching", "detached", "stopping", "stopped"}:
        return False
    return True


def _load_active_job(profile_id: str) -> dict[str, Any] | None:
    path = _env.active_jobs_dir().resolve() / f"{profile_id}.json"
    if not path.exists():
        return None
    try:
        return _read_json_file(path)
    except Exception:
        return None


def _job_effective_ts(job_file: Path, job: dict[str, Any] | None = None) -> float:
    data = job if isinstance(job, dict) else None
    if data:
        for key in ("ts", "created_at", "queued_at", "requested_at", "enqueued_at", "updated_at"):
            value = data.get(key)
            if value in (None, ""):
                continue
            try:
                return float(value)
            except Exception:
                continue
    try:
        return float(job_file.stat().st_mtime)
    except Exception:
        return time.time()



def _active_job_spawn_grace_sec() -> float:
    raw = os.getenv("ACTIVE_JOB_SPAWN_GRACE_SEC", "15")
    try:
        return max(2.0, float(raw))
    except Exception:
        return 15.0



def _file_age_sec(path: Path) -> float:
    try:
        return max(0.0, time.time() - float(path.stat().st_mtime))
    except Exception:
        return 999999.0


def _float_env(name: str, default: float, minimum: float = 0.0) -> float:
    raw = str(os.getenv(name, "") or "").strip()
    if not raw:
        return max(minimum, float(default))
    try:
        return max(minimum, float(raw))
    except Exception:
        return max(minimum, float(default))


def _cleanup_storage_sidecars() -> None:
    if str(os.getenv("ORCHESTRATOR_STORAGE_JANITOR_ENABLED", "1")).strip().lower() not in ("1", "true", "yes", "on"):
        return

    detach_signal_ttl = _float_env("ORCHESTRATOR_DETACH_SIGNAL_TTL_SEC", 86400.0, 60.0)
    detach_ack_ttl = _float_env("ORCHESTRATOR_DETACH_ACK_TTL_SEC", 86400.0, 60.0)
    prepared_ttl = _float_env("ORCHESTRATOR_PREPARED_INBOX_TTL_SEC", max(3600.0, float(getattr(_env, "prepared_session_ttl_sec", 300.0) or 300.0) * 2.0), 300.0)
    prepared_grace = _float_env("ORCHESTRATOR_PREPARED_EXPIRE_GRACE_SEC", 300.0, 30.0)
    unhealthy_ttl = _float_env("ORCHESTRATOR_SLOT_UNHEALTHY_TTL_SEC", 3600.0, 300.0)
    tmp_ttl = _float_env("ORCHESTRATOR_TMP_FILE_TTL_SEC", 1800.0, 60.0)

    removed = 0
    details: list[str] = []

    def _remove(path: Path, reason: str) -> None:
        nonlocal removed
        try:
            path.unlink(missing_ok=True)
            removed += 1
            details.append(f"{path.parent.name}/{path.name}:{reason}")
        except Exception as e:
            log.debug("[JANITOR] unlink failed path=%s reason=%s err=%s", path, reason, e)

    active_slots = set()
    for _fp, _profile_id, job in _iter_active_jobs():
        slot_id = _normalize_slot_id(job.get("slot_id"))
        if slot_id and _job_needs_terminal_watch(job):
            active_slots.add(slot_id)

    for fp in _env.detach_signals_dir().resolve().glob("*.json"):
        if _file_age_sec(fp) >= detach_signal_ttl:
            _remove(fp, "stale_detach_signal")

    for fp in _env.detach_ack_dir().resolve().glob("*.json"):
        if _file_age_sec(fp) >= detach_ack_ttl:
            _remove(fp, "stale_detach_ack")

    now_ts = time.time()
    for fp in _env.prepared_inbox_dir().resolve().glob("*.json"):
        age = _file_age_sec(fp)
        expires_at = 0.0
        try:
            data = _read_json_file(fp)
            expires_at = float(data.get("prepared_expires_at") or data.get("expires_at") or 0.0)
        except Exception:
            data = {}
        if expires_at > 0.0:
            if now_ts >= (expires_at + prepared_grace):
                _remove(fp, "prepared_expired")
                continue
        elif age >= prepared_ttl:
            _remove(fp, "prepared_stale")

    for fp in _env.warm_registry_dir().resolve().glob("*.json"):
        slot_id = _normalize_slot_id(fp.stem)
        age = _file_age_sec(fp)
        try:
            data = _read_json_file(fp)
            pid = int(data.get("pid") or 0)
        except Exception:
            pid = 0
        if not slot_id:
            if age >= 60.0:
                _remove(fp, "warm_registry_bad_name")
            continue
        if pid <= 0:
            if age >= 60.0:
                _remove(fp, "warm_registry_missing_pid")
            continue
        if not mgr.is_process_running(pid):
            _remove(fp, "warm_registry_dead_pid")

    for fp in _env.slot_unhealthy_dir().resolve().glob("*.json"):
        slot_id = _normalize_slot_id(fp.stem)
        age = _file_age_sec(fp)
        if not slot_id:
            if age >= 60.0:
                _remove(fp, "slot_unhealthy_bad_name")
            continue
        warm_fp = _env.warm_registry_dir().resolve() / f"{slot_id}.json"
        warm_live = False
        if warm_fp.is_file():
            try:
                warm_data = _read_json_file(warm_fp)
                warm_pid = int(warm_data.get("pid") or 0)
                warm_live = warm_pid > 0 and mgr.is_process_running(warm_pid)
            except Exception:
                warm_live = False
        if age >= unhealthy_ttl and slot_id not in active_slots and not warm_live:
            _remove(fp, "slot_unhealthy_stale")

    for fp in _env.storage_dir.resolve().rglob("*.tmp"):
        if _file_age_sec(fp) >= tmp_ttl:
            _remove(fp, "tmp_stale")

    if removed:
        preview = ", ".join(details[:10])
        extra = "" if len(details) <= 10 else f" ... +{len(details) - 10} more"
        log.info("[JANITOR] removed=%s details=%s%s", removed, preview, extra)



def _mark_intentional_stop(profile_id: str, cooldown_sec: float | None = None) -> None:
    pid = str(profile_id or "").strip()
    if not pid:
        return
    if cooldown_sec is None:
        try:
            cooldown_sec = max(15.0, float(os.getenv("INTENTIONAL_STOP_RECOVERY_BLOCK_SEC", "45") or 45.0))
        except Exception:
            cooldown_sec = 45.0
    markers = _recovery_state.setdefault("intentional_stop_until", {})
    if isinstance(markers, dict):
        markers[pid] = time.monotonic() + float(cooldown_sec)



def _has_recent_intentional_stop(profile_id: str) -> bool:
    pid = str(profile_id or "").strip()
    if not pid:
        return False
    markers = _recovery_state.get("intentional_stop_until")
    if not isinstance(markers, dict):
        return False
    try:
        until_ts = float(markers.get(pid) or 0.0)
    except Exception:
        until_ts = 0.0
    if until_ts <= 0.0:
        return False
    if time.monotonic() <= until_ts:
        return True
    try:
        markers.pop(pid, None)
    except Exception:
        pass
    return False



def _should_log_self_heal(profile_id: str, kind: str, interval_sec: float = 30.0) -> bool:
    key = f"{str(profile_id or '').strip()}:{str(kind or '').strip()}"
    if not key:
        return True
    cache = _recovery_state.setdefault("self_heal_log_ts", {})
    if not isinstance(cache, dict):
        return True
    now = time.monotonic()
    try:
        last_ts = float(cache.get(key) or 0.0)
    except Exception:
        last_ts = 0.0
    if now - last_ts >= max(5.0, float(interval_sec)):
        cache[key] = now
        return True
    return False



def _active_job_in_spawn_grace(data: dict[str, Any] | None, path: Path) -> bool:
    payload = data if isinstance(data, dict) else {}
    raw_pid = payload.get("pid")
    try:
        pid_int = int(raw_pid) if raw_pid is not None else 0
    except Exception:
        pid_int = 0
    if pid_int > 0:
        return False

    ref_ts = payload.get("spawn_requested_at")
    if ref_ts not in (None, ""):
        try:
            age_sec = max(0.0, time.time() - float(ref_ts))
        except Exception:
            age_sec = _file_age_sec(path)
    else:
        age_sec = _file_age_sec(path)
    return age_sec < _active_job_spawn_grace_sec()



def _has_newer_pending_start(
    profile_id: str,
    current_job_file: Path,
    current_job: dict[str, Any] | None = None,
) -> tuple[bool, str | None]:
    pid = str(profile_id or "").strip()
    if not pid:
        return False, None

    current_ts = _job_effective_ts(current_job_file, current_job)
    pending_dir = _env.pending_jobs_dir().resolve()

    newest_start_name: str | None = None
    newest_start_ts: float | None = None

    for fp in pending_dir.glob("*.json"):
        try:
            if fp.resolve() == current_job_file.resolve():
                continue
        except Exception:
            if fp == current_job_file:
                continue

        try:
            job = _read_json_file(fp)
        except Exception:
            continue

        if _job_cmd_type(job) != "start_bot":
            continue

        start_profile_id = str(job.get("profile_id") or "").strip() or fp.stem
        if start_profile_id != pid:
            continue

        start_ts = _job_effective_ts(fp, job)
        if start_ts + 1e-6 < current_ts:
            continue

        if newest_start_ts is None or start_ts > newest_start_ts:
            newest_start_ts = start_ts
            newest_start_name = fp.name

    return newest_start_name is not None, newest_start_name


def _merge_event_source(*sources: dict[str, Any] | None) -> dict[str, Any]:
    merged: dict[str, Any] = {}
    for src in sources:
        if not isinstance(src, dict):
            continue
        for key, value in src.items():
            if value in (None, "") and key not in {"slot_id"}:
                continue
            merged[key] = value
    return merged


def _requested_cmd_type(source: dict[str, Any] | None) -> str:
    data = source or {}
    for key in ("requested_cmd_type", "incoming_cmd_type", "_incoming_cmd_type", "cmd_type"):
        value = str(data.get(key) or "").strip().lower()
        if value:
            return value
    return ""


def _cleanup_contract(source: dict[str, Any] | None) -> tuple[str, str]:
    cmd_type = _requested_cmd_type(source)
    if cmd_type == "stop_bot":
        return "bot_stopped", "stopped"
    if cmd_type == "disconnect_account":
        return "telemetry_update", "disconnected"
    if cmd_type in {"delete_profile", "profile_purge", "remove_profile", "delete_account", "unlink", "purge_profile"}:
        return "telemetry_update", "deleted"
    return "telemetry_update", "detached"


def _emit_cleanup_outcome(
    source: dict[str, Any] | None,
    *,
    slot_id: str = "",
    terminal_path: str = "",
    reason: str = "",
    noop: bool = False,
    worker_stopped: bool | None = None,
    extra: dict[str, Any] | None = None,
) -> None:
    event_type, status = _cleanup_contract(source)
    payload = _merge_event_source(source, extra)
    payload.update({
        "event": event_type,
        "event_type": event_type,
        "status": status,
        "slot_id": slot_id or payload.get("slot_id", ""),
        "terminal_path": terminal_path or payload.get("terminal_path", ""),
        "noop": bool(noop),
    })
    if reason:
        payload["reason"] = reason
    if worker_stopped is not None:
        payload["worker_stopped"] = worker_stopped
    _push_event(payload)


def _emit_cleanup_error(
    source: dict[str, Any] | None,
    *,
    slot_id: str = "",
    reason: str,
    message: str = "",
    extra: dict[str, Any] | None = None,
) -> None:
    payload = _merge_event_source(source, extra)
    payload.update({
        "event": "error",
        "event_type": "error",
        "slot_id": slot_id or payload.get("slot_id", ""),
        "reason": reason,
        "error": reason,
    })
    if message:
        payload["message"] = message
    _push_event(payload)


def _same_logical_job(active_job: dict[str, Any], new_job: dict[str, Any]) -> bool:
    active_cmd = _job_cmd_type(active_job)
    new_cmd = _job_cmd_type(new_job)
    if active_cmd != new_cmd:
        return False
    keys = [
        "profile_id",
        "deployment_id",
        "account_login",
        "login",
        "account_server",
        "server",
        "strategy_id",
        "bot_code",
    ]
    for key in keys:
        a = str(active_job.get(key) or "").strip()
        b = str(new_job.get(key) or "").strip()
        if a != b:
            return False
    return True


def _job_account_login(job: dict[str, Any] | None) -> str:
    data = job or {}
    for key in ("account_login", "login"):
        value = str(data.get(key) or "").strip()
        if value:
            return value
    return ""


def _iter_active_jobs() -> list[tuple[Path, str, dict[str, Any]]]:
    active_dir = _env.active_jobs_dir().resolve()
    if not active_dir.is_dir():
        return []
    out: list[tuple[Path, str, dict[str, Any]]] = []
    for fp in sorted(active_dir.glob("*.json")):
        try:
            job = _read_json_file(fp)
        except Exception:
            continue
        profile_id = str(job.get("profile_id") or fp.stem).strip() or fp.stem
        if fp.stem != profile_id:
            continue
        out.append((fp, profile_id, job))
    return out


def _account_runtime_preference(profile_id: str, job: dict[str, Any], fp: Path) -> tuple[Any, ...]:
    rescue_count = 0
    try:
        rescue_count = max(0, int(job.get("rescue_count") or 0))
    except Exception:
        rescue_count = 0
    watch_penalty = 1 if str(job.get("watch_mode") or "").strip() else 0
    runtime_state = str(job.get("runtime_state") or "").strip().lower()
    fatal_penalty = 1 if runtime_state.startswith("fatal_") else 0
    cmd_penalty = 0 if _job_cmd_type(job) == "start_bot" else 1
    ts = _job_effective_ts(fp, job)
    return (fatal_penalty, rescue_count, watch_penalty, cmd_penalty, -ts, profile_id)


def _stop_active_profile_runtime(
    profile_id: str,
    active_job: dict[str, Any],
    *,
    reason: str,
    keep_cooldown_sec: float | None = None,
) -> None:
    slot_override = _normalize_slot_id(active_job.get("slot_id"))
    pid_override = 0
    try:
        pid_override = int(active_job.get("pid") or 0)
    except Exception:
        pid_override = 0
    terminal_path = str(active_job.get("terminal_path") or "").strip()
    account_login = _job_account_login(active_job)
    if keep_cooldown_sec is None:
        keep_cooldown_sec = _ACCOUNT_GUARD_STOP_COOLDOWN_SEC
    _mark_intentional_stop(profile_id, cooldown_sec=keep_cooldown_sec)
    stopped = False
    try:
        stopped = mgr.stop_by_profile(
            profile_id,
            slot_id_override=slot_override or None,
            pid_override=pid_override or None,
        )
    except Exception as e:
        log.debug("[ACCOUNT_GUARD] stop_by_profile failed profile_id=%s err=%s", profile_id, e)
    if terminal_path:
        _maybe_kill_slot_terminal(terminal_path, reason=reason)
    try:
        (_env.active_jobs_dir().resolve() / f"{profile_id}.json").unlink(missing_ok=True)
    except Exception as e:
        log.debug("[ACCOUNT_GUARD] active unlink failed profile_id=%s err=%s", profile_id, e)
    try:
        mgr.forget_profile(profile_id)
    except Exception:
        pass
    log.warning(
        "[ACCOUNT_GUARD] removed duplicate account runtime account_login=%s profile_id=%s slot_id=%s reason=%s stopped=%s",
        account_login or "-",
        profile_id,
        slot_override or "-",
        reason,
        stopped,
    )


def _evict_other_account_sessions(account_login: str, exclude_profile_id: str, reason: str) -> int:
    login = str(account_login or "").strip()
    if not login:
        return 0
    removed = 0
    for _fp, profile_id, job in _iter_active_jobs():
        if profile_id == exclude_profile_id:
            continue
        if _job_account_login(job) != login:
            continue
        _stop_active_profile_runtime(profile_id, job, reason=reason)
        removed += 1
    return removed


def _collapse_duplicate_account_sessions() -> int:
    grouped: dict[str, list[tuple[Path, str, dict[str, Any]]]] = {}
    for item in _iter_active_jobs():
        _, _, job = item
        login = _job_account_login(job)
        if not login:
            continue
        grouped.setdefault(login, []).append(item)

    removed = 0
    for login, items in grouped.items():
        if len(items) <= 1:
            continue
        ordered = sorted(
            items,
            key=lambda item: _account_runtime_preference(item[1], item[2], item[0]),
        )
        _keep_fp, keep_profile_id, keep_job = ordered[0]
        log.warning(
            "[ACCOUNT_GUARD] duplicate account detected account_login=%s keeping_profile_id=%s keep_slot=%s duplicates=%s",
            login,
            keep_profile_id,
            _normalize_slot_id(keep_job.get("slot_id")) or "-",
            len(items) - 1,
        )
        for _fp, profile_id, job in ordered[1:]:
            _stop_active_profile_runtime(
                profile_id,
                job,
                reason=f"duplicate_account_guard_keep_{keep_profile_id}",
            )
            removed += 1
    return removed


def _eligible_free_slots(*, exclude_profile_id: str = "") -> list[str]:
    free = mgr.free_slots(_env.max_slots)
    reserved = _reserved_pending_slots(exclude_profile_id=exclude_profile_id)
    now = time.monotonic()
    with _cooldown_lock:
        return [
            s
            for s in free
            if s not in reserved
            and now > _warm_fail_cooldown.get(s, 0)
            and _slot_accepts_user_job(s, exclude_profile_id=exclude_profile_id)[0]
        ]


def _eligible_warm_slots() -> list[str]:
    warm = list(dict.fromkeys(mgr.warm_slots_available() + _interactive_ready_slots()))
    warm = [s for s in warm if _slot_accepts_user_job(s)[0]]
    now = time.monotonic()
    with _cooldown_lock:
        return [s for s in warm if now > _warm_fail_cooldown.get(s, 0)]


def _warm_pool_maintainer() -> None:
    raw = getattr(_env, "warm_pool_size", 0) or 0
    if raw <= 0:
        return
    pool_size = min(_env.max_slots, raw)

    log.info("[WARM_POOL] maintainer started pool_size=%s (WARM_POOL_SIZE capped by max_slots)", pool_size)
    initial_delay = max(0, int(os.getenv("WARM_POOL_INITIAL_DELAY_SEC", "2")))
    refill_sec = max(1, int(os.getenv("WARM_POOL_REFILL_SEC", "5")))
    time.sleep(initial_delay)

    while True:
        try:
            time.sleep(refill_sec)
            available = _eligible_warm_slots()
            need = pool_size - len(available)
            if need <= 0:
                continue

            free = _eligible_free_slots()
            for _ in range(need):
                if not free:
                    break
                slot_id = free.pop(0)
                if _interactive_mt5_handoff_required(slot_id):
                    write_launch_request(
                        _env,
                        slot_id,
                        reason="warm_pool_maintainer",
                        source="job_watcher",
                        target_session_id=_policy_target_session_id(_mt5_slot_roots()),
                    )
                    log.info("[WARM_POOL] queued interactive launch request slot_id=%s", slot_id)
                    continue
                mgr.spawn_warm_worker(slot_id)
        except Exception as e:
            log.debug("Warm pool maintainer error: %s", e)


def _process_hard_stop_job(job_file: Path, profile_id: str) -> None:
    stop_data: dict[str, Any] = {}
    active_job: dict[str, Any] | None = None
    slot_override: str | None = None
    pid_override: int | None = None

    try:
        stop_data = _read_json_file(job_file)
    except Exception:
        stop_data = {}

    if _job_cmd_type(stop_data) == "stop_bot":
        has_newer_start, newer_start_name = _has_newer_pending_start(profile_id, job_file, stop_data)
        if has_newer_start:
            log.info(
                "[STOP_BOT] stale stop ignored profile_id=%s stop_file=%s newer_start=%s",
                profile_id,
                job_file.name,
                newer_start_name,
            )
            try:
                job_file.unlink(missing_ok=True)
            except Exception:
                pass
            return

    _mark_intentional_stop(profile_id)
    try:
        active_job = _load_active_job(profile_id)
        if active_job:
            slot_override = str(active_job.get("slot_id") or "").strip() or None
            p = active_job.get("pid")
            if p is not None:
                try:
                    pid_override = int(p)
                except (TypeError, ValueError):
                    pass
    except Exception as e:
        log.debug("Failed to load active job for stop recovery profile_id=%s: %s", profile_id, e)

    stopped = mgr.stop_by_profile(profile_id, slot_id_override=slot_override, pid_override=pid_override)
    worker_still_running = bool(pid_override and mgr.is_process_running(pid_override))

    try:
        job_file.unlink(missing_ok=True)
    except Exception:
        pass

    if stopped or not worker_still_running:
        try:
            active_file = _env.active_jobs_dir() / f"{profile_id}.json"
            active_file.unlink(missing_ok=True)
        except Exception as e:
            log.debug("Cleanup failed for stop job %s: %s", profile_id, e)
    else:
        log.warning(
            "[STOP_BOT] preserve active job because worker still running profile_id=%s pid=%s",
            profile_id,
            pid_override,
        )

    slot_id = _normalize_slot_id(stop_data.get("slot_id"))
    if not slot_id and active_job:
        slot_id = _normalize_slot_id(active_job.get("slot_id"))

    terminal_path = str(stop_data.get("terminal_path") or "").strip()
    if not terminal_path and active_job:
        terminal_path = str(active_job.get("terminal_path") or "").strip()

    deployment_id = stop_data.get("deployment_id")
    if deployment_id is None and active_job:
        deployment_id = active_job.get("deployment_id")

    telegram_id = stop_data.get("telegram_id")
    if telegram_id is None and active_job:
        telegram_id = active_job.get("telegram_id")

    log.info(
        "[STOP_BOT] hard_stop profile_id=%s stopped=%s worker_still_running=%s kill_terminal_on_stop=%s terminal_path=%s",
        profile_id,
        stopped,
        worker_still_running,
        getattr(_env, "kill_terminal_on_stop", False),
        terminal_path,
    )
    if getattr(_env, "kill_terminal_on_stop", False):
        _maybe_kill_slot_terminal(terminal_path, reason="stop_bot")

    if stopped or not worker_still_running:
        event_source = _merge_event_source(active_job, stop_data)
        event_source.update({
            "cmd_type": stop_data.get("cmd_type") or event_source.get("cmd_type") or "stop_bot",
            "requested_cmd_type": stop_data.get("requested_cmd_type") or stop_data.get("_incoming_cmd_type") or stop_data.get("cmd_type") or "stop_bot",
            "profile_id": profile_id,
            "slot_id": slot_id,
            "deployment_id": deployment_id,
            "telegram_id": telegram_id,
            "terminal_path": terminal_path,
        })
        _emit_cleanup_outcome(
            event_source,
            slot_id=slot_id,
            terminal_path=terminal_path,
            noop=not stopped,
            reason="worker_not_running" if not stopped else "",
            worker_stopped=stopped,
        )
    else:
        log.warning(
            "[STOP_BOT] suppress bot_stopped event because worker still running profile_id=%s pid=%s",
            profile_id,
            pid_override,
        )


def _purge_local_profile_artifacts(profile_id: str) -> None:
    """Remove pending/active/signal/inbox JSON for a profile (idempotent)."""
    pid = str(profile_id or "").strip()
    if not pid:
        return
    pj = _env.pending_jobs_dir().resolve()
    for name in (
        f"{pid}.json",
        f"stop_{pid}.json",
        f"soft_detach_{pid}.json",
        f"deferred_start_{pid}.json",
        f"purge_{pid}.json",
    ):
        try:
            (pj / name).unlink(missing_ok=True)
        except Exception:
            pass
    try:
        (_env.active_jobs_dir().resolve() / f"{pid}.json").unlink(missing_ok=True)
    except Exception:
        pass
    for d in (_env.detach_signals_dir(), _env.detach_ack_dir(), _env.prepared_inbox_dir()):
        try:
            (d.resolve() / f"{pid}.json").unlink(missing_ok=True)
        except Exception:
            pass
    try:
        inh = _env.warm_inbox_dir().resolve()
        for fp in inh.glob("*.json"):
            try:
                j = _read_json_file(fp)
                if str(j.get("profile_id") or "").strip() == pid:
                    fp.unlink(missing_ok=True)
            except Exception:
                pass
    except Exception:
        pass


def _process_profile_purge_job(job_file: Path, profile_id: str) -> None:
    """Hard-stop worker, clear ownership, delete local runner artifacts for profile."""
    log.info("[JOB_CONSUME] profile_purge file=%s profile_id=%s", job_file.name, profile_id)
    meta: dict[str, Any] = {}
    try:
        meta = _read_json_file(job_file)
    except Exception:
        meta = {}
    active_job = _load_active_job(profile_id)
    slot_override = str(active_job.get("slot_id") or "").strip() or None if active_job else None
    pid_override = None
    if active_job and active_job.get("pid") is not None:
        try:
            pid_override = int(active_job.get("pid"))
        except (TypeError, ValueError):
            pid_override = None

    stopped = mgr.stop_by_profile(profile_id, slot_id_override=slot_override, pid_override=pid_override)
    mgr.forget_profile(profile_id)

    try:
        job_file.unlink(missing_ok=True)
    except Exception:
        pass

    _purge_local_profile_artifacts(profile_id)

    tp_purge = str(meta.get("terminal_path") or "").strip()
    if not tp_purge and active_job:
        tp_purge = str(active_job.get("terminal_path") or "").strip()
    if getattr(_env, "kill_terminal_on_profile_purge", True):
        _maybe_kill_slot_terminal(tp_purge, reason="profile_purge")
        log.info("[PROFILE_PURGE] terminal preserved by product policy profile_id=%s", profile_id)

    slot_id = _normalize_slot_id(meta.get("slot_id"))
    if not slot_id and active_job:
        slot_id = _normalize_slot_id(active_job.get("slot_id"))

    event_source = _merge_event_source(active_job, meta)
    event_source.update({
        "cmd_type": meta.get("cmd_type") or event_source.get("cmd_type") or "profile_purge",
        "requested_cmd_type": meta.get("requested_cmd_type") or meta.get("_incoming_cmd_type") or meta.get("cmd_type") or "delete_profile",
        "profile_id": profile_id,
        "slot_id": slot_id,
        "terminal_path": tp_purge,
    })
    _emit_cleanup_outcome(
        event_source,
        slot_id=slot_id,
        terminal_path=tp_purge,
        worker_stopped=stopped,
    )
    log.info("[CMD_DONE] profile_purge profile_id=%s worker_stopped=%s", profile_id, stopped)


def _process_soft_detach_job(job_file: Path, profile_id: str) -> None:
    """Signal worker to soft_detach (no taskkill). Ack in detach_ack completes slot->warm."""
    log.info("[JOB_CONSUME] soft_detach_or_soft_stop file=%s profile_id=%s", job_file.name, profile_id)
    stop_data: dict[str, Any] = {}
    try:
        stop_data = _read_json_file(job_file)
    except Exception:
        stop_data = {}

    if _job_cmd_type(stop_data) == "stop_bot":
        has_newer_start, newer_start_name = _has_newer_pending_start(profile_id, job_file, stop_data)
        if has_newer_start:
            log.info(
                "[STOP_BOT] stale soft-stop ignored profile_id=%s stop_file=%s newer_start=%s",
                profile_id,
                job_file.name,
                newer_start_name,
            )
            try:
                job_file.unlink(missing_ok=True)
            except Exception:
                pass
            return

    active_job = _load_active_job(profile_id)
    try:
        job_file.unlink(missing_ok=True)
    except Exception:
        pass

    if not active_job:
        event_source = _merge_event_source(stop_data)
        event_source.update({
            "cmd_type": stop_data.get("cmd_type") or "soft_detach",
            "requested_cmd_type": stop_data.get("requested_cmd_type") or stop_data.get("_incoming_cmd_type") or stop_data.get("cmd_type") or "soft_detach",
            "profile_id": profile_id,
        })
        _emit_cleanup_outcome(event_source, reason="no_active_job", noop=True)
        return

    slot_id = _normalize_slot_id(active_job.get("slot_id"))
    p = active_job.get("pid")
    pid_int: int | None = None
    try:
        if p is not None:
            pid_int = int(p)
    except (TypeError, ValueError):
        pid_int = None

    if not slot_id or not pid_int or not mgr.is_process_running(pid_int):
        event_source = _merge_event_source(active_job, stop_data)
        event_source.update({
            "cmd_type": stop_data.get("cmd_type") or event_source.get("cmd_type") or "soft_detach",
            "requested_cmd_type": stop_data.get("requested_cmd_type") or stop_data.get("_incoming_cmd_type") or stop_data.get("cmd_type") or "soft_detach",
            "profile_id": profile_id,
            "slot_id": slot_id,
        })
        _emit_cleanup_outcome(event_source, slot_id=slot_id, reason="worker_not_running", noop=True)
        return

    sig_path = _env.detach_signals_dir().resolve() / f"{profile_id}.json"
    signal_payload = _merge_event_source(active_job, stop_data)
    signal_payload.update({
        "cmd_id": stop_data.get("cmd_id") or signal_payload.get("cmd_id"),
        "cmd_type": stop_data.get("cmd_type") or signal_payload.get("cmd_type") or "soft_detach",
        "requested_cmd_type": stop_data.get("requested_cmd_type") or stop_data.get("_incoming_cmd_type") or stop_data.get("cmd_type") or "soft_detach",
        "profile_id": profile_id,
        "slot_id": slot_id,
        "pid": pid_int,
        "node_id": _env.node_id,
        "deployment_id": stop_data.get("deployment_id") or signal_payload.get("deployment_id"),
        "telegram_id": stop_data.get("telegram_id") or signal_payload.get("telegram_id"),
        "created_at": stop_data.get("created_at") or signal_payload.get("created_at") or int(time.time()),
        "ts": time.time(),
    })
    _write_json_file(sig_path, signal_payload)
    log.info("[SOFT_DETACH] detach_signals written profile_id=%s slot=%s pid=%s", profile_id, slot_id, pid_int)


def _process_detach_acks() -> None:
    ack_dir = _env.detach_ack_dir().resolve()
    for f in list(ack_dir.glob("*.json")):
        try:
            data = _read_json_file(f)
        except Exception:
            log.debug("detach_ack read failed %s", f.name)
            continue
        profile_id = str(data.get("profile_id") or "").strip()
        slot_id = _normalize_slot_id(data.get("slot_id"))
        try:
            pid_int = int(data.get("pid")) if data.get("pid") is not None else None
        except (TypeError, ValueError):
            pid_int = None
        if not profile_id or not slot_id or not pid_int:
            try:
                f.unlink(missing_ok=True)
            except Exception:
                pass
            continue
        ok = data.get("ok", True)
        ack_source = _merge_event_source(data)
        if ok is False:
            reason = str(data.get("reason") or "").strip()
            mgr.forget_busy_slot_after_failed_detach(profile_id, slot_id, pid_int)
            try:
                (_env.active_jobs_dir().resolve() / f"{profile_id}.json").unlink(missing_ok=True)
            except Exception as e:
                log.debug("detach_ack active cleanup profile_id=%s err=%s", profile_id, e)
            try:
                f.unlink(missing_ok=True)
            except Exception:
                pass
            _emit_cleanup_error(
                ack_source,
                slot_id=slot_id,
                reason=reason or "detach_cleanup_failed",
                message=str(data.get("message") or ""),
            )
            log.info("[SOFT_DETACH] ack failed profile_id=%s slot=%s reason=%s", profile_id, slot_id, reason)
            continue
        terminal_killed = bool(data.get("terminal_killed"))
        slot_mode = str(data.get("slot_release_mode") or "").strip().lower()
        if terminal_killed or slot_mode == "free":
            mgr.release_busy_slot_to_free(profile_id, slot_id, pid_int)
            log.info(
                "[SLOT_RELEASE] detach_ack terminal_killed=%s slot_release_mode=%s profile_id=%s slot=%s pid=%s",
                terminal_killed,
                slot_mode or "-",
                profile_id,
                slot_id,
                pid_int,
            )
        else:
            mgr.release_busy_slot_to_warm(profile_id, slot_id, pid_int)
        try:
            (_env.active_jobs_dir().resolve() / f"{profile_id}.json").unlink(missing_ok=True)
        except Exception as e:
            log.debug("detach_ack active cleanup profile_id=%s err=%s", profile_id, e)
        try:
            f.unlink(missing_ok=True)
        except Exception:
            pass
        _emit_cleanup_outcome(
            ack_source,
            slot_id=slot_id,
            terminal_path=str(data.get("terminal_path") or ""),
            reason=str(data.get("reason") or ""),
            worker_stopped=bool(terminal_killed or slot_mode == "free"),
            extra={
                "terminal_killed": terminal_killed,
                "slot_release_mode": slot_mode or "warm",
            },
        )
        log.info("[SOFT_DETACH] ack processed profile_id=%s slot=%s pid=%s", profile_id, slot_id, pid_int)


def _request_interactive_mt5_slot(job: dict[str, Any], profile_id: str, slot_id: str, job_file: Path) -> None:
    slot_id = _normalize_slot_id(slot_id)
    now_ts = time.time()
    target_session_id = _policy_target_session_id(_mt5_slot_roots())
    job.update({
        "slot_id": slot_id,
        "terminal_path": _terminal_path(slot_id),
        "profile_id": profile_id,
        "interactive_mt5_requested_at": now_ts,
        "runtime_state": "interactive_mt5_pending",
        "attach_existing_terminal": True,
    })
    _write_json_file(job_file, job)
    write_launch_request(
        _env,
        slot_id,
        profile_id=profile_id,
        command_id=str(job.get("cmd_id") or ""),
        trace_id=str(job.get("trace_id") or ""),
        reason=_job_cmd_type(job),
        source="job_watcher",
        target_session_id=target_session_id,
    )
    log.info(
        "[INTERACTIVE_MT5] queued launch request profile_id=%s slot_id=%s cmd_type=%s target_session_id=%s",
        profile_id,
        slot_id,
        _job_cmd_type(job),
        target_session_id,
    )


def _interactive_mt5_slot_ready(slot_id: str) -> bool:
    payload = load_launch_response(_env, slot_id)
    ready_slots = set(interactive_ready_slots(_env, [slot_id]))
    return bool(payload.get("accepted")) and bool(payload.get("ready")) and _normalize_slot_id(slot_id) in ready_slots


def _assign_to_attached_terminal_slot(job: dict[str, Any], profile_id: str, slot_id: str, job_file: Path) -> bool:
    slot_id = _normalize_slot_id(slot_id)
    admit_ok, admit_reason = _slot_accepts_user_job(slot_id, exclude_profile_id=profile_id)
    if not admit_ok:
        log.warning(
            "[ADMISSION_GUARD] attached slot rejected profile_id=%s slot_id=%s reason=%s",
            profile_id,
            slot_id,
            admit_reason,
        )
        return False
    active_path = _env.active_jobs_dir().resolve() / f"{profile_id}.json"

    now_ts = time.time()
    job.update({
        "slot_id": slot_id,
        "terminal_path": _terminal_path(slot_id),
        "profile_id": profile_id,
        "pid": -1,
        "started_at": now_ts,
        "spawn_requested_at": now_ts,
        "spawn_pending": True,
        "runtime_state": "spawn_pending_attached_terminal",
        "attach_existing_terminal": True,
    })

    try:
        _write_json_file(active_path, job)
    except Exception as e:
        log.error("Failed to write attached-terminal active job profile_id=%s error=%s", profile_id, e)
        return False

    mgr.set_account_slot(profile_id, slot_id)

    pid = mgr.spawn_worker(slot_id, profile_id)
    if not pid:
        try:
            active_path.unlink(missing_ok=True)
        except Exception:
            pass
        _push_event(
            {
                **job,
                "event": "error",
                "event_type": "error",
                "cmd_type": _job_cmd_type(job),
                "requested_cmd_type": job.get("requested_cmd_type") or job.get("_incoming_cmd_type") or _job_cmd_type(job),
                "profile_id": profile_id,
                "slot_id": slot_id,
                "reason": "spawn_worker_failed_attached_terminal",
                "error": "spawn_worker_failed_attached_terminal",
            }
        )
        return False

    try:
        job["pid"] = pid
        job["started_at"] = time.time()
        job["spawn_pending"] = False
        job["runtime_state"] = "bootstrapping_attached_terminal"
        _write_json_file(active_path, job)
    except Exception as e:
        log.debug("Failed to write attached-terminal pid/started_at profile_id=%s: %s", profile_id, e)

    try:
        job_file.unlink(missing_ok=True)
    except Exception:
        pass

    interval = float(getattr(_env, "mt5_spawn_interval_sec", 5) or 5)
    if interval > 0:
        time.sleep(interval)
    return True


def _assign_to_warm_slot(job: dict[str, Any], profile_id: str, slot_id: str, job_file: Path) -> bool:
    slot_id = _normalize_slot_id(slot_id)
    admit_ok, admit_reason = _slot_accepts_user_job(slot_id, exclude_profile_id=profile_id)
    if not admit_ok:
        log.warning(
            "[ADMISSION_GUARD] warm slot rejected profile_id=%s slot_id=%s reason=%s",
            profile_id,
            slot_id,
            admit_reason,
        )
        return False
    active_path = _env.active_jobs_dir().resolve() / f"{profile_id}.json"
    inbox_path = _env.warm_inbox_dir().resolve() / f"{slot_id}.json"

    job.update({
        "slot_id": slot_id,
        "terminal_path": _terminal_path(slot_id),
        "profile_id": profile_id,
    })

    try:
        _write_json_file(inbox_path, job)

        assigned = mgr.assign_job_to_warm_slot(slot_id, profile_id)
        if not assigned:
            log.warning("[HOT_SWAP] warm assign failed profile_id=%s slot_id=%s -> fallback cold", profile_id, slot_id)
            try:
                inbox_path.unlink(missing_ok=True)
            except Exception:
                pass
            return False

        mgr.set_account_slot(profile_id, slot_id)
        assigned_pid = mgr.pid_for_profile(profile_id)
        now_ts = time.time()
        job.update({
            "pid": int(assigned_pid) if assigned_pid else -1,
            "started_at": now_ts,
            "spawn_requested_at": now_ts,
            "spawn_pending": not bool(assigned_pid),
            "runtime_state": "warm_attached" if assigned_pid else "warm_attached_pending_pid",
        })
        if not assigned_pid:
            log.warning("[HOT_SWAP] warm assign missing pid profile_id=%s slot_id=%s", profile_id, slot_id)
        _write_json_file(active_path, job)
        job_file.unlink(missing_ok=True)

        log.info("[HOT_SWAP] warm assign ok cmd_type=%s profile_id=%s slot_id=%s pid=%s", _job_cmd_type(job), profile_id, slot_id, assigned_pid)
        return True

    except Exception as e:
        log.exception("Warm assign failed profile_id=%s slot_id=%s error=%s", profile_id, slot_id, e)
        try:
            inbox_path.unlink(missing_ok=True)
        except Exception:
            pass
        return False



def _assign_to_cold_slot(job: dict[str, Any], profile_id: str, slot_id: str, job_file: Path) -> bool:
    slot_id = _normalize_slot_id(slot_id)
    admit_ok, admit_reason = _slot_accepts_user_job(slot_id, exclude_profile_id=profile_id)
    if not admit_ok:
        log.warning(
            "[ADMISSION_GUARD] cold slot rejected profile_id=%s slot_id=%s reason=%s",
            profile_id,
            slot_id,
            admit_reason,
        )
        return False
    active_path = _env.active_jobs_dir().resolve() / f"{profile_id}.json"

    now_ts = time.time()
    job.update({
        "slot_id": slot_id,
        "terminal_path": _terminal_path(slot_id),
        "profile_id": profile_id,
        "pid": -1,
        "started_at": now_ts,
        "spawn_requested_at": now_ts,
        "spawn_pending": True,
        "runtime_state": "spawn_pending",
    })

    try:
        _write_json_file(active_path, job)
    except Exception as e:
        log.error("Failed to write active job profile_id=%s error=%s", profile_id, e)
        return False

    mgr.set_account_slot(profile_id, slot_id)

    cmd_line = f"{sys.executable} -m worker.bootstrap {slot_id} {profile_id}"
    log.debug("[SLOT_ASSIGN] active_path=%s", active_path)
    log.debug("[SLOT_ASSIGN] spawn_command=%s", cmd_line)
    log.info("[SLOT_ASSIGN] cold spawn cmd_type=%s slot_id=%s profile_id=%s cmd=%s", _job_cmd_type(job), slot_id, profile_id, cmd_line)

    pid = mgr.spawn_worker(slot_id, profile_id)
    if not pid:
        try:
            active_path.unlink(missing_ok=True)
        except Exception:
            pass
        _push_event(
            {
                **job,
                "event": "error",
                "event_type": "error",
                "cmd_type": _job_cmd_type(job),
                "requested_cmd_type": job.get("requested_cmd_type") or job.get("_incoming_cmd_type") or _job_cmd_type(job),
                "profile_id": profile_id,
                "slot_id": slot_id,
                "reason": "spawn_worker_failed",
                "error": "spawn_worker_failed",
            }
        )
        return False

    try:
        job["pid"] = pid
        job["started_at"] = time.time()
        job["spawn_pending"] = False
        job["runtime_state"] = "bootstrapping"
        _write_json_file(active_path, job)
    except Exception as e:
        log.debug("Failed to write pid/started_at to active job profile_id=%s: %s", profile_id, e)

    try:
        job_file.unlink(missing_ok=True)
    except Exception:
        pass

    interval = float(getattr(_env, "mt5_spawn_interval_sec", 5) or 5)
    if interval > 0:
        time.sleep(interval)
    return True



def _process_start_job(job_file: Path, profile_id: str) -> None:
    try:
        job = _read_json_file(job_file)
    except Exception as e:
        log.error("Failed to read job file %s: %s", job_file.name, e)
        return

    cmd_type = _job_cmd_type(job)
    account_login = _job_account_login(job)

    if cmd_type not in {"start_bot", "prepare_account"}:
        log.warning("Ignored pending job profile_id=%s file=%s cmd_type=%s", profile_id, job_file.name, cmd_type)
        try:
            job_file.unlink(missing_ok=True)
        except Exception:
            pass
        return

    if account_login:
        removed = _evict_other_account_sessions(
            account_login,
            exclude_profile_id=profile_id,
            reason=f"new_{cmd_type}",
        )
        if removed:
            log.warning(
                "[ACCOUNT_GUARD] evicted %s older runtime(s) for account_login=%s before profile_id=%s cmd_type=%s",
                removed,
                account_login,
                profile_id,
                cmd_type,
            )

    active_path = _env.active_jobs_dir().resolve() / f"{profile_id}.json"
    active_job = _load_active_job(profile_id)
    if active_job:
        raw_pid = active_job.get("pid")
        try:
            pid_int = int(raw_pid) if raw_pid is not None else 0
        except (TypeError, ValueError):
            pid_int = 0

        if pid_int <= 0 and _active_job_in_spawn_grace(active_job, active_path):
            log.info("[START_JOB] profile_id=%s active job spawn pending, skipping start", profile_id)
            return

        if pid_int > 0 and mgr.is_process_running(pid_int):
            active_cmd = _job_cmd_type(active_job)
            if active_cmd == "prepare_account" and cmd_type == "start_bot":
                log.info(
                    "[START_JOB] profile_id=%s start deferred to prepared runtime state=%s",
                    profile_id,
                    str(active_job.get("runtime_state") or "preparing"),
                )
                return
            if _same_logical_job(active_job, job):
                try:
                    job_file.unlink(missing_ok=True)
                except Exception:
                    pass
                log.info("Duplicate job ignored profile_id=%s cmd_type=%s (already active)", profile_id, cmd_type)
                return

            try:
                job_file.unlink(missing_ok=True)
            except Exception:
                pass
            log.info("[START_JOB] profile_id=%s already has active job, skipping start (single-owner)", profile_id)
            return
        try:
            active_path.unlink(missing_ok=True)
        except Exception as e:
            log.debug("Cleanup stale active job profile_id=%s error=%s", profile_id, e)
        mgr.forget_profile(profile_id)
        log.info("[START_JOB] profile_id=%s cleaned stale active (pid=%s dead or missing), allowing start", profile_id, raw_pid)

    warm_size = getattr(_env, "warm_pool_size", 0) or 0
    force_cold = getattr(_env, "force_cold_start", warm_size == 0)
    if not isinstance(force_cold, bool):
        force_cold = str(os.getenv("FORCE_COLD_START", "true" if warm_size == 0 else "false")).strip().lower() in {"1", "true", "yes", "on"}
    reserved_slot = _normalize_slot_id(job.get("slot_id"))
    if reserved_slot:
        reserved_ok, reserved_reason = _slot_accepts_user_job(reserved_slot, exclude_profile_id=profile_id)
        if not reserved_ok:
            log.error(
                "[ADMISSION_GUARD] reserved slot rejected profile_id=%s cmd_type=%s slot_id=%s reason=%s",
                profile_id,
                cmd_type,
                reserved_slot,
                reserved_reason,
            )
            _push_event(
                {
                    **job,
                    "event": "error",
                    "event_type": "error",
                    "cmd_type": cmd_type,
                    "requested_cmd_type": job.get("requested_cmd_type") or job.get("_incoming_cmd_type") or cmd_type,
                    "profile_id": profile_id,
                    "slot_id": reserved_slot,
                    "reason": reserved_reason,
                    "error": reserved_reason,
                }
            )
            try:
                job_file.unlink(missing_ok=True)
            except Exception:
                pass
            return

    _warm_idle_blocked = getattr(_env, "disable_warm_standby", False) or getattr(_env, "idle_template_mode", False)
    if not force_cold and not _warm_idle_blocked:
        warm_slots = _eligible_warm_slots()
        if warm_slots:
            sticky_slot = _normalize_slot_id(mgr.get_slot_for_account(profile_id))
            interactive_ready = set(_interactive_ready_slots())
            preferred = sticky_slot if sticky_slot and sticky_slot in warm_slots else warm_slots[0]
            if reserved_slot and reserved_slot in warm_slots:
                preferred = reserved_slot
            log.info("[START_JOB] profile_id=%s cmd_type=%s chose warm slot_id=%s", profile_id, cmd_type, preferred)
            if preferred in interactive_ready and not mgr.is_warm_slot(preferred):
                if _assign_to_attached_terminal_slot(job, profile_id, preferred, job_file):
                    return
                log.info("[START_JOB] profile_id=%s fallback to warm inbox after interactive attach failed", profile_id)
            elif _assign_to_warm_slot(job, profile_id, preferred, job_file):
                return
            log.info("[START_JOB] profile_id=%s fallback to cold after warm assign failed", profile_id)

    if reserved_slot and _interactive_mt5_handoff_required(reserved_slot):
        if _interactive_mt5_slot_ready(reserved_slot):
            log.info("[INTERACTIVE_MT5] reserved slot ready profile_id=%s slot_id=%s", profile_id, reserved_slot)
            ok = _assign_to_attached_terminal_slot(job, profile_id, reserved_slot, job_file)
            if ok:
                log.info("[START_JOB] profile_id=%s attach_existing_terminal ok", profile_id)
            else:
                log.warning("[START_JOB] profile_id=%s attach_existing_terminal failed", profile_id)
            return
        _request_interactive_mt5_slot(job, profile_id, reserved_slot, job_file)
        log.info("[INTERACTIVE_MT5] waiting for reserved slot readiness profile_id=%s slot_id=%s", profile_id, reserved_slot)
        return

    sticky_slot = _normalize_slot_id(mgr.get_slot_for_account(profile_id))
    free_slots = _eligible_free_slots(exclude_profile_id=profile_id)
    if (
        reserved_slot
        and mgr.is_slot_free(reserved_slot)
        and reserved_slot not in free_slots
        and _slot_accepts_user_job(reserved_slot, exclude_profile_id=profile_id)[0]
    ):
        free_slots.insert(0, reserved_slot)
    if not force_cold:
        log.info("[START_JOB] profile_id=%s cmd_type=%s no warm / using cold", profile_id, cmd_type)
    else:
        log.info("[START_JOB] profile_id=%s cmd_type=%s force_cold=true -> cold only", profile_id, cmd_type)

    if not free_slots:
        raw_free = mgr.free_slots(_env.max_slots)
        raw_warm = mgr.warm_slots_available()
        el_warm = _eligible_warm_slots()
        log.error(
            "[MINIAPP_LOGIN] ERROR no_free_slot_after_cooldown profile_id=%s cmd_type=%s "
            "diag raw_free=%s raw_warm=%s eligible_warm=%s eligible_free=%s max_slots=%s force_cold=%s",
            profile_id,
            cmd_type,
            len(raw_free),
            len(raw_warm),
            len(el_warm),
            len(free_slots),
            _env.max_slots,
            force_cold,
        )
        _push_event(
            {
                **job,
                "event": "error",
                "event_type": "error",
                "cmd_type": cmd_type,
                "requested_cmd_type": job.get("requested_cmd_type") or job.get("_incoming_cmd_type") or cmd_type,
                "profile_id": profile_id,
                "reason": "no_free_slot",
                "error": "no_free_slot",
            }
        )
        return

    preferred = sticky_slot if sticky_slot and sticky_slot in free_slots else free_slots[0]
    if reserved_slot and reserved_slot in free_slots:
        preferred = reserved_slot
    if _interactive_mt5_handoff_required(preferred):
        _request_interactive_mt5_slot(job, profile_id, preferred, job_file)
        log.info("[START_JOB] profile_id=%s cmd_type=%s queued interactive handoff slot_id=%s", profile_id, cmd_type, preferred)
        return
    log.info("[START_JOB] profile_id=%s cmd_type=%s assign_to_cold_slot slot_id=%s", profile_id, cmd_type, preferred)
    ok = _assign_to_cold_slot(job, profile_id, preferred, job_file)
    if ok:
        log.info("[START_JOB] profile_id=%s spawn_worker ok", profile_id)
    else:
        log.warning("[START_JOB] profile_id=%s spawn_worker failed", profile_id)



def run_job_watcher(poll_sec: float = 1.0) -> None:
    pending = _env.pending_jobs_dir()
    active = _env.active_jobs_dir()

    threading.Thread(target=_heartbeat_loop, daemon=True).start()

    _warm_blocked = getattr(_env, "disable_warm_standby", False) or getattr(_env, "idle_template_mode", False)
    raw_warm = getattr(_env, "warm_pool_size", 0) or 0
    warm_size = 0 if _warm_blocked else raw_warm
    if _warm_blocked and raw_warm > 0:
        log.info("[DISABLE_WARM_STANDBY] or [IDLE_TEMPLATE_MODE] warm_pool_size %s -> 0 (no warm maintainer)", raw_warm)
    if warm_size > 0:
        pool_eff = min(_env.max_slots, warm_size)
        threading.Thread(target=_warm_pool_maintainer, daemon=True).start()
        log.debug("[WARM_POOL] target=%s (WARM_POOL_SIZE capped by max_slots)", pool_eff)
        log.info("[WARM_POOL] started pool_size=%s", pool_eff)

    pending_resolved = pending.resolve()
    active_resolved = active.resolve()
    log.debug("[ORCHESTRATOR] watching pending=%s active=%s", pending_resolved, active_resolved)
    log.info("Job watcher started pending=%s active=%s (resolved pending=%s active=%s)", pending, active, pending_resolved, active_resolved)

    cooldown_sec = max(30, int(os.getenv("SLOT_RESPAWN_COOLDOWN_SEC", os.getenv("WARM_POOL_COOLDOWN_SEC", "120"))))
    janitor_every_sec = _float_env("ORCHESTRATOR_STORAGE_JANITOR_SEC", 300.0, 30.0)
    last_janitor_ts = 0.0

    while True:
        try:
            reaped_warm, reaped_profiles = mgr.reap_exited()
            if reaped_warm:
                now = time.monotonic()
                with _cooldown_lock:
                    for sid in reaped_warm:
                        _warm_fail_cooldown[sid] = now + cooldown_sec
                        log.info("Warm slot %s cooldown %ss", sid, cooldown_sec)
            for profile_id in reaped_profiles:
                active_fp = _env.active_jobs_dir() / f"{profile_id}.json"
                try:
                    current_job = _read_json_file(active_fp) if active_fp.is_file() else None
                except Exception:
                    current_job = None
                if isinstance(current_job, dict) and _job_needs_terminal_watch(current_job) and not _has_recent_intentional_stop(profile_id):
                    try:
                        current_job.update({
                            "pid": 0,
                            "spawn_pending": False,
                            "runtime_state": current_job.get("runtime_state") or "terminal_only",
                            "watch_mode": "terminal_only",
                            "worker_reaped_at": time.time(),
                        })
                        _write_json_file(active_fp, current_job)
                        if _should_log_self_heal(profile_id, "reaped_terminal_watch"):
                            log.info("Preserved active job for terminal watch profile_id=%s", profile_id)
                    except Exception as e:
                        log.debug("Failed preserve active job profile_id=%s error=%s", profile_id, e)
                    continue
                try:
                    active_fp.unlink(missing_ok=True)
                    log.info("Cleaned stale active job profile_id=%s", profile_id)
                except Exception as e:
                    log.debug("Failed cleanup active job profile_id=%s error=%s", profile_id, e)

            collapsed = _collapse_duplicate_account_sessions()
            if collapsed:
                log.warning("[ACCOUNT_GUARD] collapsed %s duplicate active runtime(s)", collapsed)

            files = [f for f in sorted(pending.iterdir()) if f.is_file() and f.suffix == ".json"]
            if files:
                log.info("[PENDING] detected %s pending file(s) names=%s", len(files), [f.name for f in files])
            purge_files: list[tuple[Path, str]] = []
            soft_stop_files: list[tuple[Path, str]] = []
            hard_stop_files: list[tuple[Path, str]] = []
            start_files = []

            use_soft = getattr(_env, "stop_bot_use_soft_detach", True)

            for f in files:
                parse_failed = False
                try:
                    job = _read_json_file(f)
                    cmd_type = _job_cmd_type(job)
                    log.info("[PENDING] file=%s cmd_type=%s profile_id=%s", f.name, cmd_type, (job.get("profile_id") or "").strip() or f.stem)
                except Exception as e:
                    parse_failed = True
                    cmd_type = ""
                    log.exception("[PENDING] read failed file=%s error=%s", f.name, e)
                
                try:
                    file_age = time.time() - f.stat().st_mtime
                except Exception:
                    file_age = 100  # File bá»‹ xoÃ¡ ngay lÃºc quÃ©t -> Cho vÃ o diá»‡n cÅ© Ä‘á»ƒ nhÃ¡nh dÆ°á»›i tá»± xá»­ lÃ½

                if (parse_failed or not cmd_type) and file_age < 5:
                    log.info("[PENDING] file too fresh and invalid/unparsed, skipping to avoid race condition: %s", f.name)
                    continue

                if cmd_type == "soft_detach":
                    _sdp = "soft_detach_"
                    profile_id = (job.get("profile_id") or "").strip() or (f.stem[len(_sdp):] if f.stem.startswith(_sdp) else f.stem)
                    soft_stop_files.append((f, profile_id))
                elif cmd_type == "stop_bot":
                    profile_id = (job.get("profile_id") or "").strip() or (f.stem[5:] if f.stem.startswith("stop_") else f.stem)
                    if use_soft:
                        soft_stop_files.append((f, profile_id))
                    else:
                        hard_stop_files.append((f, profile_id))
                elif cmd_type == "prepare_account":
                    start_files.append((f, job))
                elif cmd_type == "start_bot":
                    start_files.append((f, job))
                elif cmd_type == "profile_purge":
                    profile_id = (job.get("profile_id") or "").strip() or (
                        f.stem[6:] if f.stem.startswith("purge_") else f.stem
                    )
                    purge_files.append((f, profile_id))
                else:
                    log.warning("Unknown pending job ignored file=%s cmd_type=%s", f.name, cmd_type)
                    # ÄÆ°a logic xÃ³a vÃ o Ä‘Ãºng khá»‘i lá»‡nh nhÃ¡nh rÃ¡c, trÃ¡nh viá»‡c xÃ³a nháº§m lá»‡nh xá»‹n!
                    if file_age >= 5:
                        try:
                            f.unlink(missing_ok=True)
                        except Exception:
                            pass
                    else:
                        log.info("Skipping deletion of recent unknown file to avoid race condition: %s", f.name)

            for f, profile_id in purge_files:
                log.info("[PENDING] profile_purge file=%s profile_id=%s", f.name, profile_id)
                try:
                    _process_profile_purge_job(f, profile_id)
                except Exception as e:
                    log.exception("[PENDING] profile_purge failed file=%s profile_id=%s error=%s", f.name, profile_id, e)

            _process_detach_acks()

            for f, profile_id in soft_stop_files:
                log.info("[PENDING] soft_detach file=%s profile_id=%s", f.name, profile_id)
                _process_soft_detach_job(f, profile_id)

            for f, profile_id in hard_stop_files:
                log.info("[PENDING] hard stop file=%s profile_id=%s", f.name, profile_id)
                _process_hard_stop_job(f, profile_id)

            cold_limit = int(getattr(_env, "cold_start_concurrency", 2) or 2)
            start_count = 0

            for f, job in start_files:
                if start_count >= cold_limit:
                    break
                profile_id = (job.get("profile_id") or "").strip() or f.stem
                log.info("[PENDING] detected start file=%s cmd_type=%s profile_id=%s", f.name, _job_cmd_type(job), profile_id)
                try:
                    _process_start_job(f, profile_id)
                except Exception as e:
                    log.exception("[PENDING] _process_start_job failed file=%s profile_id=%s error=%s", f.name, profile_id, e)
                start_count += 1

            try:
                recover_mt5_jobs_once(_env, mgr, log, _recovery_state)
            except Exception as e:
                log.exception("[AUTO_RECOVERY] loop error: %s", e)

            _self_heal_orphan_active_jobs()

            now_mono = time.monotonic()
            if now_mono - last_janitor_ts >= janitor_every_sec:
                _cleanup_storage_sidecars()
                last_janitor_ts = now_mono

        except Exception as e:
            log.exception("job_watcher loop error: %s", e)

        time.sleep(poll_sec)


if __name__ == "__main__":
    run_job_watcher()
