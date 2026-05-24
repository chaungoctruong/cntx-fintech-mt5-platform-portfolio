from __future__ import annotations

import contextlib
import gc
import configparser
import importlib.util
import json
import os
import threading
import time
from pathlib import Path
from typing import Any

from .._deps import (
    hot_swap_precheck,
    kill_existing_terminal,
    mt5,
    mt5_login_with_timeout,
    prepare_files,
    verify_login_session,
)
from ..active_job_owner import can_update_active_job_from_worker, preserve_launcher_pid_on_foreign_update
from ..env_helpers import _runner_env_storage, _warm_inbox_after_detach
from ..events import _make_error_event, _push_event
from ..execution_bridge import start_worker_execution_bridge
from runner.mt5_executor.ea_bridge_runtime import (
    check_ea_bridge_ready_once,
    ea_bridge_enabled,
    prepare_ea_bridge_slot,
    start_ea_file_execution_bridge,
    wait_for_ea_bridge_ready,
)
from runner.mt5_executor.direct_ea_runtime import (
    direct_ea_runtime_allowed,
    direct_ea_runtime_enabled,
    prepare_direct_ea_slot,
)
from ..heartbeat import _heartbeat_extra_from_job, _heartbeat_loop
from ..lifecycle import (
    _detach_signal_watcher,
    _emit_ready_or_prepared,
    _hold_prepared_session,
    _perform_soft_detach_cleanup,
    _read_detach_signal,
    _write_detach_ack_file,
)
from ..mt5_core import (
    _safe_mt5_init_with_retry,
    _spawn_mt5_for_ea_bridge_and_wait,
    _wait_for_broker_connection,
    classify_terminal_log_failure_reason,
)
from ..strategy import _run_strategy
from .guards import local_bot_trading_is_locked
from runner.schemas.bot_runtime_classifier import BotRuntimeKind, classify_bot_runtime

try:
    from runner.app.shared.runtime_secrets import consume_runtime_password_secret
except Exception:
    from shared.runtime_secrets import consume_runtime_password_secret

try:
    from runner.runtime_launcher.snapshot_store import (
        load_snapshot_envelope,
        save_snapshot_envelope,
        snapshot_path_for_job,
    )
except Exception:
    _snapshot_store_path = Path(__file__).resolve().parents[4] / "runtime_launcher" / "snapshot_store.py"
    _snapshot_spec = importlib.util.spec_from_file_location(
        "runner.runtime_launcher.snapshot_store",
        str(_snapshot_store_path),
    )
    if _snapshot_spec is None or _snapshot_spec.loader is None:
        raise
    _snapshot_module = importlib.util.module_from_spec(_snapshot_spec)
    _snapshot_spec.loader.exec_module(_snapshot_module)
    load_snapshot_envelope = _snapshot_module.load_snapshot_envelope
    save_snapshot_envelope = _snapshot_module.save_snapshot_envelope
    snapshot_path_for_job = _snapshot_module.snapshot_path_for_job


def _read_json_file(path: Path) -> dict[str, Any]:
    with open(path, "r", encoding="utf-8") as fp:
        data = json.load(fp)
    return data if isinstance(data, dict) else {}


def _truthy(value: Any) -> bool:
    return str(value or "").strip().lower() in {"1", "true", "yes", "on"}


def _first_text(*values: Any) -> str:
    for value in values:
        text = str(value or "").strip()
        if text:
            return text
    return ""


def _job_is_backend_executor_only(job: dict[str, Any]) -> bool:
    return classify_bot_runtime(job).is_backend_signal_executor


def _job_runs_local_windows_strategy(job: dict[str, Any]) -> bool:
    return classify_bot_runtime(job).kind in {
        BotRuntimeKind.WINDOWS_PYTHON_MT5,
        BotRuntimeKind.WINDOWS_RUNNER,
    }


def _read_text_auto(path: Path) -> str:
    raw = path.read_bytes()
    for enc in ("utf-16le", "utf-8", "utf-8-sig", "cp1252"):
        try:
            return raw.decode(enc)
        except Exception:
            continue
    return raw.decode("utf-8", errors="ignore")


def _slot_terminal_log_contains(slot_dir: str, needle: str) -> bool:
    needle_lower = str(needle or "").strip().lower()
    if not needle_lower:
        return False
    candidates: list[Path] = []
    for name in ("logs", "Logs"):
        log_dir = Path(slot_dir) / name
        if not log_dir.is_dir():
            continue
        candidates.extend(path for path in log_dir.glob("*.log") if len(path.stem) == 8 and path.stem.isdigit())
    for path in sorted(candidates, key=lambda p: p.stat().st_mtime if p.exists() else 0.0, reverse=True)[:3]:
        try:
            if needle_lower in _read_text_auto(path).lower():
                return True
        except Exception:
            continue
    return False


def _slot_terminal_log_failure_reason(slot_dir: str) -> str:
    candidates: list[Path] = []
    for name in ("logs", "Logs"):
        log_dir = Path(slot_dir) / name
        if not log_dir.is_dir():
            continue
        candidates.extend(path for path in log_dir.glob("*.log") if len(path.stem) == 8 and path.stem.isdigit())
    for path in sorted(candidates, key=lambda p: p.stat().st_mtime if p.exists() else 0.0, reverse=True)[:3]:
        try:
            reason = classify_terminal_log_failure_reason(_read_text_auto(path))
        except Exception:
            reason = ""
        if reason:
            return reason
    return ""


def _env_flag(name: str, default: bool = False) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return bool(default)
    return str(raw).strip().lower() in ("1", "true", "yes", "on")


def _skip_attached_start_mt5_checks(cmd_type: str, *, already_initialized: bool, prepare_only: bool) -> bool:
    return (
        str(cmd_type or "").strip().lower() == "start_bot"
        and bool(already_initialized)
        and not bool(prepare_only)
        and _env_flag("START_BOT_ATTACHED_SKIP_MT5_INIT", True)
    )


def _load_slot_credentials_from_terminal(terminal_path: str) -> dict[str, Any]:
    terminal = str(terminal_path or "").strip()
    if not terminal:
        return {}
    slot_dir = Path(terminal).resolve().parent
    if not slot_dir.is_dir():
        return {}

    candidates = [
        slot_dir / "config" / "common.ini",
        slot_dir / "config" / "config.ini",
    ]
    for fp in candidates:
        if not fp.is_file():
            continue
        try:
            text = _read_text_auto(fp)
        except Exception:
            continue
        parser = configparser.ConfigParser(interpolation=None)
        try:
            parser.read_string(text)
        except Exception:
            continue
        if not parser.has_section("Common"):
            continue
        common = parser["Common"]
        login_raw = str(common.get("Login", "") or "").strip()
        password = str(common.get("Password", "") or "").strip()
        server = str(common.get("Server", "") or "").strip()
        try:
            login = int(login_raw) if login_raw else 0
        except Exception:
            login = 0
        if login > 0 and password and server:
            return {
                "account_login": login,
                "account_password": password,
                "account_server": server,
                "_cred_source": fp.name,
            }
    return {}


def _env_flag(name: str, default: bool) -> bool:
    raw = str(os.getenv(name, "1" if default else "0") or "").strip().lower()
    return raw in {"1", "true", "yes", "on"}


def _strict_db_credential_source_enabled() -> bool:
    return _env_flag("RUNNER_STRICT_DB_CREDENTIAL_SOURCE", True)


def _legacy_slot_credential_fallback_enabled() -> bool:
    # Product policy: every user login/start must use credentials from the
    # current backend command/runtime secret, never stale credentials from a
    # previous slot config.
    return False


def _parse_mt5_login(value: Any) -> int:
    try:
        return int(str(value or "").strip() or "0")
    except Exception:
        return 0


def _runtime_credentials_complete(login: int, password: str, server: str) -> bool:
    return bool(int(login or 0) > 0 and str(password or "").strip() and str(server or "").strip())


def _write_json_file(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    body = json.dumps(data, ensure_ascii=False)
    last_exc: Exception | None = None
    for attempt in range(8):
        tmp = path.with_name(f"{path.name}.{os.getpid()}.{time.time_ns()}.tmp")
        try:
            with open(tmp, "w", encoding="utf-8") as fp:
                fp.write(body)
            os.replace(str(tmp), str(path))
            return
        except PermissionError as exc:
            last_exc = exc
        except OSError as exc:
            last_exc = exc
            if getattr(exc, "winerror", None) not in {32, 33}:
                raise
        finally:
            try:
                tmp.unlink(missing_ok=True)
            except Exception:
                pass
        time.sleep(min(0.05 * (attempt + 1), 0.4))
    raise last_exc or RuntimeError(f"failed to write json state: {path}")


def _active_job_path(profile_id: str) -> Path:
    return _runner_env_storage().active_jobs_dir().resolve() / f"{profile_id}.json"


def _active_job_current_for_running(profile_id: str, log, *, job: dict[str, Any], slot_id: str) -> bool:
    path = _active_job_path(profile_id)
    if not path.exists():
        log.warning("[ACTIVE_JOB] running guard blocked profile_id=%s slot_id=%s reason=no_active_job", profile_id, slot_id)
        return False
    try:
        data = _read_json_file(path)
    except Exception as exc:
        log.warning("[ACTIVE_JOB] running guard blocked profile_id=%s slot_id=%s reason=read_failed err=%s", profile_id, slot_id, exc)
        return False
    runtime_state = str(data.get("runtime_state") or "").strip().lower()
    if runtime_state in {"stopped", "stopping", "detaching", "detaching_prepared"} or runtime_state.startswith("fatal_"):
        log.warning("[ACTIVE_JOB] running guard blocked profile_id=%s slot_id=%s reason=terminal_state runtime_state=%s", profile_id, slot_id, runtime_state)
        return False
    expected_deployment = str(job.get("deployment_id") or "").strip()
    recorded_deployment = str(data.get("deployment_id") or "").strip()
    if expected_deployment and recorded_deployment and expected_deployment != recorded_deployment:
        log.warning("[ACTIVE_JOB] running guard blocked profile_id=%s slot_id=%s reason=deployment_mismatch expected=%s recorded=%s", profile_id, slot_id, expected_deployment, recorded_deployment)
        return False
    allowed, recorded_pid_int, _ = can_update_active_job_from_worker(
        data,
        profile_id=profile_id,
        slot_id=slot_id,
        my_pid=os.getpid(),
        runtime_owner_token=str(job.get("runtime_owner_token") or os.getenv("RUNNER_RUNTIME_OWNER_TOKEN") or ""),
        runtime_generation=job.get("runtime_generation") or os.getenv("RUNNER_RUNTIME_GENERATION"),
    )
    if not allowed:
        log.warning("[ACTIVE_JOB] running guard blocked profile_id=%s slot_id=%s reason=owner_mismatch recorded_pid=%s", profile_id, slot_id, recorded_pid_int)
    return bool(allowed)


def _update_active_job(profile_id: str, log, **patch: Any) -> None:
    path = _active_job_path(profile_id)
    if not path.exists():
        return
    my_pid = os.getpid()
    try:
        data = _read_json_file(path)
    except Exception as e:
        log.debug("[ACTIVE_JOB] read failed profile_id=%s err=%s", profile_id, e)
        data = {"profile_id": profile_id}
    recorded_pid = data.get("pid")
    try:
        recorded_pid_int = int(recorded_pid) if recorded_pid is not None else 0
    except Exception:
        recorded_pid_int = 0
    allowed, recorded_pid_int, foreign_owner = can_update_active_job_from_worker(
        data,
        profile_id=profile_id,
        slot_id=str(patch.get("slot_id") or data.get("slot_id") or ""),
        my_pid=my_pid,
        runtime_owner_token=str(patch.get("runtime_owner_token") or os.getenv("RUNNER_RUNTIME_OWNER_TOKEN") or ""),
        runtime_generation=patch.get("runtime_generation") or os.getenv("RUNNER_RUNTIME_GENERATION"),
    )
    if not allowed:
        log.debug(
            "[ACTIVE_JOB] skip foreign owner update profile_id=%s my_pid=%s recorded_pid=%s",
            profile_id,
            my_pid,
            recorded_pid_int,
        )
        return
    preserve_launcher_pid_on_foreign_update(
        data,
        my_pid=my_pid,
        recorded_pid=recorded_pid_int,
        foreign_owner=foreign_owner,
    )
    remove_keys_raw = patch.pop("_remove_keys", ()) or ()
    try:
        remove_keys = {str(key) for key in remove_keys_raw}
    except Exception:
        remove_keys = set()
    for key in remove_keys:
        data.pop(key, None)
    protected_patch_keys = {"runtime_owner_token", "runtime_generation"}
    update = {k: v for k, v in patch.items() if v is not None and k not in protected_patch_keys}
    if foreign_owner and "pid" in update:
        update.pop("pid", None)
    data.update(update)
    try:
        _write_json_file(path, data)
    except Exception as e:
        log.debug("[ACTIVE_JOB] write failed profile_id=%s err=%s", profile_id, e)


def _mark_active_job_fatal(
    profile_id: str,
    log,
    *,
    reason: str,
    message: str | None = None,
    block_sec: float | None = None,
    owner_job: dict[str, Any] | None = None,
    runtime_state: str = "fatal_login_error",
) -> None:
    if block_sec is None:
        try:
            block_sec = max(300.0, float(os.getenv("MT5_FATAL_RECOVERY_BLOCK_SEC", "900") or 900.0))
        except Exception:
            block_sec = 900.0
    try:
        _update_active_job(
            profile_id,
            log,
            pid=0,
            spawn_pending=False,
            watch_mode="fatal_blocked",
            runtime_state=str(runtime_state or "fatal_login_error").strip() or "fatal_login_error",
            last_failure_reason=str(reason or "").strip() or "fatal_login_error",
            last_failure_message=str(message or "").strip(),
            fatal_recovery_block_until=time.time() + float(block_sec),
            runtime_owner_token=(owner_job or {}).get("runtime_owner_token"),
            runtime_generation=(owner_job or {}).get("runtime_generation"),
        )
    except Exception as e:
        log.debug("[ACTIVE_JOB] fatal mark failed profile_id=%s reason=%s err=%s", profile_id, reason, e)


def _mark_active_job_terminal(
    profile_id: str,
    log,
    *,
    reason: str,
    runtime_state: str = "stopped",
    message: str | None = None,
) -> None:
    try:
        _update_active_job(
            profile_id,
            log,
            pid=0,
            spawn_pending=False,
            watch_mode="",
            runtime_state=runtime_state,
            last_failure_reason=str(reason or "").strip() or runtime_state,
            last_failure_message=str(message or "").strip(),
        )
    except Exception as e:
        log.debug("[ACTIVE_JOB] terminal mark failed profile_id=%s reason=%s err=%s", profile_id, reason, e)


def _mark_active_job_running(
    profile_id: str,
    log,
    *,
    job: dict[str, Any],
    slot_id: str,
    terminal_path: str,
    bridge_mode: str = "",
) -> bool:
    try:
        if not _active_job_current_for_running(profile_id, log, job=job, slot_id=slot_id):
            return False
        _update_active_job(
            profile_id,
            log,
            pid=os.getpid(),
            slot_id=slot_id,
            terminal_path=terminal_path,
            spawn_pending=False,
            watch_mode="running",
            runtime_state="running",
            last_failure_reason="",
            last_failure_message="",
            bridge_available=True if bridge_mode else None,
            execution_bridge_mode=bridge_mode or None,
            runtime_owner_token=job.get("runtime_owner_token"),
            runtime_generation=job.get("runtime_generation"),
        )
        log.info(
            "[ACTIVE_JOB] running marked profile_id=%s slot_id=%s bridge_mode=%s",
            profile_id,
            slot_id,
            bridge_mode or "",
        )
        return True
    except Exception as e:
        log.debug("[ACTIVE_JOB] running mark failed profile_id=%s slot_id=%s err=%s", profile_id, slot_id, e)
        return False


def _consume_runtime_password_ref(job: dict[str, Any], log, profile_id: str) -> str:
    ref = job.get("credential_ref")
    if not isinstance(ref, dict):
        return ""
    try:
        password = consume_runtime_password_secret(_runner_env_storage(), ref, profile_id=profile_id)
    except Exception as exc:
        log.warning(
            "[RUNTIME_SECRET] consume failed profile_id=%s reason=%s",
            profile_id,
            str(exc),
        )
        return ""
    job["account_password"] = password
    job.pop("password", None)
    job["password_present"] = True
    job["account_password_present"] = True
    try:
        _update_active_job(
            profile_id,
            log,
            password_present=True,
            account_password_present=True,
            credential_ref_consumed=True,
            credential_ref_consumed_at=time.time(),
            _remove_keys=("credential_ref", "account_password", "password"),
        )
    except Exception:
        pass
    return password


def _prepared_start_path(profile_id: str) -> Path:
    return _runner_env_storage().pending_jobs_dir().resolve() / f"{profile_id}.json"


def _consume_prepared_start_job(profile_id: str, slot_id: str, terminal_path: str, log) -> dict[str, Any] | None:
    path = _prepared_start_path(profile_id)
    if not path.is_file():
        return None
    try:
        job = _read_json_file(path)
    except Exception as e:
        log.warning("[PREPARED] start read failed profile_id=%s err=%s", profile_id, e)
        try:
            path.unlink(missing_ok=True)
        except Exception:
            pass
        return None
    if str(job.get("cmd_type") or "").strip().lower() != "start_bot":
        return None
    try:
        path.unlink(missing_ok=True)
    except Exception:
        pass
    job.update({
        "profile_id": profile_id,
        "slot_id": slot_id,
        "terminal_path": terminal_path,
        "runtime_attach": "prepared",
    })
    return job


def _fail_pending_start_job(profile_id: str, reason: str, message: str, log) -> None:
    path = _prepared_start_path(profile_id)
    if not path.is_file():
        return
    try:
        pending_job = _read_json_file(path)
    except Exception as e:
        log.debug("[PREPARED] pending start read failed profile_id=%s err=%s", profile_id, e)
        pending_job = {}
    try:
        path.unlink(missing_ok=True)
    except Exception:
        pass
    if str(pending_job.get("cmd_type") or "").strip().lower() == "start_bot":
        _push_event(_make_error_event(pending_job, reason, message, "start_bot"))


def _cleanup_detach_signal(profile_id: str) -> None:
    try:
        env = _runner_env_storage()
        (env.detach_signals_dir().resolve() / f"{profile_id}.json").unlink(missing_ok=True)
    except Exception:
        pass


def _stop_should_keep_prepared(profile_id: str) -> bool:
    cfg = _runner_env_storage()
    if not bool(getattr(cfg, "stop_bot_keep_prepared_session", False)):
        return False
    if bool(getattr(cfg, "kill_terminal_on_stop", False)) or bool(getattr(cfg, "kill_terminal_on_detach", False)):
        return False
    signal_meta = _read_detach_signal(profile_id)
    requested = str(
        signal_meta.get("requested_cmd_type")
        or signal_meta.get("cmd_type")
        or ""
    ).strip().lower()
    if requested != "stop_bot":
        return False
    if str(signal_meta.get("keep_prepared_session") or "").strip().lower() in {"0", "false", "no", "off"}:
        return False
    return True


def _detach_join_timeout(profile_id: str) -> float:
    signal_meta = _read_detach_signal(profile_id)
    requested = str(signal_meta.get("requested_cmd_type") or signal_meta.get("cmd_type") or "").strip().lower()
    if requested == "stop_bot":
        try:
            return max(0.2, float(signal_meta.get("strategy_join_timeout_sec") or 0.0))
        except Exception:
            pass
        try:
            return max(0.2, float(getattr(_runner_env_storage(), "stop_bot_strategy_join_timeout_sec", 1.0) or 1.0))
        except Exception:
            return 1.0
    return float(os.getenv("STRATEGY_DETACH_JOIN_TIMEOUT_SEC", "45"))


def _hold_prepared_after_stop(
    job: dict[str, Any],
    log,
    terminal_path: str,
    slot_dir: str,
    profile_id: str,
    slot_id: str,
) -> str | None:
    cfg = _runner_env_storage()
    signal_meta = _read_detach_signal(profile_id)
    command_meta = dict(job or {})
    command_meta.update({k: v for k, v in signal_meta.items() if v not in (None, "")})
    prepared_expires_at = int(time.time() + float(getattr(cfg, "prepared_session_ttl_sec", 300.0) or 300.0))
    _update_active_job(
        profile_id,
        log,
        runtime_state="prepared_waiting",
        prepared_at=int(time.time()),
        prepared_expires_at=prepared_expires_at,
        cmd_id="",
        cmd_type="prepare_account",
        requested_cmd_type="prepare_account",
        terminal_path=terminal_path,
        slot_id=slot_id,
        deployment_id="",
        strategy_id="",
        spawn_pending=False,
        watch_mode="",
    )
    try:
        _write_detach_ack_file(
            profile_id,
            slot_id,
            ok=True,
            reason="",
            terminal_killed=False,
            slot_release_mode="prepared",
            command_meta=command_meta,
        )
    finally:
        _cleanup_detach_signal(profile_id)
    log.info(
        "[PREPARED] stop_bot -> prepared_waiting profile_id=%s slot_id=%s expires_at=%s",
        profile_id,
        slot_id,
        prepared_expires_at,
    )

    detach_requested = threading.Event()
    stop_prepare_watch = threading.Event()
    threading.Thread(
        target=_detach_signal_watcher,
        args=(profile_id, stop_prepare_watch, detach_requested, log),
        daemon=True,
    ).start()
    hold_result = _hold_prepared_session(
        job,
        profile_id,
        slot_id,
        log,
        detach_requested=detach_requested,
        start_loader=lambda: _consume_prepared_start_job(profile_id, slot_id, terminal_path, log),
    )
    stop_prepare_watch.set()

    if isinstance(hold_result, dict) and hold_result:
        start_job = hold_result
        _update_active_job(
            profile_id,
            log,
            runtime_state="starting_from_prepared",
            cmd_id=start_job.get("cmd_id"),
            cmd_type=start_job.get("cmd_type") or "start_bot",
            requested_cmd_type=start_job.get("requested_cmd_type") or start_job.get("_incoming_cmd_type") or "start_bot",
            deployment_id=start_job.get("deployment_id"),
            telegram_id=start_job.get("telegram_id"),
            created_at=start_job.get("created_at"),
            strategy_id=start_job.get("strategy_id") or start_job.get("bot_code"),
            terminal_path=terminal_path,
            slot_id=slot_id,
        )
        return run_bot(
            start_job,
            log,
            already_initialized=True,
            startup_watchdog_cancel=None,
            prepared_session=True,
        )

    if hold_result == "detach":
        _update_active_job(profile_id, log, runtime_state="detaching_prepared")
        _fail_pending_start_job(profile_id, "detached_before_start", "prepared session detached before start", log)
        detach_cleanup_ok = _perform_soft_detach_cleanup(job, log, terminal_path, slot_dir, profile_id, slot_id)
        return "warm_loop" if detach_cleanup_ok and _warm_inbox_after_detach(_runner_env_storage()) else None

    log.info("[PREPARED] stop-prepared ttl expired profile_id=%s slot_id=%s", profile_id, slot_id)
    _mark_active_job_terminal(
        profile_id,
        log,
        reason="prepared_session_expired",
        runtime_state="stopped",
        message="prepared_session_expired",
    )
    _cleanup_failed_mt5_session(
        job,
        log,
        terminal_path,
        slot_dir,
        profile_id,
        slot_id,
        reason="prepared_session_expired",
    )
    return None


def _cleanup_failed_mt5_session(
    job: dict[str, Any],
    log,
    terminal_path: str,
    slot_dir: str,
    profile_id: str,
    slot_id: str,
    *,
    reason: str,
) -> None:
    requested_cmd_type = str(
        job.get("requested_cmd_type")
        or job.get("_incoming_cmd_type")
        or job.get("cmd_type")
        or ""
    ).strip().lower()
    if requested_cmd_type == "start_bot":
        cfg = _runner_env_storage()
        clean_failed_start = (
            _truthy(job.get("clean_slot_start"))
            or _truthy(job.get("force_cleanup_on_ipc_retry"))
            or bool(getattr(cfg, "clean_slot_runtime_enabled", False))
            or bool(getattr(cfg, "kill_terminal_before_start", False))
        )
        if clean_failed_start:
            killed_pids: list[int] = []
            terminal_gone = True
            runtime_removed = 0
            stale_removed = 0
            log.info(
                "[MT5_FAILED_START_CLEANUP_BEGIN] profile_id=%s slot_id=%s terminal=%s reason=%s",
                profile_id,
                slot_id,
                terminal_path,
                reason,
            )
            if mt5:
                try:
                    mt5.shutdown()
                    log.info("[MT5_FAILED_START_CLEANUP] mt5.shutdown detached worker IPC slot_id=%s", slot_id)
                except Exception as exc:
                    log.debug("[MT5_FAILED_START_CLEANUP] mt5.shutdown err=%s", exc)
            try:
                from runner.app.shared.execution_artifacts import clear_slot_execution_artifacts
                from runner.app.shared.terminal_process import assert_no_terminal_for_path, kill_exact_terminal_path
                from runner.app.worker.mt5_surgeon import (
                    cleanup_mt5_runtime_state,
                    cleanup_stale_mt5_ipc_artifacts,
                    purge_appdata_hashes_for_slot,
                )
            except Exception:
                from shared.execution_artifacts import clear_slot_execution_artifacts
                from shared.terminal_process import assert_no_terminal_for_path, kill_exact_terminal_path
                from worker.mt5_surgeon import (
                    cleanup_mt5_runtime_state,
                    cleanup_stale_mt5_ipc_artifacts,
                    purge_appdata_hashes_for_slot,
                )

            try:
                if terminal_path:
                    killed_pids = kill_exact_terminal_path(terminal_path, timeout_sec=5.0)
                    terminal_gone = assert_no_terminal_for_path(terminal_path)
            except Exception as exc:
                terminal_gone = False
                log.warning("[MT5_FAILED_START_CLEANUP] terminal kill failed slot_id=%s err=%s", slot_id, exc)
            try:
                clear_slot_execution_artifacts(cfg, slot_id)
            except Exception as exc:
                log.debug("[MT5_FAILED_START_CLEANUP] execution artifact cleanup failed slot_id=%s err=%s", slot_id, exc)
            try:
                runtime_removed = len(cleanup_mt5_runtime_state(slot_dir))
            except Exception as exc:
                log.debug("[MT5_FAILED_START_CLEANUP] runtime cleanup failed slot_id=%s err=%s", slot_id, exc)
            try:
                stale_removed = len(cleanup_stale_mt5_ipc_artifacts(slot_dir))
            except Exception as exc:
                log.debug("[MT5_FAILED_START_CLEANUP] stale artifact cleanup failed slot_id=%s err=%s", slot_id, exc)
            appdata_removed = 0
            try:
                appdata_removed = len(purge_appdata_hashes_for_slot(slot_dir))
            except Exception as exc:
                log.debug("[MT5_FAILED_START_CLEANUP] appdata hash cleanup failed slot_id=%s err=%s", slot_id, exc)
            log.info(
                "[MT5_FAILED_START_CLEANUP_DONE] profile_id=%s slot_id=%s terminal=%s killed_pids=%s terminal_gone=%s runtime_removed=%s stale_removed=%s appdata_removed=%s reason=%s",
                profile_id,
                slot_id,
                terminal_path,
                killed_pids,
                terminal_gone,
                runtime_removed,
                stale_removed,
                appdata_removed,
                reason,
            )
            return

        try:
            from worker.mt5_idle_cleanup import preserve_user_terminal_after_bot_stop
        except ImportError:
            from runner.app.worker.mt5_idle_cleanup import preserve_user_terminal_after_bot_stop

        # Failed START_BOT must clean up only this bot worker/cmd path and
        # preserve the current slot MT5 for the next hot-swap attempt.
        preserve_user_terminal_after_bot_stop(
            log,
            _runner_env_storage(),
            terminal_path,
            slot_dir,
            profile_id,
            slot_id,
            reason=f"start_bot_failed:{reason}",
        )
        return

    try:
        from worker.mt5_idle_cleanup import idle_session_end_cleanup
    except ImportError:
        from runner.app.worker.mt5_idle_cleanup import idle_session_end_cleanup

    log.info(
        "[TERMINAL_PRESERVE_CLEANUP] begin cmd_id=%s cmd_type=%s profile_id=%s slot_id=%s reason=%s",
        job.get("cmd_id"),
        job.get("cmd_type"),
        profile_id,
        slot_id,
        reason,
    )
    try:
        idle_session_end_cleanup(
            log,
            _runner_env_storage(),
            terminal_path,
            slot_dir,
            profile_id,
            slot_id,
            reason=reason,
        )
    except Exception as e:
        log.warning(
            "[TERMINAL_PRESERVE_CLEANUP] failed cmd_id=%s profile_id=%s slot_id=%s err=%s",
            job.get("cmd_id"),
            profile_id,
            slot_id,
            e,
        )
    else:
        log.info(
            "[TERMINAL_PRESERVE_CLEANUP] complete cmd_id=%s profile_id=%s slot_id=%s",
            job.get("cmd_id"),
            profile_id,
            slot_id,
        )


def _slot_is_always_on_runtime(slot_id: str, cfg: Any | None = None) -> bool:
    try:
        if cfg is None:
            cfg = _runner_env_storage()
        checker = getattr(cfg, "slot_is_always_on", None)
        if callable(checker):
            return bool(checker(slot_id))
    except Exception:
        return False
    return False


def _verify_prepared_runtime(job: dict[str, Any], log, profile_id: str, slot_id: str) -> bool:
    if ea_bridge_enabled("start_bot"):
        log.info(
            "[START_RUNTIME_REUSE] prepared_session_ipc_verify_skipped profile_id=%s slot_id=%s reason=ea_bridge_ready_gate",
            profile_id,
            slot_id,
        )
        return True
    login = _parse_mt5_login(job.get("account_login") or job.get("login") or 0)
    server = str(job.get("account_server") or job.get("server") or "").strip()
    ok_v, why_v = verify_login_session(mt5, int(login), server, log, slot_id, profile_id)
    if not ok_v:
        _push_event(_make_error_event(job, "mt5_login_failed", why_v, "start_bot"))
        return False
    return True


def _terminal_trade_ready_state(
    *,
    expected_terminal_path: str = "",
    expected_login: int | str | None = None,
    expected_server: str = "",
) -> tuple[bool, str, bool | None, bool | None]:
    if mt5 is None:
        return False, "mt5_module_missing", None, None
    try:
        terminal = mt5.terminal_info()
    except Exception as exc:
        return False, f"terminal_info_exception:{exc}", None, None
    try:
        account = mt5.account_info()
    except Exception as exc:
        return False, f"account_info_exception:{exc}", None, None
    if terminal is None:
        return False, "terminal_info_none", None, None
    if account is None:
        return False, "account_info_none", None, None
    if expected_terminal_path:
        try:
            from pathlib import Path as _Path

            expected_exe = _Path(expected_terminal_path).resolve()
            expected_dir = expected_exe.parent.resolve()
            actual_values = [
                str(getattr(terminal, "path", "") or "").strip(),
                str(getattr(terminal, "data_path", "") or "").strip(),
            ]
            actual_paths = []
            for value in actual_values:
                if not value:
                    continue
                try:
                    actual_paths.append(_Path(value).resolve())
                except Exception:
                    continue
            if not actual_paths:
                return False, "terminal_path_unavailable", None, None
            if actual_paths and not any(path == expected_exe or path == expected_dir for path in actual_paths):
                return False, "terminal_path_mismatch", None, None
        except Exception:
            return False, "terminal_path_check_failed", None, None
    terminal_allowed = bool(getattr(terminal, "trade_allowed", True))
    account_allowed = bool(getattr(account, "trade_allowed", True))
    if expected_login not in (None, ""):
        try:
            expected_login_text = str(int(expected_login))
        except Exception:
            expected_login_text = str(expected_login or "").strip()
        actual_login_text = str(getattr(account, "login", "") or "").strip()
        if expected_login_text and actual_login_text != expected_login_text:
            return False, "account_login_mismatch", terminal_allowed, account_allowed
    if expected_server:
        actual_server = str(getattr(account, "server", "") or "").strip()
        if not actual_server:
            return False, "account_server_unavailable", terminal_allowed, account_allowed
        if actual_server.lower() != str(expected_server or "").strip().lower():
            return False, "account_server_mismatch", terminal_allowed, account_allowed
    if not account_allowed:
        return False, "account_trade_not_allowed", terminal_allowed, account_allowed
    if not terminal_allowed:
        return False, "terminal_trade_not_allowed", terminal_allowed, account_allowed
    return True, "ok", terminal_allowed, account_allowed


def _enable_runtime_algo_config(
    *,
    terminal_path: str,
    login: int,
    password: str,
    server: str,
    log,
    profile_id: str,
    slot_id: str,
) -> None:
    try:
        try:
            from worker.mt5_surgeon import clear_slot_mql5_runtime_surface, set_experts_enabled_for_runtime, write_config_ini
        except ImportError:
            from runner.app.worker.mt5_surgeon import clear_slot_mql5_runtime_surface, set_experts_enabled_for_runtime, write_config_ini
        write_config_ini(
            terminal_path=terminal_path,
            login=int(login),
            password=password,
            server=server,
            warm_mode=False,
        )
        set_experts_enabled_for_runtime(terminal_path, runtime_log=log)
        clear_slot_mql5_runtime_surface(terminal_path)
        log.info(
            "[AUTOTRADING] config enabled profile_id=%s slot_id=%s terminal=%s",
            profile_id,
            slot_id,
            terminal_path,
        )
    except Exception as exc:
        log.warning(
            "[AUTOTRADING] config enable failed profile_id=%s slot_id=%s err=%s",
            profile_id,
            slot_id,
            exc,
        )


def _clear_runtime_mql_surface(terminal_path: str, log, profile_id: str, slot_id: str) -> None:
    try:
        try:
            from worker.mt5_surgeon import clear_slot_mql5_runtime_surface
        except ImportError:
            from runner.app.worker.mt5_surgeon import clear_slot_mql5_runtime_surface
        clear_slot_mql5_runtime_surface(terminal_path)
    except Exception as exc:
        log.debug("[AUTOTRADING] MQL surface cleanup skipped profile_id=%s slot_id=%s err=%s", profile_id, slot_id, exc)


def _hold_backend_executor_bridge(
    job: dict[str, Any],
    log,
    *,
    profile_id: str,
    slot_id: str,
    terminal_path: str,
    slot_dir: str,
    stop_hb: threading.Event,
    worker_exec_bridge_thread: threading.Thread | None,
) -> str | None:
    """Keep the MT5 execution bridge alive for Linux-owned webhook bots."""

    detach_requested = threading.Event()
    hb_thread = threading.Thread(
        target=_heartbeat_loop,
        args=(
            slot_id,
            profile_id,
            stop_hb,
            float(os.getenv("HEARTBEAT_SEC", "5")),
            _heartbeat_extra_from_job(
                job,
                cmd_type="start_bot",
                prepared=False,
                terminal_path=terminal_path,
            ),
        ),
        daemon=True,
    )
    hb_thread.start()
    threading.Thread(
        target=_detach_signal_watcher,
        args=(profile_id, stop_hb, detach_requested, log),
        daemon=True,
    ).start()
    log.info(
        "[BACKEND_EXECUTOR_ONLY] bridge_hold_start profile_id=%s slot_id=%s terminal_path=%s",
        profile_id,
        slot_id,
        terminal_path,
    )

    keep_prepared_after_stop = False
    detach_cleanup_ok = False
    try:
        while not stop_hb.is_set():
            if detach_requested.is_set():
                break
            if worker_exec_bridge_thread is not None and not worker_exec_bridge_thread.is_alive():
                log.error(
                    "[BACKEND_EXECUTOR_ONLY] bridge_thread_stopped profile_id=%s slot_id=%s",
                    profile_id,
                    slot_id,
                )
                break
            time.sleep(0.15)
    finally:
        if detach_requested.is_set():
            keep_prepared_after_stop = _stop_should_keep_prepared(profile_id)
            if keep_prepared_after_stop:
                detach_cleanup_ok = True
            else:
                try:
                    detach_cleanup_ok = _perform_soft_detach_cleanup(job, log, terminal_path, slot_dir, profile_id, slot_id)
                except Exception as exc:
                    log.exception("[BACKEND_EXECUTOR_ONLY] soft_detach_cleanup_failed profile_id=%s err=%s", profile_id, exc)
        stop_hb.set()
        if hb_thread.is_alive():
            hb_thread.join(timeout=1.0)
        if worker_exec_bridge_thread is not None:
            try:
                worker_exec_bridge_thread.join(timeout=2.0)
            except Exception:
                pass

    if detach_requested.is_set():
        log.info(
            "[BACKEND_EXECUTOR_ONLY] bridge_hold_stop profile_id=%s slot_id=%s cleanup_ok=%s keep_prepared=%s",
            profile_id,
            slot_id,
            detach_cleanup_ok,
            keep_prepared_after_stop,
        )
        if keep_prepared_after_stop:
            return _hold_prepared_after_stop(job, log, terminal_path, slot_dir, profile_id, slot_id)
        return "warm_loop" if detach_cleanup_ok and _warm_inbox_after_detach(_runner_env_storage()) else None
    return None


def _hold_direct_ea_runtime(
    job: dict[str, Any],
    log,
    *,
    profile_id: str,
    slot_id: str,
    terminal_path: str,
    slot_dir: str,
    stop_hb: threading.Event,
) -> str | None:
    """Keep a Windows-owned direct MT5 EA terminal alive until detach/stop."""

    detach_requested = threading.Event()
    hb_thread = threading.Thread(
        target=_heartbeat_loop,
        args=(
            slot_id,
            profile_id,
            stop_hb,
            float(os.getenv("HEARTBEAT_SEC", "5")),
            _heartbeat_extra_from_job(
                job,
                cmd_type="start_bot",
                prepared=False,
                terminal_path=terminal_path,
            ),
        ),
        daemon=True,
    )
    hb_thread.start()
    threading.Thread(
        target=_detach_signal_watcher,
        args=(profile_id, stop_hb, detach_requested, log),
        daemon=True,
    ).start()
    log.info(
        "[DIRECT_EA] runtime_hold_start profile_id=%s slot_id=%s terminal_path=%s expert=%s",
        profile_id,
        slot_id,
        terminal_path,
        (job.get("direct_ea") or {}).get("expert") if isinstance(job.get("direct_ea"), dict) else "",
    )

    keep_prepared_after_stop = False
    detach_cleanup_ok = False
    try:
        while not stop_hb.is_set():
            if detach_requested.is_set():
                break
            time.sleep(0.15)
    finally:
        if detach_requested.is_set():
            keep_prepared_after_stop = _stop_should_keep_prepared(profile_id)
            if keep_prepared_after_stop:
                detach_cleanup_ok = True
            else:
                try:
                    detach_cleanup_ok = _perform_soft_detach_cleanup(job, log, terminal_path, slot_dir, profile_id, slot_id)
                except Exception as exc:
                    log.exception("[DIRECT_EA] soft_detach_cleanup_failed profile_id=%s err=%s", profile_id, exc)
        stop_hb.set()
        if hb_thread.is_alive():
            hb_thread.join(timeout=1.0)

    if detach_requested.is_set():
        log.info(
            "[DIRECT_EA] runtime_hold_stop profile_id=%s slot_id=%s cleanup_ok=%s keep_prepared=%s",
            profile_id,
            slot_id,
            detach_cleanup_ok,
            keep_prepared_after_stop,
        )
        if keep_prepared_after_stop:
            return _hold_prepared_after_stop(job, log, terminal_path, slot_dir, profile_id, slot_id)
        return "warm_loop" if detach_cleanup_ok and _warm_inbox_after_detach(_runner_env_storage()) else None
    return None


def _runtime_algo_config_enabled(terminal_path: str) -> bool:
    try:
        from pathlib import Path as _Path
    except Exception:
        return False
    try:
        slot_dir = _Path(terminal_path).resolve().parent
    except Exception:
        return False

    found = False
    saw_runtime_key = False
    for rel in (("config", "terminal.ini"), ("Config", "terminal.ini"), ("config", "config.ini"), ("Config", "config.ini")):
        path = slot_dir.joinpath(*rel)
        if not path.exists():
            continue
        found = True
        try:
            raw = path.read_bytes()
        except Exception:
            continue
        try:
            text = raw.decode("utf-16le", errors="ignore")
        except Exception:
            try:
                text = raw.decode("utf-8", errors="ignore")
            except Exception:
                continue
        for line in text.splitlines():
            normalized = line.strip().replace(" ", "").lower()
            if not normalized or normalized.startswith(("#", ";", "[")):
                continue
            for key in ("enabled", "allowlivetrading", "expertsenable"):
                prefix = f"{key}="
                if not normalized.startswith(prefix):
                    continue
                saw_runtime_key = True
                value = normalized[len(prefix) :].strip()
                if value in {"0", "false", "no", "off"}:
                    return False
    return found and saw_runtime_key


@contextlib.contextmanager
def _temporary_env(overrides: dict[str, str]):
    previous = {key: os.environ.get(key) for key in overrides}
    try:
        for key, value in overrides.items():
            os.environ[key] = value
        yield
    finally:
        for key, value in previous.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


def _terminal_process_ids_for_path(terminal_path: str) -> list[int]:
    try:
        import psutil
    except Exception:
        return []

    try:
        from pathlib import Path as _Path

        target = str(_Path(terminal_path).resolve()).lower()
    except Exception:
        target = str(terminal_path or "").strip().lower()
    if not target:
        return []

    pids: list[int] = []
    for proc in psutil.process_iter(attrs=["pid", "exe", "name"]):
        try:
            if str(proc.info.get("name") or "").lower() != "terminal64.exe":
                continue
            exe = str(proc.info.get("exe") or "").strip()
            if exe and exe.lower() == target:
                pids.append(int(proc.info.get("pid") or 0))
        except Exception:
            continue
    return sorted(pid for pid in pids if pid > 0)


def _assert_exact_slot_terminal_owner(
    *,
    terminal_path: str,
    profile_id: str,
    slot_id: str,
    log,
) -> tuple[bool, str]:
    # PRODUCT LOCK: one bot worker may control exactly one already-open MT5
    # terminal for its slot. Do not relax duplicate/missing terminal rejection;
    # otherwise a user bot can attach to the wrong MT5 instance.
    pids = _terminal_process_ids_for_path(terminal_path)
    if len(pids) == 1:
        return True, ""
    reason = "slot_terminal_not_running" if not pids else f"slot_terminal_duplicate_processes:{len(pids)}"
    log.error(
        "[SLOT_TERMINAL_OWNER] reject profile_id=%s slot_id=%s reason=%s terminal=%s pids=%s",
        profile_id,
        slot_id,
        reason,
        terminal_path,
        pids,
    )
    return False, reason


def _ensure_start_bot_trade_ready(
    job: dict[str, Any],
    log,
    *,
    cmd_type: str,
    terminal_path: str,
    slot_dir: str,
    config_path: str,
    profile_id: str,
    slot_id: str,
    login: int,
    password: str,
    server: str,
    boot_timeout_sec: float,
    boot_wait_sec: float,
    connect_timeout_sec: float,
    init_retry_count: int,
    login_timeout_sec: float,
    recovery_depth: int,
    max_recovery_depth: int,
) -> bool:
    if cmd_type != "start_bot":
        return True
    if not _runtime_credentials_complete(login, password, server):
        reason = "start_bot_missing_customer_credentials"
        log.error(
            "[START_BOT_CUSTOMER_CREDENTIALS] reject profile_id=%s slot_id=%s reason=%s has_login=%s has_password=%s has_server=%s",
            profile_id,
            slot_id,
            reason,
            bool(login),
            bool(password),
            bool(server),
        )
        _mark_active_job_fatal(profile_id, log, reason=reason, message=reason, owner_job=job)
        _push_event(_make_error_event(job, reason, reason, "start_bot"))
        return False

    _enable_runtime_algo_config(
        terminal_path=terminal_path,
        login=login,
        password=password,
        server=server,
        log=log,
        profile_id=profile_id,
        slot_id=slot_id,
    )
    ok, reason, terminal_allowed, account_allowed = _terminal_trade_ready_state(
        expected_terminal_path=terminal_path,
        expected_login=login,
        expected_server=server,
    )
    if not ok and (
        reason in {"terminal_info_none", "account_info_none", "account_login_mismatch", "account_server_mismatch"}
        or reason.startswith("terminal_info_exception:")
        or reason.startswith("account_info_exception:")
    ):
        try:
            attach_timeout_sec = max(
                1.0,
                min(
                    float(boot_timeout_sec),
                    float(os.getenv("START_BOT_TRADE_READY_ATTACH_TIMEOUT_SEC", "8") or 8.0),
                ),
            )
        except Exception:
            attach_timeout_sec = min(float(boot_timeout_sec), 8.0)
        log.info(
            "[AUTOTRADING] attach before trade check profile_id=%s slot_id=%s reason=%s timeout_sec=%s",
            profile_id,
            slot_id,
            reason,
            attach_timeout_sec,
        )
        with _temporary_env({"MT5_SKIP_SUBPROCESS_SPAWN": "1"}):
            if _safe_mt5_init_with_retry(
                terminal_path=terminal_path,
                slot_dir=slot_dir,
                timeout_sec=attach_timeout_sec,
                config_path=config_path,
                log=log,
                boot_wait_sec=0.0,
                max_retries=0,
                kill_terminal_on_retry=False,
                cleanup_on_ipc_retry=False,
                spawn_terminal=False,
                login=login,
                password=password,
                server=server,
            ):
                ok_v, why_v = verify_login_session(mt5, int(login), server, log, slot_id, profile_id)
                if not ok_v:
                    log.error(
                        "[AUTOTRADING] attach verify failed profile_id=%s slot_id=%s reason=%s",
                        profile_id,
                        slot_id,
                        why_v,
                    )
                    _mark_active_job_fatal(profile_id, log, reason="mt5_verify_failed", message=why_v, owner_job=job)
                    _push_event(_make_error_event(job, "mt5_verify_failed", why_v, "start_bot"))
                    return False
                ok, reason, terminal_allowed, account_allowed = _terminal_trade_ready_state(
                    expected_terminal_path=terminal_path,
                    expected_login=login,
                    expected_server=server,
                )
    if ok:
        _clear_runtime_mql_surface(terminal_path, log, profile_id, slot_id)
        log.info(
            "[AUTOTRADING] ready profile_id=%s slot_id=%s terminal_trade_allowed=%s account_trade_allowed=%s",
            profile_id,
            slot_id,
            terminal_allowed,
            account_allowed,
        )
        return True

    if reason == "account_trade_not_allowed":
        log.error(
            "[AUTOTRADING] account trade disabled profile_id=%s slot_id=%s terminal_trade_allowed=%s account_trade_allowed=%s",
            profile_id,
            slot_id,
            terminal_allowed,
            account_allowed,
        )
        _mark_active_job_fatal(profile_id, log, reason=reason, message=reason, owner_job=job)
        _push_event(_make_error_event(job, reason, reason, "start_bot"))
        return False

    if reason == "terminal_trade_not_allowed":
        try:
            reapply_attempts = max(0, int(os.getenv("MT5_AUTOTRADING_CONFIG_REAPPLY_ATTEMPTS", "3") or 3))
        except Exception:
            reapply_attempts = 3
        try:
            reapply_wait_sec = max(0.2, float(os.getenv("MT5_AUTOTRADING_CONFIG_REAPPLY_WAIT_SEC", "0.75") or 0.75))
        except Exception:
            reapply_wait_sec = 0.75

        for attempt in range(1, reapply_attempts + 1):
            log.warning(
                "[AUTOTRADING] terminal trade disabled -> reapply runtime config profile_id=%s slot_id=%s attempt=%s/%s",
                profile_id,
                slot_id,
                attempt,
                reapply_attempts,
            )
            _enable_runtime_algo_config(
                terminal_path=terminal_path,
                login=login,
                password=password,
                server=server,
                log=log,
                profile_id=profile_id,
                slot_id=slot_id,
            )
            time.sleep(reapply_wait_sec)
            ok_now, reason_now, terminal_allowed, account_allowed = _terminal_trade_ready_state(
                expected_terminal_path=terminal_path,
                expected_login=login,
                expected_server=server,
            )
            if ok_now:
                _clear_runtime_mql_surface(terminal_path, log, profile_id, slot_id)
                log.info(
                    "[AUTOTRADING] ready after runtime config reapply profile_id=%s slot_id=%s terminal_trade_allowed=%s account_trade_allowed=%s",
                    profile_id,
                    slot_id,
                    terminal_allowed,
                    account_allowed,
                )
                return True
            if reason_now != "terminal_trade_not_allowed":
                reason = reason_now
                break

        if reason != "terminal_trade_not_allowed":
            log.warning(
                "[AUTOTRADING] runtime config reapply changed readiness reason profile_id=%s slot_id=%s reason=%s terminal_trade_allowed=%s account_trade_allowed=%s",
                profile_id,
                slot_id,
                reason,
                terminal_allowed,
                account_allowed,
            )
        else:
            if _runtime_algo_config_enabled(terminal_path):
                # PRODUCT LOCK: AutoTrading is operator-controlled on the MT5
                # desktop. If config files are live-trading enabled, proceed
                # without UI automation even when the MT5 API reports the
                # toolbar state slowly or inaccurately.
                _clear_runtime_mql_surface(terminal_path, log, profile_id, slot_id)
                log.warning(
                    "[AUTOTRADING] terminal API still reports trade disabled after config reapply, but runtime config is enabled; proceeding without UI automation profile_id=%s slot_id=%s terminal_trade_allowed=%s account_trade_allowed=%s",
                    profile_id,
                    slot_id,
                    terminal_allowed,
                    account_allowed,
                )
                return True
            reason = "terminal_trade_not_allowed_manual_intervention_required"
            log.error(
                "[AUTOTRADING] terminal trade disabled after config reapply and runtime config is not enabled; manual intervention required profile_id=%s slot_id=%s",
                profile_id,
                slot_id,
            )
            _mark_active_job_fatal(profile_id, log, reason=reason, message=reason, owner_job=job)
            _push_event(_make_error_event(job, reason, reason, "start_bot"))
            return False

    log.error(
        "[AUTOTRADING] not ready profile_id=%s slot_id=%s reason=%s terminal_trade_allowed=%s account_trade_allowed=%s",
        profile_id,
        slot_id,
        reason,
        terminal_allowed,
        account_allowed,
    )
    _mark_active_job_fatal(profile_id, log, reason=reason, message=reason, owner_job=job)
    _push_event(_make_error_event(job, reason, reason, "start_bot"))
    return False


def run_bot(
    job: dict[str, Any],
    log,
    already_initialized: bool = False,
    startup_watchdog_cancel: threading.Event | None = None,
    *,
    prepared_session: bool = False,
    _recovery_depth: int = 0,
) -> str | None:
    cmd_type = str(job.get("cmd_type") or "").strip().lower()
    prepare_only = cmd_type == "prepare_account"

    terminal_path = str(job.get("terminal_path", "")).strip()
    login = _parse_mt5_login(job.get("account_login") or job.get("login") or 0)
    password = str(job.get("account_password") or job.get("password") or "").strip()
    server = str(job.get("account_server") or job.get("server") or "").strip()
    profile_id = str(job.get("profile_id") or "").strip()
    slot_id = str(job.get("slot_id") or "01")
    slot_dir = str(Path(terminal_path).parent)
    config_path = os.path.join(slot_dir, "config", "config.ini")
    cfg_runtime = _runner_env_storage()
    slot_always_on = _slot_is_always_on_runtime(slot_id, cfg_runtime)
    force_spawn_terminal = str(job.get("force_spawn_terminal") or "").strip().lower() in (
        "1",
        "true",
        "yes",
        "on",
    )
    force_cleanup_on_ipc_retry = str(job.get("force_cleanup_on_ipc_retry") or "").strip().lower() in (
        "1",
        "true",
        "yes",
        "on",
    )
    t0 = time.monotonic()

    def _ph(phase: str, result: str = "ok") -> None:
        log.info(
            "[RUNTIME] phase=%s result=%s cmd_id=%s profile_id=%s slot_id=%s pid=%s cmd_type=%s elapsed_ms=%s",
            phase,
            result,
            job.get("cmd_id"),
            profile_id,
            slot_id,
            os.getpid(),
            cmd_type,
            int((time.monotonic() - t0) * 1000),
        )

    boot_timeout_sec = float(os.getenv("MT5_BOOT_TIMEOUT_SEC", "45"))
    boot_wait_sec = min(8.0, max(5.0, float(os.getenv("MT5_INIT_BOOT_WAIT_SEC", "6"))))
    connect_timeout_sec = float(os.getenv("MT5_CONNECT_TIMEOUT_SEC", "30"))
    init_retry_count = int(os.getenv("MT5_INIT_RETRY_COUNT", "2"))
    login_timeout_sec = float(os.getenv("MT5_LOGIN_TIMEOUT_SEC", "120"))
    templates_root = os.getenv("TEMPLATES_ROOT", "")
    recovery_templates_root = job.get("force_templates_root") or os.getenv("RUNNER_RECOVERY_TEMPLATES_ROOT") or ""
    skip_attached_start_checks = _skip_attached_start_mt5_checks(
        cmd_type,
        already_initialized=already_initialized,
        prepare_only=prepare_only,
    )

    log.info(
        "[MT5_RUNTIME] start cmd_id=%s cmd_type=%s profile_id=%s slot_id=%s telegram_id=%s server=%s path=%s initialized=%s prepared_session=%s",
        job.get("cmd_id"),
        cmd_type,
        profile_id,
        slot_id,
        job.get("telegram_id"),
        server,
        terminal_path,
        already_initialized,
        prepared_session,
    )
    _ph("run_bot_enter")

    if not terminal_path:
        log.error("[MINIAPP_LOGIN] ERROR missing_terminal_path profile_id=%s slot_id=%s", profile_id, slot_id)
        _push_event(_make_error_event(job, "missing_terminal_path", "missing terminal path", cmd_type))
        return

    runtime_start = cmd_type == "start_bot"
    direct_ea_runtime = runtime_start and direct_ea_runtime_enabled(job)
    use_ea_bridge = ea_bridge_enabled(cmd_type) and not direct_ea_runtime
    if already_initialized and (runtime_start or prepare_only):
        owner_ok, owner_reason = _assert_exact_slot_terminal_owner(
            terminal_path=terminal_path,
            profile_id=profile_id,
            slot_id=slot_id,
            log=log,
        )
        if not owner_ok:
            _mark_active_job_fatal(profile_id, log, reason=owner_reason, message=owner_reason, owner_job=job)
            _push_event(_make_error_event(job, owner_reason, owner_reason, cmd_type))
            return
    if (runtime_start or prepare_only) and not password:
        password = _consume_runtime_password_ref(job, log, profile_id)
    if runtime_start and _strict_db_credential_source_enabled() and not _runtime_credentials_complete(login, password, server):
        log.error(
            "[MINIAPP_LOGIN] ERROR missing_runtime_credentials profile_id=%s login_present=%s server_present=%s",
            profile_id,
            bool(login),
            bool(server),
        )
        _mark_active_job_fatal(
            profile_id,
            log,
            reason="missing_runtime_credentials",
            message="missing_runtime_credentials",
            owner_job=job,
        )
        _push_event(_make_error_event(job, "missing_runtime_credentials"))
        return

    if not login or not password or not server:
        reason = "missing_runtime_credentials" if runtime_start else "missing_credentials"
        log.error(
            "[MINIAPP_LOGIN] ERROR %s profile_id=%s login_present=%s server_present=%s",
            reason,
            profile_id,
            bool(login),
            bool(server),
        )
        _mark_active_job_fatal(profile_id, log, reason=reason, message=reason, owner_job=job)
        _push_event(_make_error_event(job, reason))
        return

    if direct_ea_runtime and not direct_ea_runtime_allowed():
        reason = "direct_ea_runtime_disabled"
        log.error(
            "[DIRECT_EA] start rejected profile_id=%s slot_id=%s bot_code=%s reason=%s",
            profile_id,
            slot_id,
            job.get("bot_code") or job.get("strategy_id"),
            reason,
        )
        _mark_active_job_fatal(profile_id, log, reason=reason, message=reason, owner_job=job)
        _push_event(_make_error_event(job, reason, reason, cmd_type))
        return

    if direct_ea_runtime and already_initialized:
        reason = "direct_ea_attached_terminal_not_supported"
        log.error(
            "[DIRECT_EA] start rejected profile_id=%s slot_id=%s bot_code=%s reason=%s",
            profile_id,
            slot_id,
            job.get("bot_code") or job.get("strategy_id"),
            reason,
        )
        _mark_active_job_fatal(profile_id, log, reason=reason, message=reason, owner_job=job)
        _push_event(_make_error_event(job, reason, reason, cmd_type))
        return

    if prepare_only:
        _update_active_job(
            profile_id,
            log,
            runtime_state="preparing",
            cmd_id=job.get("cmd_id"),
            cmd_type="prepare_account",
            requested_cmd_type=job.get("requested_cmd_type") or job.get("_incoming_cmd_type") or "prepare_account",
            created_at=job.get("created_at"),
            slot_id=slot_id,
            terminal_path=terminal_path,
        )

    max_rec = int(os.getenv("MT5_COLD_RECOVERY_MAX", "1"))
    if _recovery_depth > max_rec:
        log.error(
            "[MT5_RUN] cold_recovery_exhausted slot=%s profile_id=%s cmd_type=%s depth=%s max=%s",
            slot_id,
            profile_id,
            cmd_type,
            _recovery_depth,
            max_rec,
        )
        _push_event(_make_error_event(job, "cold_recovery_exhausted", str(_recovery_depth)))
        return

    def _cold_fallback_from_hot(reason: str, detail: str | None = None) -> str | None:
        log.info(
            "[COLD_FALLBACK] slot=%s profile_id=%s cmd_type=%s login=%s server=%s reason=%s detail=%s recovery_depth=%s max_rec=%s",
            slot_id,
            profile_id,
            cmd_type,
            login,
            server,
            reason,
            detail,
            _recovery_depth,
            max_rec,
        )
        if already_initialized and cmd_type in {"prepare_account", "start_bot"}:
            blocked_reason = f"{cmd_type}_hot_swap_fallback_blocked:{reason}"
            log.error(
                "[HOT_SWAP_ZERO_KILL] attach failed; refusing cold fallback so MT5 is not killed/reopened slot=%s profile_id=%s cmd_type=%s reason=%s detail=%s",
                slot_id,
                profile_id,
                cmd_type,
                reason,
                detail,
            )
            _mark_active_job_fatal(profile_id, log, reason=blocked_reason, message=detail or reason, owner_job=job)
            _push_event(_make_error_event(job, blocked_reason, detail or reason, cmd_type))
            _cleanup_failed_mt5_session(
                job,
                log,
                terminal_path,
                slot_dir,
                profile_id,
                slot_id,
                reason=blocked_reason,
            )
            return None
        if _recovery_depth >= max_rec:
            log.error("[COLD_FALLBACK] exhausted slot=%s profile_id=%s reason=%s", slot_id, profile_id, reason)
            _push_event(_make_error_event(job, reason, detail or reason))
            _cleanup_failed_mt5_session(
                job,
                log,
                terminal_path,
                slot_dir,
                profile_id,
                slot_id,
                reason=reason,
            )
            return None
        if cmd_type == "start_bot":
            blocked_reason = f"start_bot_cold_fallback_blocked:{reason}"
            log.error(
                "[START_BOT_ZERO_KILL] cold fallback refused slot=%s profile_id=%s reason=%s detail=%s",
                slot_id,
                profile_id,
                reason,
                detail,
            )
            _mark_active_job_fatal(profile_id, log, reason=blocked_reason, message=detail or reason, owner_job=job)
            _push_event(_make_error_event(job, blocked_reason, detail or reason, "start_bot"))
            _cleanup_failed_mt5_session(
                job,
                log,
                terminal_path,
                slot_dir,
                profile_id,
                slot_id,
                reason=blocked_reason,
            )
            return None
        if slot_always_on:
            log.info("[COLD_FALLBACK] preserve always-on terminal slot=%s reason=%s", slot_id, reason)
            try:
                if mt5:
                    mt5.shutdown()
            except Exception:
                pass
        else:
            try:
                kill_existing_terminal(slot_dir)
            except Exception as ex:
                log.warning("[COLD_FALLBACK] kill_failed slot=%s err=%s", slot_id, ex)
        time.sleep(1.5)
        return run_bot(
            job,
            log,
            already_initialized=False,
            startup_watchdog_cancel=startup_watchdog_cancel,
            prepared_session=False,
            _recovery_depth=_recovery_depth + 1,
        )

    if already_initialized:
        log.info("[HOT_SWAP] profile_id=%s slot_id=%s login=%s (no shutdown/kill terminal)", profile_id, slot_id, login)
    else:
        log.info("[COLD_START] profile_id=%s slot_id=%s login=%s", profile_id, slot_id, login)

    if cmd_type == "start_bot":
        if already_initialized:
            log.info("[START_RUNTIME_REUSE] profile_id=%s slot_id=%s terminal_reused=1", profile_id, slot_id)
        else:
            log.info(
                "[START_LAZY_ATTACH] profile_id=%s slot_id=%s mt5_launch=1 login=1 verify=1",
                profile_id,
                slot_id,
            )

    _defer_cfg_write = False
    if prepared_session:
        log.info("[START_RUNTIME_REUSE] profile_id=%s slot_id=%s prepared_session=1", profile_id, slot_id)
        _ph("prepared_runtime_reuse_begin")
        if not _verify_prepared_runtime(job, log, profile_id, slot_id):
            _cleanup_failed_mt5_session(
                job,
                log,
                terminal_path,
                slot_dir,
                profile_id,
                slot_id,
                reason="prepared_start_verify_failed",
            )
            return
        _ph("prepared_runtime_reuse_end")
    else:
        zero_disk = already_initialized and os.getenv("HOT_SWAP_ZERO_DISK", "1").strip().lower() in (
            "1",
            "true",
            "yes",
            "on",
        )
        _defer_cfg_write = (
            already_initialized
            and not zero_disk
            and os.getenv("HOT_SWAP_DEFER_CONFIG_WRITE", "1").strip().lower() in ("1", "true", "yes", "on")
        )

        log.info(
            "[WARM_PATH] slot=%s profile_id=%s cmd_type=%s already_initialized=%s zero_disk=%s defer_cfg_write=%s login=%s server=%s",
            slot_id,
            profile_id,
            cmd_type,
            already_initialized,
            zero_disk,
            _defer_cfg_write,
            login,
            server,
        )

        _ph("prepare_files_begin")
        try:
            # Hot swap: MT5 already running â€” do NOT copy_template (disk contention while terminal holds files).
            # HOT_SWAP_ZERO_DISK=1 (default): no config.ini / terminal.ini / bases during hot-swap (see mt5_surgeon hot_swap_diskless).
            # Config may be deferred post-login when HOT_SWAP_DEFER_CONFIG_WRITE=1 and not zero_disk.
            tpl = None
            if not already_initialized:
                tpl = recovery_templates_root if force_spawn_terminal and recovery_templates_root else templates_root
                if force_spawn_terminal and recovery_templates_root:
                    log.info(
                        "[MT5_INIT] recovery_template_selected profile_id=%s slot_id=%s template=%s",
                        profile_id,
                        slot_id,
                        recovery_templates_root,
                    )
            prepare_files(
                slot_dir=slot_dir,
                login=login,
                password=password,
                server=server,
                templates_root=tpl,
                kill_first=force_spawn_terminal and not already_initialized,
                warm_mode=False,
                runtime_log=log,
                profile_id=profile_id,
                slot_id=slot_id,
                skip_bases_cleanup=already_initialized and not zero_disk,
                hot_swap_skip_terminal_patch=already_initialized and not zero_disk,
                hot_swap_skip_config_write=(not zero_disk) and _defer_cfg_write,
                hot_swap_diskless=zero_disk,
                hard_reset_template=force_spawn_terminal and not already_initialized,
            )
        except Exception as e:
            _ph("prepare_files_end", "fail")
            log.exception("[MINIAPP_LOGIN] ERROR prepare_files_failed profile_id=%s slot_id=%s error=%s", profile_id, slot_id, e)
            _mark_active_job_fatal(profile_id, log, reason="prepare_terminal_failed", message=str(e), owner_job=job)
            _push_event(_make_error_event(job, "prepare_terminal_failed", str(e)))
            if prepare_only:
                _fail_pending_start_job(profile_id, "prepare_terminal_failed", str(e), log)
            _cleanup_failed_mt5_session(
                job,
                log,
                terminal_path,
                slot_dir,
                profile_id,
                slot_id,
                reason="prepare_terminal_failed",
            )
            return

        if direct_ea_runtime:
            try:
                _ph("direct_ea_prepare_begin")
                direct_ea = prepare_direct_ea_slot(
                    slot_dir=slot_dir,
                    config_path=config_path,
                    job=job,
                    log=log,
                )
                job["direct_ea"] = direct_ea
                job["execution_bridge_mode"] = "direct_mt5_ea"
                job["external_runtime_owns_mt5"] = True
                _ph("direct_ea_prepare_end")
            except Exception as exc:
                _ph("direct_ea_prepare_end", "fail")
                log.exception(
                    "[DIRECT_EA] prepare failed profile_id=%s slot_id=%s err=%s",
                    profile_id,
                    slot_id,
                    exc,
                )
                reason = str(exc).split(":", 1)[0].strip() or "direct_ea_prepare_failed"
                _mark_active_job_fatal(profile_id, log, reason=reason, message=str(exc), owner_job=job)
                _push_event(_make_error_event(job, reason, str(exc), cmd_type))
                _cleanup_failed_mt5_session(
                    job,
                    log,
                    terminal_path,
                    slot_dir,
                    profile_id,
                    slot_id,
                    reason=reason,
                )
                return

        if use_ea_bridge:
            try:
                _ph("ea_bridge_prepare_begin")
                payload = dict(job.get("payload") or {})
                strategy_params = dict(job.get("strategy_params") or {})
                attach_symbol = _first_text(
                    payload.get("attach_symbol"),
                    strategy_params.get("attach_symbol"),
                )
                attach_period = _first_text(
                    payload.get("attach_period"),
                    payload.get("period"),
                    payload.get("timeframe"),
                    strategy_params.get("period"),
                    strategy_params.get("timeframe"),
                )
                prepare_ea_bridge_slot(
                    slot_dir=slot_dir,
                    config_path=config_path,
                    slot_id=slot_id,
                    log=log,
                    attach_symbol=attach_symbol,
                    attach_period=attach_period,
                )
                job["execution_bridge_mode"] = "ea_file_bridge"
                job["external_runtime_owns_mt5"] = False
                _ph("ea_bridge_prepare_end")
            except Exception as exc:
                _ph("ea_bridge_prepare_end", "fail")
                log.exception(
                    "[EA_BRIDGE] prepare failed profile_id=%s slot_id=%s err=%s",
                    profile_id,
                    slot_id,
                    exc,
                )
                _mark_active_job_fatal(profile_id, log, reason="ea_bridge_prepare_failed", message=str(exc), owner_job=job)
                _push_event(_make_error_event(job, "ea_bridge_prepare_failed", str(exc), cmd_type))
                _cleanup_failed_mt5_session(
                    job,
                    log,
                    terminal_path,
                    slot_dir,
                    profile_id,
                    slot_id,
                    reason="ea_bridge_prepare_failed",
                )
                return

        _ph("prepare_files_end")

        if skip_attached_start_checks:
            _ph("attached_start_settle_skipped")
        else:
            time.sleep(1.0)

        log.info(
            "[MT5_INIT] slot check profile_id=%s slot_id=%s terminal_path=%s slot_dir=%s config_path=%s terminal_exists=%s config_exists=%s",
            profile_id, slot_id, terminal_path, slot_dir, config_path,
            os.path.isfile(terminal_path), os.path.isfile(config_path),
        )

        effective_boot_timeout_sec = boot_timeout_sec
        effective_init_retry_count = init_retry_count
        if already_initialized:
            try:
                effective_boot_timeout_sec = min(
                    float(boot_timeout_sec),
                    max(1.0, float(os.getenv("START_BOT_ATTACHED_INIT_TIMEOUT_SEC", "3") or 3.0)),
                )
            except Exception:
                effective_boot_timeout_sec = min(float(boot_timeout_sec), 3.0)
            try:
                effective_init_retry_count = max(
                    0,
                    int(os.getenv("START_BOT_ATTACHED_INIT_RETRY_COUNT", "0") or 0),
                )
            except Exception:
                effective_init_retry_count = 0
            log.info(
                "[START_FAST_ATTACH] profile_id=%s slot_id=%s init_timeout_sec=%s init_retries=%s",
                profile_id,
                slot_id,
                effective_boot_timeout_sec,
                effective_init_retry_count,
            )

        if skip_attached_start_checks:
            log.info(
                "[START_FAST_ATTACH] mt5 initialize/login/broker wait skipped profile_id=%s slot_id=%s cmd_type=%s",
                profile_id,
                slot_id,
                cmd_type,
            )
            _ph("mt5_init_begin", "skipped")
            _ph("mt5_init_end", "skipped")
        elif direct_ea_runtime:
            _ph("mt5_init_begin", "direct_ea")
            if not _spawn_mt5_for_ea_bridge_and_wait(
                terminal_path=terminal_path,
                slot_dir=slot_dir,
                timeout_sec=effective_boot_timeout_sec,
                config_path=config_path,
                log=log,
                login=login,
                password=password,
                server=server,
                log_ready_login=login,
                log_ready_server=server,
            ):
                err_msg = _slot_terminal_log_failure_reason(slot_dir) or "direct_ea_terminal_log_ready_failed"
                log.error(
                    "[DIRECT_EA] terminal launch/log-ready failed profile_id=%s slot_id=%s terminal_path=%s slot_dir=%s config_path=%s",
                    profile_id,
                    slot_id,
                    terminal_path,
                    slot_dir,
                    config_path,
                )
                _mark_active_job_fatal(
                    profile_id,
                    log,
                    reason=err_msg,
                    message=err_msg,
                    owner_job=job,
                    runtime_state="fatal_trading_disabled_on_server"
                    if err_msg == "trading_disabled_on_server"
                    else "fatal_login_error",
                )
                _push_event(_make_error_event(job, err_msg, err_msg, cmd_type))
                _cleanup_failed_mt5_session(
                    job,
                    log,
                    terminal_path,
                    slot_dir,
                    profile_id,
                    slot_id,
                    reason=err_msg,
                )
                return
            _ph("mt5_init_end", "direct_ea")
        elif use_ea_bridge:
            ea_bridge_ready_probe = None
            if _env_flag("RUNNER_EA_BRIDGE_HEARTBEAT_READY_BEFORE_LOG", True):
                probe_min_mtime = time.time()

                def ea_bridge_ready_probe() -> tuple[bool, str]:
                    return check_ea_bridge_ready_once(
                        env=_runner_env_storage(),
                        slot_dir=slot_dir,
                        slot_id=slot_id,
                        account_id=profile_id,
                        expected_login=login,
                        expected_server=server,
                        deployment_id=str(job.get("deployment_id") or ""),
                        runtime_owner_token=str(
                            job.get("runtime_owner_token")
                            or os.getenv("RUNNER_RUNTIME_OWNER_TOKEN")
                            or ""
                        ),
                        runtime_generation=job.get("runtime_generation") or os.getenv("RUNNER_RUNTIME_GENERATION"),
                        terminal_path=terminal_path,
                        min_mtime=probe_min_mtime,
                        log=log,
                    )

            _ph("mt5_init_begin", "ea_bridge")
            if not _spawn_mt5_for_ea_bridge_and_wait(
                terminal_path=terminal_path,
                slot_dir=slot_dir,
                timeout_sec=effective_boot_timeout_sec,
                config_path=config_path,
                log=log,
                login=login,
                password=password,
                server=server,
                log_ready_login=login,
                log_ready_server=server,
                ready_probe=ea_bridge_ready_probe,
            ):
                err_msg = _slot_terminal_log_failure_reason(slot_dir) or "ea_bridge_terminal_log_ready_failed"
                log.error(
                    "[EA_BRIDGE] terminal launch/log-ready failed profile_id=%s slot_id=%s terminal_path=%s slot_dir=%s config_path=%s",
                    profile_id,
                    slot_id,
                    terminal_path,
                    slot_dir,
                    config_path,
                )
                _mark_active_job_fatal(
                    profile_id,
                    log,
                    reason=err_msg,
                    message=err_msg,
                    owner_job=job,
                    runtime_state="fatal_trading_disabled_on_server"
                    if err_msg == "trading_disabled_on_server"
                    else "fatal_login_error",
                )
                _push_event(_make_error_event(job, err_msg, err_msg, cmd_type))
                _cleanup_failed_mt5_session(
                    job,
                    log,
                    terminal_path,
                    slot_dir,
                    profile_id,
                    slot_id,
                    reason=err_msg,
                )
                return
            _ph("mt5_init_end", "ea_bridge")
        elif prepare_only:
            _ph("mt5_init_begin", "terminal_log_ready")
            if not _spawn_mt5_for_ea_bridge_and_wait(
                terminal_path=terminal_path,
                slot_dir=slot_dir,
                timeout_sec=effective_boot_timeout_sec,
                config_path=config_path,
                log=log,
                login=login,
                password=password,
                server=server,
                log_ready_login=login,
                log_ready_server=server,
            ):
                err_msg = _slot_terminal_log_failure_reason(slot_dir) or "prepare_terminal_log_ready_failed"
                log.error(
                    "[PREPARE_ACCOUNT] terminal launch/log-ready failed profile_id=%s slot_id=%s terminal_path=%s slot_dir=%s config_path=%s",
                    profile_id,
                    slot_id,
                    terminal_path,
                    slot_dir,
                    config_path,
                )
                _mark_active_job_fatal(profile_id, log, reason=err_msg, message=err_msg, owner_job=job)
                _push_event(_make_error_event(job, err_msg, err_msg, cmd_type))
                _fail_pending_start_job(profile_id, err_msg, err_msg, log)
                _cleanup_failed_mt5_session(
                    job,
                    log,
                    terminal_path,
                    slot_dir,
                    profile_id,
                    slot_id,
                    reason=err_msg,
                )
                return
            _ph("mt5_init_end", "terminal_log_ready")
        else:
            _ph("mt5_init_begin")
            if not _safe_mt5_init_with_retry(
                terminal_path=terminal_path,
                slot_dir=slot_dir,
                timeout_sec=effective_boot_timeout_sec,
                config_path=config_path,
                log=log,
                boot_wait_sec=boot_wait_sec,
                max_retries=effective_init_retry_count,
                kill_terminal_on_retry=False,
                # Attached START_BOT uses the user's existing terminal. IPC retry cleanup kills terminal64.exe,
                # so it is allowed only for cold/admin paths, never for the user attach path.
                cleanup_on_ipc_retry=not already_initialized,
                spawn_terminal=not already_initialized,
                login=login,
                password=password,
                server=server,
                log_ready_login=login,
                log_ready_server=server,
            ):
                err = mt5.last_error() if mt5 else None
                err_msg = (err[1] if isinstance(err, (tuple, list)) and len(err) > 1 else str(err)) if err else "unknown"
                log.error(
                    "[MINIAPP_LOGIN] ERROR mt5_initialize_failed profile_id=%s slot_id=%s terminal_path=%s slot_dir=%s config_path=%s last_error=%s",
                    profile_id, slot_id, terminal_path, slot_dir, config_path, err,
                )
                _mark_active_job_fatal(profile_id, log, reason="mt5_initialize_failed", message=err_msg, owner_job=job)
                _push_event(_make_error_event(job, "mt5_initialize_failed", err_msg))
                if prepare_only:
                    _fail_pending_start_job(profile_id, "mt5_initialize_failed", err_msg, log)
                _cleanup_failed_mt5_session(
                    job,
                    log,
                    terminal_path,
                    slot_dir,
                    profile_id,
                    slot_id,
                    reason="mt5_initialize_failed",
                )
                return

            _ph("mt5_init_end")
        # Always call mt5.login after successful initialize. Hot-swap: timeout + verify; on hang/mismatch, cold restart.
        if mt5 and not prepare_only and not skip_attached_start_checks and not use_ea_bridge and not direct_ea_runtime:
            _ph("mt5_login_begin")
            mode = "hot_swap" if already_initialized else "cold_start"
            login_timeout_sec = float(os.getenv("MT5_LOGIN_TIMEOUT_SEC", "120"))
            skip_login_for_existing_session = False

            if already_initialized and os.getenv("START_BOT_SKIP_LOGIN_IF_ACCOUNT_MATCHES", "1").strip().lower() in (
                "1",
                "true",
                "yes",
                "on",
            ):
                try:
                    ai_pre = mt5.account_info()
                    ti_pre = mt5.terminal_info()
                    current_login = int(getattr(ai_pre, "login", 0) or 0) if ai_pre else 0
                    current_server = str(getattr(ai_pre, "server", "") or "").strip() if ai_pre else ""
                    expected_server = str(server or "").strip()
                    server_match = bool(
                        expected_server
                        and current_server
                        and expected_server.lower() == current_server.lower()
                    )
                    terminal_connected = bool(getattr(ti_pre, "connected", False)) if ti_pre else False
                    skip_login_for_existing_session = (
                        current_login == int(login)
                        and server_match
                        and terminal_connected
                    )
                    if skip_login_for_existing_session:
                        log.info(
                            "[START_FAST_ATTACH] mt5.login skipped; verified existing account profile_id=%s slot_id=%s login=%s server=%s connected=%s",
                            profile_id,
                            slot_id,
                            current_login,
                            current_server,
                            terminal_connected,
                        )
                    else:
                        log.info(
                            "[START_FAST_ATTACH] existing account not reused profile_id=%s slot_id=%s current_login=%s expected_login=%s current_server=%s expected_server=%s connected=%s",
                            profile_id,
                            slot_id,
                            current_login,
                            login,
                            current_server,
                            expected_server,
                            terminal_connected,
                        )
                except Exception as exc:
                    log.warning(
                        "[START_FAST_ATTACH] existing account probe failed profile_id=%s slot_id=%s err=%s",
                        profile_id,
                        slot_id,
                        exc,
                    )

            if already_initialized and _recovery_depth == 0:
                ok_pre, why_pre = hot_swap_precheck(mt5, job, server, log, slot_id, profile_id)
                if not ok_pre:
                    ret_fb = _cold_fallback_from_hot("hot_swap_precheck_failed", why_pre)
                    return ret_fb

            if skip_login_for_existing_session:
                ok_l, why_l = True, "existing_session"
            else:
                ok_l, why_l = mt5_login_with_timeout(
                    mt5, login, password, server, login_timeout_sec, log, slot_id, profile_id
                )
            if not ok_l:
                err = mt5.last_error() if mt5 else None
                em = (err[1] if isinstance(err, (tuple, list)) and len(err) > 1 else str(err)) if err else "unknown"
                if why_l == "login_timeout" and already_initialized:
                    reason = "login_timeout"
                    log.error(
                        "[MT5_LOGIN] timeout requires worker recycle mode=%s cmd_type=%s profile_id=%s slot_id=%s login=%s server=%s",
                        mode,
                        cmd_type,
                        profile_id,
                        slot_id,
                        login,
                        server,
                    )
                    _push_event(_make_error_event(job, reason, em))
                    if prepare_only:
                        _fail_pending_start_job(profile_id, reason, em, log)
                    _cleanup_failed_mt5_session(
                        job,
                        log,
                        terminal_path,
                        slot_dir,
                        profile_id,
                        slot_id,
                        reason=reason,
                    )
                    return "worker_recycle"
                if already_initialized and _recovery_depth < max_rec:
                    ret_fb = _cold_fallback_from_hot("hot_swap_login_failed", why_l)
                    return ret_fb
                log.error(
                    "[MINIAPP_LOGIN] ERROR mt5_login_failed mode=%s cmd_type=%s profile_id=%s slot_id=%s login=%s server=%s why=%s last_error=%s",
                    mode,
                    cmd_type,
                    profile_id,
                    slot_id,
                    login,
                    server,
                    why_l,
                    err,
                )
                reason = "login_timeout" if why_l == "login_timeout" else ("hot_swap_login_failed" if already_initialized else "mt5_login_failed")
                _mark_active_job_fatal(profile_id, log, reason=reason, message=em, owner_job=job)
                _push_event(_make_error_event(job, reason, em))
                if prepare_only:
                    _fail_pending_start_job(profile_id, reason, em, log)
                _cleanup_failed_mt5_session(
                    job,
                    log,
                    terminal_path,
                    slot_dir,
                    profile_id,
                    slot_id,
                    reason=reason,
                )
                return

            ok_v, why_v = verify_login_session(mt5, int(login), server, log, slot_id, profile_id)
            if not ok_v:
                if already_initialized and _recovery_depth < max_rec:
                    ret_fb = _cold_fallback_from_hot("mt5_verify_failed", why_v)
                    return ret_fb
                log.error(
                    "[MT5_VERIFY] failed mode=%s cmd_type=%s profile_id=%s slot_id=%s login=%s server=%s why=%s",
                    mode,
                    cmd_type,
                    profile_id,
                    slot_id,
                    login,
                    server,
                    why_v,
                )
                _mark_active_job_fatal(profile_id, log, reason="mt5_verify_failed", message=why_v, owner_job=job)
                _push_event(_make_error_event(job, "mt5_verify_failed", why_v))
                if prepare_only:
                    _fail_pending_start_job(profile_id, "mt5_verify_failed", why_v, log)
                _cleanup_failed_mt5_session(
                    job,
                    log,
                    terminal_path,
                    slot_dir,
                    profile_id,
                    slot_id,
                    reason="mt5_verify_failed",
                )
                return

            try:
                ai = mt5.account_info()
                cur = int(getattr(ai, "login", 0) or 0) if ai else 0
                log.info(
                    "[MT5_LOGIN] mode=%s cmd_type=%s mt5.login ok profile_id=%s slot_id=%s account_info.login=%s expected=%s verify=%s",
                    mode,
                    cmd_type,
                    profile_id,
                    slot_id,
                    cur,
                    login,
                    why_v,
                )
                if ai:
                    _tm = getattr(ai, "trade_mode", None)
                    _mm = getattr(ai, "margin_mode", None)
                    log.info(
                        "[MT5_LOGIN] account_diag trade_mode=%s margin_mode=%s server=%s",
                        _tm,
                        _mm,
                        getattr(ai, "server", None),
                    )
            except Exception as e:
                log.debug("[MT5_LOGIN] account_info after login skipped: %s", e)
            _ph("mt5_login_end")
            if _defer_cfg_write:
                _delay_persist = float(os.getenv("HOT_SWAP_CONFIG_PERSIST_DELAY_SEC", "5") or "5")

                def _persist_hot_swap_config() -> None:
                    time.sleep(_delay_persist)
                    try:
                        try:
                            from worker.mt5_surgeon import write_config_ini
                        except ImportError:
                            from runner.app.worker.mt5_surgeon import write_config_ini
                        write_config_ini(
                            terminal_path=terminal_path,
                            login=int(login),
                            password=password,
                            server=server,
                            warm_mode=False,
                        )
                        log.info(
                            "[MT5_LOGIN] hot_swap deferred config.ini persisted profile_id=%s slot_id=%s delay_sec=%s",
                            profile_id,
                            slot_id,
                            _delay_persist,
                        )
                    except Exception as ex:
                        log.warning(
                            "[MT5_LOGIN] hot_swap deferred config.ini failed profile_id=%s slot_id=%s err=%s",
                            profile_id,
                            slot_id,
                            ex,
                        )

                threading.Thread(
                    target=_persist_hot_swap_config,
                    daemon=True,
                    name="hot_swap_persist_config",
                ).start()
            # After user login, MT5 may sync heavy history/symbols; a short pause before
            # broker_ready reduces UI freeze / spinner. Default 0 â€” set POST_LOGIN_SETTLE_SEC=2 in .env if needed.
            _settle = float(os.getenv("POST_LOGIN_SETTLE_SEC", "0") or 0)
            if _settle > 0:
                log.info(
                    "[MT5_LOGIN] post_login_settle_sec=%s mode=%s profile_id=%s slot_id=%s",
                    _settle,
                    mode,
                    profile_id,
                    slot_id,
                )
                time.sleep(_settle)

    if use_ea_bridge:
        _ph("broker_wait_end", "ea_bridge_skipped")
    elif direct_ea_runtime:
        _ph("broker_wait_end", "direct_ea_skipped")
    elif prepare_only:
        _ph("broker_wait_end", "terminal_log_ready_skipped")
    elif skip_attached_start_checks:
        _ph("broker_wait_end", "skipped")
    else:
        if not _wait_for_broker_connection(
            profile_id=profile_id,
            slot_id=slot_id,
            slot_dir=slot_dir,
            timeout_sec=connect_timeout_sec,
            log=log,
        ):
            _ph("broker_wait_end", "fail")
            _push_event(_make_error_event(job, "connection_timeout"))
            if prepare_only:
                _fail_pending_start_job(profile_id, "connection_timeout", "broker connection timeout", log)
            _cleanup_failed_mt5_session(
                job,
                log,
                terminal_path,
                slot_dir,
                profile_id,
                slot_id,
                reason="connection_timeout",
            )
            return

        _ph("broker_wait_end")
    if prepare_only:
        if use_ea_bridge:
            _ph("prepare_ea_bridge_ready_begin")
            if not wait_for_ea_bridge_ready(
                env=_runner_env_storage(),
                slot_dir=slot_dir,
                slot_id=slot_id,
                account_id=profile_id,
                expected_login=login,
                expected_server=server,
                deployment_id=str(job.get("deployment_id") or ""),
                runtime_owner_token=str(job.get("runtime_owner_token") or os.getenv("RUNNER_RUNTIME_OWNER_TOKEN") or ""),
                runtime_generation=job.get("runtime_generation") or os.getenv("RUNNER_RUNTIME_GENERATION"),
                terminal_path=terminal_path,
                log=log,
            ):
                _ph("prepare_ea_bridge_ready_end", "fail")
                _mark_active_job_fatal(
                    profile_id,
                    log,
                    reason="ea_bridge_ready_failed",
                    message="EA bridge heartbeat/account check failed",
                    owner_job=job,
                    runtime_state="fatal_ea_bridge_ready_failed",
                )
                _push_event(_make_error_event(job, "ea_bridge_ready_failed", "EA bridge heartbeat/account check failed", cmd_type))
                _cleanup_failed_mt5_session(
                    job,
                    log,
                    terminal_path,
                    slot_dir,
                    profile_id,
                    slot_id,
                    reason="ea_bridge_ready_failed",
                )
                return
            _ph("prepare_ea_bridge_ready_end")
        cfg_hold = _runner_env_storage()
        prepared_expires_at = int(time.time() + float(getattr(cfg_hold, "prepared_session_ttl_sec", 300.0) or 300.0))
        _update_active_job(
            profile_id,
            log,
            runtime_state="prepared_waiting",
            prepared_at=int(time.time()),
            prepared_expires_at=prepared_expires_at,
            cmd_id=job.get("cmd_id"),
            cmd_type="prepare_account",
            requested_cmd_type=job.get("requested_cmd_type") or job.get("_incoming_cmd_type") or "prepare_account",
            slot_id=slot_id,
            terminal_path=terminal_path,
            bridge_available=True if use_ea_bridge else None,
            execution_bridge_mode="ea_file_bridge" if use_ea_bridge else None,
        )
        _emit_ready_or_prepared(job, profile_id, slot_id, terminal_path, True, log)
        log.info(
            "[PREPARED] account_prepared emitted cmd_id=%s profile_id=%s slot_id=%s expires_at=%s",
            job.get("cmd_id"),
            profile_id,
            slot_id,
            prepared_expires_at,
        )

        if startup_watchdog_cancel is not None:
            startup_watchdog_cancel.set()
            _ph("startup_watchdog_cancel")

        detach_requested = threading.Event()
        stop_prepare_watch = threading.Event()
        threading.Thread(
            target=_detach_signal_watcher,
            args=(profile_id, stop_prepare_watch, detach_requested, log),
            daemon=True,
        ).start()
        hold_result = _hold_prepared_session(
            job,
            profile_id,
            slot_id,
            log,
            detach_requested=detach_requested,
            start_loader=lambda: _consume_prepared_start_job(profile_id, slot_id, terminal_path, log),
        )
        stop_prepare_watch.set()

        if isinstance(hold_result, dict) and hold_result:
            start_job = hold_result
            _update_active_job(
                profile_id,
                log,
                runtime_state="starting_from_prepared",
                cmd_id=start_job.get("cmd_id"),
                cmd_type=start_job.get("cmd_type") or "start_bot",
                requested_cmd_type=start_job.get("requested_cmd_type") or start_job.get("_incoming_cmd_type") or "start_bot",
                deployment_id=start_job.get("deployment_id"),
                telegram_id=start_job.get("telegram_id"),
                created_at=start_job.get("created_at"),
                strategy_id=start_job.get("strategy_id") or start_job.get("bot_code"),
                terminal_path=terminal_path,
                slot_id=slot_id,
            )
            return run_bot(
                start_job,
                log,
                already_initialized=True,
                startup_watchdog_cancel=None,
                prepared_session=True,
            )

        if hold_result == "detach":
            _update_active_job(profile_id, log, runtime_state="detaching_prepared")
            _fail_pending_start_job(profile_id, "detached_before_start", "prepared session detached before start", log)
            detach_cleanup_ok = _perform_soft_detach_cleanup(job, log, terminal_path, slot_dir, profile_id, slot_id)
            return "warm_loop" if detach_cleanup_ok and _warm_inbox_after_detach(_runner_env_storage()) else None

        log.info(
            "[PREPARED] ttl expired cmd_id=%s profile_id=%s slot_id=%s -> cleanup without event",
            job.get("cmd_id"),
            profile_id,
            slot_id,
        )
        _mark_active_job_terminal(
            profile_id,
            log,
            reason="prepared_session_expired",
            runtime_state="stopped",
            message="prepared_session_expired",
        )
        _cleanup_failed_mt5_session(
            job,
            log,
            terminal_path,
            slot_dir,
            profile_id,
            slot_id,
            reason="prepared_session_expired",
        )
        _push_event({
            "event": "login_slot_released",
            "event_type": "login_slot_released",
            "cmd_id": job.get("cmd_id"),
            "command_id": job.get("cmd_id"),
            "cmd_type": "prepare_account",
            "requested_cmd_type": job.get("requested_cmd_type") or job.get("_incoming_cmd_type") or "RESERVE_OR_LOGIN_SLOT",
            "created_at": job.get("created_at"),
            "profile_id": profile_id,
            "account_id": job.get("account_id") or profile_id,
            "deployment_id": job.get("deployment_id"),
            "node_id": job.get("node_id"),
            "slot_id": slot_id,
            "account_login": job.get("account_login") or job.get("login"),
            "account_server": job.get("account_server") or job.get("server"),
            "login_reservation_id": job.get("login_reservation_id") or job.get("reservation_id") or "",
            "reservation_id": job.get("login_reservation_id") or job.get("reservation_id") or "",
            "binding_id": job.get("binding_id") or "",
            "login_slot_ttl_sec": job.get("login_slot_ttl_sec") or "",
            "status": "released",
            "reason": "expired_not_claimed",
            "cleanup_done": True,
        })
        return None

    if runtime_start and use_ea_bridge:
        _ph("ea_bridge_ready_begin")
        if not wait_for_ea_bridge_ready(
            env=_runner_env_storage(),
            slot_dir=slot_dir,
            slot_id=slot_id,
            account_id=profile_id,
            expected_login=login,
            expected_server=server,
            deployment_id=str(job.get("deployment_id") or ""),
            runtime_owner_token=str(job.get("runtime_owner_token") or os.getenv("RUNNER_RUNTIME_OWNER_TOKEN") or ""),
            runtime_generation=job.get("runtime_generation") or os.getenv("RUNNER_RUNTIME_GENERATION"),
            terminal_path=terminal_path,
            log=log,
        ):
            _ph("ea_bridge_ready_end", "fail")
            _mark_active_job_fatal(
                profile_id,
                log,
                reason="ea_bridge_ready_failed",
                message="ea_bridge_ready_failed",
                owner_job=job,
                runtime_state="fatal_ea_bridge_ready_failed",
            )
            _push_event(_make_error_event(job, "ea_bridge_ready_failed", "EA bridge heartbeat/account check failed", cmd_type))
            _cleanup_failed_mt5_session(
                job,
                log,
                terminal_path,
                slot_dir,
                profile_id,
                slot_id,
                reason="ea_bridge_ready_failed",
            )
            return
        _ph("ea_bridge_ready_end")
        if not _mark_active_job_running(
            profile_id,
            log,
            job=job,
            slot_id=slot_id,
            terminal_path=terminal_path,
            bridge_mode="ea_file_bridge",
        ):
            _ph("active_job_running_mark", "stale")
            _cleanup_failed_mt5_session(
                job,
                log,
                terminal_path,
                slot_dir,
                profile_id,
                slot_id,
                reason="active_job_cancelled_during_bootstrap",
            )
            return

    if runtime_start and direct_ea_runtime:
        if not _mark_active_job_running(
            profile_id,
            log,
            job=job,
            slot_id=slot_id,
            terminal_path=terminal_path,
            bridge_mode="direct_mt5_ea",
        ):
            _ph("active_job_running_mark", "stale")
            _cleanup_failed_mt5_session(
                job,
                log,
                terminal_path,
                slot_dir,
                profile_id,
                slot_id,
                reason="active_job_cancelled_during_bootstrap",
            )
            return

    if runtime_start and not use_ea_bridge and not direct_ea_runtime:
        _ph("trade_ready_begin")
        if not _ensure_start_bot_trade_ready(
            job,
            log,
            cmd_type=cmd_type,
            terminal_path=terminal_path,
            slot_dir=slot_dir,
            config_path=config_path,
            profile_id=profile_id,
            slot_id=slot_id,
            login=login,
            password=password,
            server=server,
            boot_timeout_sec=boot_timeout_sec,
            boot_wait_sec=boot_wait_sec,
            connect_timeout_sec=connect_timeout_sec,
            init_retry_count=init_retry_count,
            login_timeout_sec=login_timeout_sec,
            recovery_depth=_recovery_depth,
            max_recovery_depth=max_rec,
        ):
            _ph("trade_ready_end", "fail")
            _cleanup_failed_mt5_session(
                job,
                log,
                terminal_path,
                slot_dir,
                profile_id,
                slot_id,
                reason="trade_ready_failed",
            )
            return
        _ph("trade_ready_end")
        if not _mark_active_job_running(
            profile_id,
            log,
            job=job,
            slot_id=slot_id,
            terminal_path=terminal_path,
        ):
            _ph("active_job_running_mark", "stale")
            _cleanup_failed_mt5_session(
                job,
                log,
                terminal_path,
                slot_dir,
                profile_id,
                slot_id,
                reason="active_job_cancelled_during_bootstrap",
            )
            return

    stop_hb = threading.Event()
    worker_exec_bridge_thread: threading.Thread | None = None
    worker_owns_mt5 = str(job.get("worker_owns_mt5") or os.getenv("RUNNER_SLOT_WORKER_OWNS_MT5", "1")).strip().lower() in (
        "1",
        "true",
        "yes",
        "on",
    )
    external_runtime_owns_mt5 = str(job.get("external_runtime_owns_mt5") or "").strip().lower() in (
        "1",
        "true",
        "yes",
        "on",
    )
    ea_file_bridge_enabled = bool(use_ea_bridge)
    worker_exec_bridge_enabled = (not ea_file_bridge_enabled) and worker_owns_mt5 and not external_runtime_owns_mt5 and os.getenv(
        "RUNNER_WORKER_EXECUTION_BRIDGE_ENABLED", "1"
    ).strip().lower() in ("1", "true", "yes", "on")
    if external_runtime_owns_mt5:
        log.info(
            "[WORKER_EXEC_BRIDGE] disabled profile_id=%s slot_id=%s reason=external_runtime_owns_mt5",
            profile_id,
            slot_id,
        )
    if ea_file_bridge_enabled:
        try:
            _, worker_exec_bridge_thread = start_ea_file_execution_bridge(
                _runner_env_storage(),
                slot_id=slot_id,
                account_id=profile_id,
                log=log,
                stop_event=stop_hb,
                slot_dir=slot_dir,
                terminal_path=terminal_path,
                deployment_id=str(job.get("deployment_id") or ""),
                runtime_owner_token=str(job.get("runtime_owner_token") or os.getenv("RUNNER_RUNTIME_OWNER_TOKEN") or ""),
                runtime_generation=job.get("runtime_generation") or os.getenv("RUNNER_RUNTIME_GENERATION"),
            )
            log.info(
                "[EA_BRIDGE] execution bridge enabled profile_id=%s slot_id=%s",
                profile_id,
                slot_id,
            )
        except Exception as exc:
            log.exception(
                "[EA_BRIDGE] execution bridge start failed profile_id=%s slot_id=%s err=%s",
                profile_id,
                slot_id,
                exc,
            )
            _push_event(_make_error_event(job, "ea_bridge_execution_bridge_failed", str(exc), cmd_type))
            return
    elif worker_exec_bridge_enabled:
        try:
            _, worker_exec_bridge_thread = start_worker_execution_bridge(
                _runner_env_storage(),
                slot_id=slot_id,
                account_id=profile_id,
                log=log,
                stop_event=stop_hb,
                deployment_id=str(job.get("deployment_id") or ""),
                expected_login=str(job.get("account_login") or job.get("login") or ""),
                expected_server=str(job.get("account_server") or job.get("server") or ""),
                runtime_owner_token=str(job.get("runtime_owner_token") or os.getenv("RUNNER_RUNTIME_OWNER_TOKEN") or ""),
                runtime_generation=job.get("runtime_generation") or os.getenv("RUNNER_RUNTIME_GENERATION"),
            )
            log.info(
                "[WORKER_EXEC_BRIDGE] enabled profile_id=%s slot_id=%s attached_terminal=%s",
                profile_id,
                slot_id,
                already_initialized,
            )
        except Exception as exc:
            log.exception(
                "[WORKER_EXEC_BRIDGE] start failed profile_id=%s slot_id=%s err=%s",
                profile_id,
                slot_id,
                exc,
            )
            _push_event(_make_error_event(job, "worker_execution_bridge_failed", str(exc), cmd_type))
            return

    _emit_ready_or_prepared(job, profile_id, slot_id, terminal_path, False, log)
    log.info("[MINIAPP_LOGIN] bot_ready emitted profile_id=%s slot_id=%s", profile_id, slot_id)

    if startup_watchdog_cancel is not None:
        startup_watchdog_cancel.set()
        _ph("startup_watchdog_cancel")

    strategy_id = str(job.get("strategy_id") or job.get("bot_code") or "").strip()
    if not strategy_id:
        log.error("[START_BOT] missing strategy_id profile_id=%s slot_id=%s", profile_id, slot_id)
        _push_event(_make_error_event(job, "missing_strategy_id", "start_bot job missing strategy_id/bot_code", "start_bot"))
        stop_hb.set()
        if worker_exec_bridge_thread is not None:
            try:
                worker_exec_bridge_thread.join(timeout=2.0)
            except Exception:
                pass
        return

    if direct_ea_runtime:
        log.info(
            "[DIRECT_EA] local_strategy_skipped profile_id=%s slot_id=%s strategy_id=%s",
            profile_id,
            slot_id,
            strategy_id,
        )
        return _hold_direct_ea_runtime(
            job,
            log,
            profile_id=profile_id,
            slot_id=slot_id,
            terminal_path=terminal_path,
            slot_dir=slot_dir,
            stop_hb=stop_hb,
        )

    if _job_is_backend_executor_only(job) or (
        use_ea_bridge
        and not _job_runs_local_windows_strategy(job)
        and os.getenv("RUNNER_EA_BRIDGE_BACKEND_EXECUTOR_ONLY", "1").strip().lower() in ("1", "true", "yes", "on")
    ):
        log.info(
            "[BACKEND_EXECUTOR_ONLY] local_strategy_skipped profile_id=%s slot_id=%s strategy_id=%s ea_bridge=%s",
            profile_id,
            slot_id,
            strategy_id,
            use_ea_bridge,
        )
        return _hold_backend_executor_bridge(
            job,
            log,
            profile_id=profile_id,
            slot_id=slot_id,
            terminal_path=terminal_path,
            slot_dir=slot_dir,
            stop_hb=stop_hb,
            worker_exec_bridge_thread=worker_exec_bridge_thread,
        )

    if local_bot_trading_is_locked(
        job=job,
        log=log,
        profile_id=profile_id,
        slot_id=slot_id,
        strategy_id=strategy_id,
        stop_hb=stop_hb,
        worker_exec_bridge_thread=worker_exec_bridge_thread,
    ):
        return

    detach_requested = threading.Event()
    hb_thread = threading.Thread(
        target=_heartbeat_loop,
        args=(
            slot_id,
            profile_id,
            stop_hb,
            float(os.getenv("HEARTBEAT_SEC", "5")),
            _heartbeat_extra_from_job(
                job,
                cmd_type=cmd_type or "start_bot",
                prepared=False,
                terminal_path=terminal_path,
            ),
        ),
        daemon=True,
    )
    hb_thread.start()
    threading.Thread(
        target=_detach_signal_watcher,
        args=(profile_id, stop_hb, detach_requested, log),
        daemon=True,
    ).start()

    # Strategy must not block the main thread: otherwise detach sets stop_hb but `finally`
    # cleanup only runs after mod.run() returns. If a bot ignores stop_event, MT5 keeps trading
    # until the process ends. Main thread waits here so detach can reach cleanup.
    strategy_err: list[BaseException | None] = [None]

    def _strategy_worker() -> None:
        try:
            _run_strategy(strategy_id, job, log, stop_event=stop_hb)
        except BaseException as e:
            strategy_err[0] = e
            log.exception(
                "[START_BOT] strategy thread failed profile_id=%s slot_id=%s error=%s",
                profile_id,
                slot_id,
                e,
            )

    str_thread = threading.Thread(target=_strategy_worker, name="strategy_run", daemon=False)
    str_thread.start()
    detach_grace_sec = _detach_join_timeout(profile_id)
    keep_prepared_after_stop = False
    force_worker_exit_after_detach = False

    try:
        while str_thread.is_alive():
            if detach_requested.is_set():
                keep_prepared_after_stop = _stop_should_keep_prepared(profile_id)
                try:
                    from worker.mt5_idle_cleanup import disable_algo_trading_if_enabled
                except ImportError:
                    from runner.app.worker.mt5_idle_cleanup import disable_algo_trading_if_enabled
                try:
                    disable_algo_trading_if_enabled(terminal_path, log, _runner_env_storage())
                except Exception as e:
                    log.debug("[DETACH] early disable_algo skipped profile_id=%s err=%s", profile_id, e)
                log.info(
                    "[DETACH] waiting for strategy thread profile_id=%s slot_id=%s grace_sec=%s",
                    profile_id,
                    slot_id,
                    detach_grace_sec,
                )
                str_thread.join(timeout=detach_grace_sec)
                if str_thread.is_alive():
                    log.warning(
                        "[DETACH] strategy still running after grace; proceeding to cleanup profile_id=%s slot_id=%s",
                        profile_id,
                        slot_id,
                    )
                    if keep_prepared_after_stop:
                        log.error(
                            "[DETACH] stop_bot strategy did not stop fast; exiting worker for safety profile_id=%s slot_id=%s",
                            profile_id,
                            slot_id,
                        )
                        os._exit(124)
                    force_worker_exit_after_detach = True
                break
            time.sleep(0.15)
    finally:
        err = strategy_err[0]
        detach_cleanup_ok = False
        if err is not None:
            _push_event(_make_error_event(job, "strategy_runtime_failed", str(err), "start_bot"))
        if detach_requested.is_set():
            keep_prepared_after_stop = keep_prepared_after_stop or _stop_should_keep_prepared(profile_id)
            if keep_prepared_after_stop:
                detach_cleanup_ok = True
            else:
                try:
                    detach_cleanup_ok = _perform_soft_detach_cleanup(job, log, terminal_path, slot_dir, profile_id, slot_id)
                except Exception as e:
                    log.exception("[SOFT_DETACH] cleanup failed profile_id=%s err=%s", profile_id, e)
                if force_worker_exit_after_detach:
                    log.warning(
                        "[DETACH] force exit bot worker after stop_bot; MT5 terminal preserved profile_id=%s slot_id=%s",
                        profile_id,
                        slot_id,
                    )
                    os._exit(0)
        else:
            try:
                from worker.mt5_idle_cleanup import transition_terminal_to_idle_standby
            except ImportError:
                from runner.app.worker.mt5_idle_cleanup import transition_terminal_to_idle_standby
            try:
                cfg_end = _runner_env_storage()
                if not transition_terminal_to_idle_standby(
                    log, cfg_end, terminal_path, slot_dir, profile_id, slot_id
                ):
                    log.warning(
                        "[IDLE_STANDBY] bot ended without detach; idle cleanup failed profile_id=%s",
                        profile_id,
                    )
            except Exception as e:
                log.exception("[IDLE_STANDBY] bot end profile_id=%s err=%s", profile_id, e)
        stop_hb.set()
        if hb_thread.is_alive():
            hb_thread.join(timeout=1.0)
        if worker_exec_bridge_thread is not None:
            try:
                worker_exec_bridge_thread.join(timeout=2.0)
            except Exception:
                pass
        gc.collect()
    if detach_requested.is_set():
        if keep_prepared_after_stop:
            return _hold_prepared_after_stop(job, log, terminal_path, slot_dir, profile_id, slot_id)
        return "warm_loop" if detach_cleanup_ok and _warm_inbox_after_detach(_runner_env_storage()) else None
    return None




