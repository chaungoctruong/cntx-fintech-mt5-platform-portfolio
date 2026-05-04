from __future__ import annotations

import argparse
import json
import logging
import os
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any

try:
    import MetaTrader5 as mt5
except ImportError:  # pragma: no cover - validated by runtime checks
    mt5 = None

try:
    import psutil
except ImportError:  # pragma: no cover - psutil is available in production
    psutil = None

from runner.app.interactive_verification_handoff import (
    clear_verification_request,
    list_pending_verification_requests,
    load_verification_request,
    load_verification_response,
    update_verification_request,
    write_verification_response,
)
from runner.app.runner_live_status import _current_process_session_id, _session_is_allowed
from runner.app.shared.config import RunnerEnv, ensure_required_env, load_env
from runner.app.shared.mt5_credential_state import detect_dirty_mt5_credential_state
from runner.control_plane.verification import (
    AccountVerifier,
    _template_terminal_lock,
    _template_terminal_lock_path,
    _terminal_log_offset,
    _terminal_log_path,
    _wait_for_terminal_login_log,
)

log = logging.getLogger("runner.template_verification_worker")

_TEMPLATE_TERMINAL_LOG_TIMEOUT_FLOOR_SEC = 75.0
_TEMPLATE_TERMINAL_HARD_CAP_FLOOR_SEC = 90.0


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Dedicated no-kill MT5 template verification worker.")
    parser.add_argument("--job-id", default="", help="Process one verification handoff request by job id.")
    parser.add_argument("--child", action="store_true", help="Internal mode: process one job without taking worker lock.")
    parser.add_argument("--once", action="store_true", help="Process currently pending template requests and exit.")
    parser.add_argument("--poll-sec", type=float, default=0.1, help="Polling interval for pending template requests.")
    parser.add_argument("--idle-exit-sec", type=float, default=0.0, help="Exit after this many idle seconds; 0 means stay running.")
    return parser.parse_args()


def _force_template_worker_env() -> None:
    os.environ["RUNNER_VERIFICATION_USE_TEMPLATE"] = "1"
    os.environ.setdefault("RUNNER_VERIFICATION_TEMPLATE_SLOT_ID", "template")
    # Respect an explicit operator setting. Production verify lanes can set
    # NO_KILL=0 together with RECYCLE_WORKER_TERMINAL=1 to clear stale MT5
    # template terminals before each credential check.
    os.environ.setdefault("RUNNER_TEMPLATE_VERIFICATION_NO_KILL", "1")
    os.environ["RUNNER_VERIFICATION_SUBPROCESS_ENABLED"] = "0"
    templates_root = str(os.getenv("TEMPLATES_ROOT") or "").strip()
    if templates_root and not str(os.getenv("RUNNER_TEMPLATE_TERMINAL_PATH") or "").strip():
        os.environ["RUNNER_TEMPLATE_TERMINAL_PATH"] = str((Path(templates_root).expanduser() / "terminal64.exe").resolve())


def _setup_logging(env: RunnerEnv) -> None:
    log_path = (env.logs_dir / "template_verification_worker.log").resolve()
    log_path.parent.mkdir(parents=True, exist_ok=True)
    root = logging.getLogger()
    if not root.handlers:
        logging.basicConfig(
            level=logging.INFO,
            format="%(asctime)s %(levelname)s %(name)s %(message)s",
            handlers=[logging.FileHandler(log_path, encoding="utf-8"), logging.StreamHandler()],
        )


def _process_exists(pid: int) -> bool:
    if pid <= 0:
        return False
    if psutil is not None:
        try:
            return bool(psutil.pid_exists(pid))
        except Exception:
            return True
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except Exception:
        return True
    return True


def _terminate_python_child(pid: int) -> None:
    if pid <= 0:
        return
    try:
        if psutil is not None:
            proc = psutil.Process(pid)
            proc.terminate()
            try:
                proc.wait(timeout=2.0)
                return
            except Exception:
                pass
            # Kill only the Python verifier process. Do not walk children:
            # a spawned terminal64.exe must stay alive in no-kill template mode.
            proc.kill()
            return
    except Exception:
        pass
    try:
        os.kill(pid, 15)
    except Exception:
        pass


def _clear_template_locks_owned_by_pid(env: RunnerEnv, pid: int) -> int:
    if pid <= 0:
        return 0
    lock_root = (env.storage_dir / "control_plane" / "template_terminal_locks").resolve()
    removed = 0
    for path in lock_root.glob("*.lock") if lock_root.is_dir() else []:
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
            owner_pid = int(payload.get("pid") or 0) if isinstance(payload, dict) else 0
        except Exception:
            owner_pid = 0
        if owner_pid != pid:
            continue
        try:
            path.unlink(missing_ok=True)
            removed += 1
        except OSError:
            pass
    return removed


def _lock_path(env: RunnerEnv) -> Path:
    return (env.storage_dir / "template_verification_worker.lock").resolve()


@contextmanager
def _single_worker_lock(env: RunnerEnv):
    path = _lock_path(env)
    path.parent.mkdir(parents=True, exist_ok=True)
    acquired = False
    for _ in range(2):
        try:
            fd = os.open(str(path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump({"pid": os.getpid(), "started_at": time.time()}, handle)
            acquired = True
            break
        except FileExistsError:
            try:
                payload = json.loads(path.read_text(encoding="utf-8"))
                owner_pid = int(payload.get("pid") or 0) if isinstance(payload, dict) else 0
            except Exception:
                owner_pid = 0
            if owner_pid <= 0 or not _process_exists(owner_pid):
                try:
                    path.unlink(missing_ok=True)
                except OSError:
                    pass
                continue
            raise SystemExit(f"template_verification_worker_already_running:{owner_pid}")
    try:
        yield
    finally:
        if acquired:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass


def _status_path(env: RunnerEnv, job_id: str = "") -> Path:
    base = (env.storage_dir / "template_verification_worker_status").resolve()
    base.mkdir(parents=True, exist_ok=True)
    name = f"{str(job_id or '').strip()}.json" if str(job_id or "").strip() else "latest.json"
    return base / name


def _safe_request_summary(env: RunnerEnv, request: dict[str, Any]) -> dict[str, Any]:
    bundle = dict(request.get("bundle") or {})
    account = dict(bundle.get("account") or {})
    terminal_path, terminal_path_source = _template_terminal_path_for_request(env, request)
    return {
        "account_id": str(request.get("account_id") or bundle.get("account_id") or account.get("account_id") or "").strip(),
        "slot_id": str(request.get("slot_id") or bundle.get("slot_id") or "").strip(),
        "runner_id": str(bundle.get("runner_id") or env.node_id),
        "login": _mask_login(str(account.get("login") or bundle.get("login") or "").strip()),
        "server": str(account.get("server") or bundle.get("server") or "").strip(),
        "terminal_path": terminal_path,
        "terminal_path_source": terminal_path_source,
    }


def _write_status(env: RunnerEnv, phase: str, *, job_id: str = "", request: dict[str, Any] | None = None, **extra: Any) -> None:
    payload: dict[str, Any] = {
        "phase": str(phase or "").strip(),
        "pid": os.getpid(),
        "updated_at": time.time(),
        "current_session_id": _current_process_session_id(),
    }
    if job_id:
        payload["job_id"] = str(job_id)
    if request:
        payload.update(_safe_request_summary(env, request))
    payload.update(extra)
    text = json.dumps(payload, ensure_ascii=False, indent=2, default=str)
    try:
        _status_path(env).write_text(text, encoding="utf-8")
        if job_id:
            _status_path(env, job_id).write_text(text, encoding="utf-8")
    except Exception:
        pass
    try:
        print(json.dumps(payload, ensure_ascii=False, default=str), flush=True)
    except Exception:
        pass


def _template_slot_id(env: RunnerEnv) -> str:
    return str(getattr(env, "verification_template_slot_id", "template") or "template").strip()


def _is_template_request(env: RunnerEnv, request: dict[str, Any]) -> bool:
    template_slot = _template_slot_id(env).lower()
    bundle = dict(request.get("bundle") or {})
    slot_id = str(request.get("slot_id") or bundle.get("slot_id") or "").strip().lower()
    return bool(getattr(env, "verification_use_template", False)) and slot_id == template_slot


def _failed_result(request: dict[str, Any], env: RunnerEnv, reason: str) -> dict[str, Any]:
    bundle = dict(request.get("bundle") or {})
    account = dict(bundle.get("account") or {})
    return {
        "account_id": str(request.get("account_id") or bundle.get("account_id") or account.get("account_id") or ""),
        "slot_id": _template_slot_id(env),
        "runner_id": env.node_id,
        "server": str(account.get("server") or bundle.get("server") or ""),
        "login": str(account.get("login") or bundle.get("login") or ""),
        "verified": False,
        "reason": str(reason or "template_verification_worker_failed"),
        "phase": str(reason or "template_verification_worker_failed"),
        "verification_method": "template_mt5_api_no_kill",
        "template_no_kill": True,
    }


def _mask_login(login: object) -> str:
    text = str(login or "").strip()
    if len(text) <= 6:
        return "***" if text else ""
    return f"{text[:3]}***{text[-3:]}"


def _stringify_mt5_error(raw: object) -> str:
    if raw in (None, "", ()):
        return ""
    try:
        if isinstance(raw, (tuple, list)) and len(raw) >= 2:
            return f"{raw[0]}:{raw[1]}"
    except Exception:
        pass
    return str(raw)


def _is_auth_failure_text(text: str) -> bool:
    lowered = str(text or "").lower()
    return any(
        token in lowered
        for token in (
            "authorization failed",
            "invalid account",
            "account_not_found",
            "account not found",
            "invalid server",
            "wrong password",
            "bad credentials",
        )
    )


def _norm_server(value: object) -> str:
    return str(value or "").strip().lower()


def _request_account(request: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    bundle = dict(request.get("bundle") or {})
    account = dict(bundle.get("account") or {})
    merged = {**bundle, **account}
    return bundle, merged


def _env_token(value: object) -> str:
    raw = str(value or "").strip().upper()
    token = "".join(ch if ch.isalnum() else "_" for ch in raw)
    while "__" in token:
        token = token.replace("__", "_")
    return token.strip("_")


def _split_path_pool(raw: object) -> list[str]:
    paths: list[str] = []
    seen: set[str] = set()
    for item in str(raw or "").replace(";", ",").split(","):
        path = str(item or "").strip().strip('"')
        if not path:
            continue
        try:
            resolved = str(Path(path).expanduser().resolve())
        except Exception:
            resolved = path
        key = resolved.lower()
        if key in seen:
            continue
        seen.add(key)
        paths.append(resolved)
    return paths


def _template_terminal_path_candidates_for_request(env: RunnerEnv, request: dict[str, Any]) -> list[tuple[str, str]]:
    bundle, account = _request_account(request)
    broker = str(account.get("broker") or bundle.get("broker") or "").strip()
    server = str(account.get("server") or bundle.get("server") or "").strip()

    pool_env_names: list[str] = []
    single_env_names: list[str] = []
    server_token = _env_token(server)
    broker_token = _env_token(broker)
    if server_token:
        pool_env_names.extend(
            [
                f"RUNNER_TEMPLATE_TERMINAL_PATH_POOL_SERVER_{server_token}",
                f"RUNNER_TEMPLATE_TERMINAL_PATH_POOL_{server_token}",
            ]
        )
        single_env_names.extend(
            [
                f"RUNNER_TEMPLATE_TERMINAL_PATH_SERVER_{server_token}",
                f"RUNNER_TEMPLATE_TERMINAL_PATH_{server_token}",
            ]
        )
        server_prefix = server_token.split("_", 1)[0]
        if server_prefix and server_prefix != server_token:
            pool_env_names.append(f"RUNNER_TEMPLATE_TERMINAL_PATH_POOL_{server_prefix}")
            single_env_names.append(f"RUNNER_TEMPLATE_TERMINAL_PATH_{server_prefix}")
    if broker_token:
        pool_env_names.extend(
            [
                f"RUNNER_TEMPLATE_TERMINAL_PATH_POOL_BROKER_{broker_token}",
                f"RUNNER_TEMPLATE_TERMINAL_PATH_POOL_{broker_token}",
            ]
        )
        single_env_names.extend(
            [
                f"RUNNER_TEMPLATE_TERMINAL_PATH_BROKER_{broker_token}",
                f"RUNNER_TEMPLATE_TERMINAL_PATH_{broker_token}",
            ]
        )

    candidates: list[tuple[str, str]] = []
    seen_env: set[str] = set()
    seen_paths: set[str] = set()

    def add_candidate(path: str, source: str) -> None:
        try:
            resolved = str(Path(path).expanduser().resolve())
        except Exception:
            resolved = str(path or "").strip()
        if not resolved:
            return
        key = resolved.lower()
        if key in seen_paths:
            return
        seen_paths.add(key)
        candidates.append((resolved, source))

    for env_name in pool_env_names:
        if env_name in seen_env:
            continue
        seen_env.add(env_name)
        raw = str(os.getenv(env_name) or "").strip()
        if raw:
            for path in _split_path_pool(raw):
                add_candidate(path, env_name)

    for env_name in single_env_names:
        if env_name in seen_env:
            continue
        seen_env.add(env_name)
        raw = str(os.getenv(env_name) or "").strip()
        if raw:
            add_candidate(raw, env_name)

    configured = str(getattr(env, "template_terminal_path", "") or "").strip()
    if configured:
        add_candidate(configured, "RUNNER_TEMPLATE_TERMINAL_PATH")
    else:
        add_candidate(str((Path(env.templates_root).resolve() / "terminal64.exe").resolve()), "TEMPLATES_ROOT")
    return candidates


def _template_terminal_lock_busy(env: RunnerEnv, terminal_path: str) -> bool:
    try:
        return _template_terminal_lock_path(env, terminal_path).is_file()
    except Exception:
        return False


def _template_terminal_path_for_request(env: RunnerEnv, request: dict[str, Any]) -> tuple[str, str]:
    candidates = _template_terminal_path_candidates_for_request(env, request)
    for terminal_path, source in candidates:
        if not _template_terminal_lock_busy(env, terminal_path):
            return terminal_path, source
    if candidates:
        return candidates[0]
    return str((Path(env.templates_root).resolve() / "terminal64.exe").resolve()), "TEMPLATES_ROOT"


@contextmanager
def _template_terminal_lane_lock(env: RunnerEnv, request: dict[str, Any]):
    candidates = _template_terminal_path_candidates_for_request(env, request)
    last_error: Exception | None = None
    quick_timeout_sec = 0.05
    for terminal_path, source in candidates:
        if not Path(terminal_path).is_file():
            continue
        try:
            with _template_terminal_lock(
                env,
                terminal_path,
                timeout_sec=quick_timeout_sec,
                stale_sec=float(getattr(env, "template_terminal_lock_stale_sec", 120.0) or 120.0),
            ) as lock_path:
                yield terminal_path, source, lock_path
                return
        except TimeoutError as exc:
            last_error = exc
            continue

    if not candidates:
        yield str((Path(env.templates_root).resolve() / "terminal64.exe").resolve()), "TEMPLATES_ROOT", ""
        return

    terminal_path, source = candidates[0]
    try:
        timeout_sec = max(0.2, float(getattr(env, "template_terminal_lock_timeout_sec", 7.0) or 7.0))
        with _template_terminal_lock(
            env,
            terminal_path,
            timeout_sec=timeout_sec,
            stale_sec=float(getattr(env, "template_terminal_lock_stale_sec", 120.0) or 120.0),
        ) as lock_path:
            yield terminal_path, source, lock_path
            return
    except TimeoutError:
        if last_error is not None:
            raise last_error
        raise


def _request_timeout_sec(env: RunnerEnv, request: dict[str, Any]) -> float:
    callback_reserve_sec = 0.5
    try:
        expires_at = float((request or {}).get("expires_at") or 0.0)
    except Exception:
        expires_at = 0.0
    if expires_at > 0.0:
        return max(0.5, expires_at - time.time() - callback_reserve_sec)
    hard_cap_sec = max(
        _TEMPLATE_TERMINAL_HARD_CAP_FLOOR_SEC,
        float(getattr(env, "verification_hard_cap_sec", 7.0) or 7.0),
    )
    return max(1.0, hard_cap_sec - callback_reserve_sec)


def _persistent_session_enabled() -> bool:
    raw = str(os.getenv("RUNNER_TEMPLATE_VERIFICATION_PERSISTENT_SESSION") or "").strip().lower()
    return raw in {"1", "true", "yes", "on"}


def _terminal_log_template_enabled() -> bool:
    raw = str(os.getenv("RUNNER_TEMPLATE_VERIFICATION_TERMINAL_LOG_ENABLED") or "").strip().lower()
    if raw:
        return raw in {"1", "true", "yes", "on"}
    return True


def _safe_file_stat(path: Path) -> dict[str, object]:
    try:
        stat = path.stat()
    except OSError:
        return {"exists": False, "size": 0, "mtime": 0.0}
    return {"exists": True, "size": int(stat.st_size), "mtime": float(stat.st_mtime)}


def _recycle_worker_terminal_enabled(terminal_path: str) -> bool:
    raw = str(os.getenv("RUNNER_TEMPLATE_VERIFICATION_RECYCLE_WORKER_TERMINAL") or "").strip().lower()
    if raw not in {"1", "true", "yes", "on"}:
        return False
    if not _is_worker_owned_verify_terminal_path(terminal_path):
        return False
    no_kill = str(os.getenv("RUNNER_TEMPLATE_VERIFICATION_NO_KILL") or "").strip().lower()
    if no_kill in {"1", "true", "yes", "on"}:
        return False
    return True


def _is_worker_owned_verify_terminal_path(terminal_path: str) -> bool:
    """Return true only for dedicated verification lanes, not runtime slots.

    Verification lanes are allowed to be recycled before a credential check
    because a stale/manual MT5 instance for the same portable folder causes the
    worker's `/config` launch to exit immediately without writing account auth
    logs. Runtime slots are deliberately excluded here; START/STOP owns those.
    """

    try:
        path = Path(terminal_path).resolve()
    except Exception:
        path = Path(str(terminal_path or ""))
    parts = [part.lower() for part in path.parts]
    parent = path.parent.name.lower()
    return any(
        token.startswith(("verify-", "verify_"))
        or "verify-worker" in token
        or "verification" in token
        for token in (*parts[-4:], parent)
    )


def _stop_exact_terminal(terminal_path: str, *, timeout_sec: float = 3.0) -> list[int]:
    if psutil is None or not terminal_path:
        return []
    try:
        target = str(Path(terminal_path).resolve()).lower()
    except Exception:
        return []
    procs = []
    for proc in psutil.process_iter(attrs=["pid", "name", "exe"]):
        try:
            if str(proc.info.get("name") or "").lower() != "terminal64.exe":
                continue
            exe = str(proc.info.get("exe") or "")
            if exe and str(Path(exe).resolve()).lower() == target:
                procs.append(proc)
        except (psutil.NoSuchProcess, psutil.AccessDenied, OSError):
            continue
    stopped: list[int] = []
    for proc in procs:
        try:
            stopped.append(int(proc.pid))
            proc.terminate()
        except Exception:
            pass
    deadline = time.monotonic() + max(0.2, float(timeout_sec))
    for proc in procs:
        remaining = max(0.1, deadline - time.monotonic())
        try:
            proc.wait(timeout=remaining)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass
    return stopped


def _verify_template_with_terminal_log(env: RunnerEnv, request: dict[str, Any], job_id: str) -> dict[str, Any]:
    from runner.app.shared.mt5_bootstrap_contract import write_common_login_ini
    from runner.app.worker.mt5_surgeon import patch_terminal_ini, write_config_ini

    started = time.monotonic()
    bundle, account = _request_account(request)
    login = str(account.get("login") or "").strip()
    password = str(account.get("password") or "").strip()
    server = str(account.get("server") or "").strip()
    broker = str(account.get("broker") or bundle.get("broker") or "").strip()
    account_id = str(request.get("account_id") or bundle.get("account_id") or account.get("account_id") or "").strip()
    try:
        lane_context = _template_terminal_lane_lock(env, request)
        terminal_path, terminal_path_source, terminal_lock_path = lane_context.__enter__()
    except TimeoutError:
        return {
            "account_id": account_id,
            "slot_id": _template_slot_id(env),
            "runner_id": env.node_id,
            "broker": broker,
            "server": server,
            "login": login,
            "verified": False,
            "reason": "template_terminal_lock_timeout",
            "phase": "template_terminal_lock_timeout",
            "verification_method": "template_terminal_log",
            "template_no_kill": True,
            "worker_model": "one_worker_one_template_terminal",
            "elapsed_ms": int((time.monotonic() - started) * 1000),
        }
    try:
        slot_dir = str(Path(terminal_path).resolve().parent)
        config_path = str((Path(slot_dir) / "Config" / "config.ini").resolve())
        result = {
            "account_id": account_id,
            "slot_id": _template_slot_id(env),
            "runner_id": env.node_id,
            "broker": broker,
            "server": server,
            "login": login,
            "verified": False,
            "reason": "",
            "phase": "template_terminal_log_start",
            "terminal_path": terminal_path,
            "terminal_path_source": terminal_path_source,
            "template_terminal_lock_path": terminal_lock_path,
            "verification_method": "template_terminal_log",
            "template_no_kill": True,
            "worker_model": "one_worker_one_template_terminal",
        }
        if not login or not password or not server:
            result.update(reason="missing_mt5_credentials", phase="missing_mt5_credentials")
            return result
        if not Path(terminal_path).is_file():
            result.update(reason="template_terminal_missing", phase="template_terminal_missing")
            return result

        remaining_sec = _request_timeout_sec(env, request)
        if remaining_sec <= 0.5:
            result.update(reason="verification_hard_timeout", phase="verification_hard_timeout")
            return result

        recycled_pids: list[int] = []
        if _recycle_worker_terminal_enabled(terminal_path):
            recycled_pids = _stop_exact_terminal(terminal_path)
            if recycled_pids:
                time.sleep(0.5)

        _write_status(
            env,
            "template_terminal_log_prepare",
            job_id=job_id,
            request=request,
            terminal_path=terminal_path,
            terminal_path_source=terminal_path_source,
            template_terminal_lock_path=terminal_lock_path,
            recycled_pids=recycled_pids,
        )
        write_config_ini(terminal_path, login=int(login), password=password, server=server, warm_mode=False)
        patch_terminal_ini(terminal_path, warm_mode=False)
        write_common_login_ini(
            terminal_path,
            login=login,
            password=password,
            server=server,
            autoconnect=True,
            experts_enabled=False,
        )

        log_path = _terminal_log_path(slot_dir)
        log_stat_before = _safe_file_stat(log_path)
        offset = _terminal_log_offset(slot_dir)
        requested_log_timeout_sec = max(
            _TEMPLATE_TERMINAL_LOG_TIMEOUT_FLOOR_SEC,
            float(getattr(env, "verification_terminal_log_timeout_sec", 20.0) or 20.0),
        )
        log_timeout_sec = max(0.5, min(remaining_sec, requested_log_timeout_sec))
        _write_status(
            env,
            "template_terminal_log_spawn",
            job_id=job_id,
            request=request,
            terminal_path=terminal_path,
            terminal_path_source=terminal_path_source,
            terminal_log_path=str(log_path),
            terminal_log_offset=offset,
            terminal_log_size_before=log_stat_before.get("size"),
            terminal_log_mtime_before=log_stat_before.get("mtime"),
            terminal_log_timeout_sec=log_timeout_sec,
        )
        # Verification lanes intentionally write a short-lived credential
        # config for the exact account being checked. The runtime-slot dirty
        # autologin guard must stay enforced for START_BOT, but applying that
        # guard here would make the verification worker reject its own hydrated
        # backend credential before MT5 can read it.
        credential_state = detect_dirty_mt5_credential_state(config_path, runtime_slot=False)
        if credential_state.is_dirty:
            result.update(
                reason="mt5_dirty_credential_state",
                phase="mt5_dirty_credential_state",
                credential_state=credential_state.status,
                credential_state_reason=credential_state.reason,
                elapsed_ms=int((time.monotonic() - started) * 1000),
            )
            _write_status(
                env,
                "template_terminal_log_dirty_credential_state",
                job_id=job_id,
                request=request,
                terminal_path=terminal_path,
                credential_state=credential_state.status,
                credential_state_reason=credential_state.reason,
            )
            return result
        proc: subprocess.Popen[object] | None = None
        try:
            proc = subprocess.Popen(
                [terminal_path, "/portable", f"/config:{config_path}", "/nobanner"],
                cwd=slot_dir,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except Exception as exc:
            result.update(
                reason=f"template_terminal_spawn_failed:{exc}",
                phase="template_terminal_spawn_failed",
                elapsed_ms=int((time.monotonic() - started) * 1000),
            )
            return result

        status, line, elapsed_ms = _wait_for_terminal_login_log(
            slot_dir=slot_dir,
            login=login,
            server=server,
            offset=offset,
            timeout_sec=log_timeout_sec,
        )
        exit_code: int | None = None
        if proc is not None:
            try:
                exit_code = proc.poll()
            except Exception:
                exit_code = None
        log_stat_after = _safe_file_stat(log_path)
        result["terminal_process_pid"] = int(proc.pid) if proc is not None else 0
        result["terminal_process_exit_code"] = exit_code
        result["terminal_log_path"] = str(log_path)
        result["terminal_log_size_before"] = log_stat_before.get("size")
        result["terminal_log_size_after"] = log_stat_after.get("size")
        result["terminal_log_mtime_before"] = log_stat_before.get("mtime")
        result["terminal_log_mtime_after"] = log_stat_after.get("mtime")
        result["terminal_log_elapsed_ms"] = elapsed_ms
        result["terminal_log_line"] = line
        result["elapsed_ms"] = int((time.monotonic() - started) * 1000)
        if status == "authorized":
            result.update(verified=True, reason="ok", phase="verified")
        elif status == "auth_failed":
            result.update(reason="authorization_failed", phase="mt5_login_failed")
        else:
            # Silence is a terminal-lifecycle failure, not proof of a bad
            # password. A stale/manual verify terminal for the same portable
            # folder can make `/config` exit before MT5 writes the requested
            # account log line. Keep this retryable and let Linux avoid telling
            # the user their credential is wrong without a login-specific line.
            result.update(
                reason="verification_terminal_silent",
                phase="verification_terminal_silent",
                failure_inferred_from_silence=True,
            )
        _write_status(
            env,
            str(result.get("phase") or "template_terminal_log_done"),
            job_id=job_id,
            request=request,
            terminal_path=terminal_path,
            verified=bool(result.get("verified")),
            result_reason=str(result.get("reason") or ""),
            terminal_log_elapsed_ms=elapsed_ms,
            terminal_process_pid=result.get("terminal_process_pid"),
            terminal_process_exit_code=result.get("terminal_process_exit_code"),
            terminal_log_path=result.get("terminal_log_path"),
            terminal_log_size_before=result.get("terminal_log_size_before"),
            terminal_log_size_after=result.get("terminal_log_size_after"),
            terminal_log_mtime_before=result.get("terminal_log_mtime_before"),
            terminal_log_mtime_after=result.get("terminal_log_mtime_after"),
            elapsed_ms=result["elapsed_ms"],
        )
        return result
    finally:
        lane_context.__exit__(None, None, None)


class PersistentTemplateMT5Session:
    """Own one Python IPC connection to the always-on template MT5 terminal."""

    def __init__(self, env: RunnerEnv) -> None:
        self.env = env
        self.terminal_path = str(getattr(env, "template_terminal_path", "") or "").strip()
        if not self.terminal_path:
            self.terminal_path = str((Path(env.templates_root).resolve() / "terminal64.exe").resolve())
        self.initialized = False
        self.last_error = ""

    def ensure_initialized(
        self,
        *,
        timeout_sec: float,
        request: dict[str, Any] | None = None,
        job_id: str = "",
        login: str = "",
        password: str = "",
        server: str = "",
    ) -> bool:
        if mt5 is None:
            self.last_error = "mt5_library_unavailable"
            return False
        if self.initialized:
            try:
                terminal = mt5.terminal_info()
                if terminal is not None:
                    return True
            except Exception:
                pass
            self.initialized = False

        timeout_ms = max(1000, int(max(1.0, float(timeout_sec or 1.0)) * 1000))
        _write_status(
            self.env,
            "persistent_mt5_initialize",
            job_id=job_id,
            request=request,
            terminal_path=self.terminal_path,
            timeout_ms=timeout_ms,
        )
        try:
            try:
                mt5.shutdown()
            except Exception:
                pass
            init_kwargs: dict[str, Any] = {
                "path": self.terminal_path,
                "portable": True,
                "timeout": timeout_ms,
            }
            if str(login or "").strip() and str(password or "").strip() and str(server or "").strip():
                init_kwargs.update(
                    {
                        "login": int(login),
                        "password": str(password).strip(),
                        "server": str(server).strip(),
                    }
                )
            started = time.monotonic()
            ok = bool(mt5.initialize(**init_kwargs))
            elapsed_ms = int((time.monotonic() - started) * 1000)
            self.last_error = _stringify_mt5_error(mt5.last_error())
            self.initialized = ok
            _write_status(
                self.env,
                "persistent_mt5_initialize_done" if ok else "persistent_mt5_initialize_failed",
                job_id=job_id,
                request=request,
                terminal_path=self.terminal_path,
                init_mode="direct_credentials" if "login" in init_kwargs else "path_only",
                has_password="password" in init_kwargs,
                elapsed_ms=elapsed_ms,
                mt5_last_error=self.last_error,
            )
            return ok
        except Exception as exc:
            self.last_error = str(exc) or "mt5_initialize_exception"
            self.initialized = False
            _write_status(
                self.env,
                "persistent_mt5_initialize_exception",
                job_id=job_id,
                request=request,
                error=self.last_error,
            )
            return False

    def verify(self, request: dict[str, Any], job_id: str) -> dict[str, Any]:
        started = time.monotonic()
        bundle, account = _request_account(request)
        login = str(account.get("login") or "").strip()
        password = str(account.get("password") or "").strip()
        server = str(account.get("server") or "").strip()
        broker = str(account.get("broker") or bundle.get("broker") or "").strip()
        account_id = str(request.get("account_id") or bundle.get("account_id") or account.get("account_id") or "").strip()
        result = {
            "account_id": account_id,
            "slot_id": _template_slot_id(self.env),
            "runner_id": self.env.node_id,
            "broker": broker,
            "server": server,
            "login": login,
            "verified": False,
            "reason": "",
            "phase": "start_job",
            "terminal_path": self.terminal_path,
            "verification_method": "template_mt5_persistent_worker",
            "template_no_kill": True,
            "worker_model": "one_worker_one_template_terminal",
        }
        if mt5 is None:
            result.update(reason="mt5_library_unavailable", phase="mt5_library_unavailable")
            return result
        if not login or not password or not server:
            result.update(reason="missing_mt5_credentials", phase="missing_mt5_credentials")
            return result

        remaining_sec = _request_timeout_sec(self.env, request)
        if remaining_sec <= 0.5:
            result.update(reason="verification_hard_timeout", phase="verification_hard_timeout")
            return result

        if not self.ensure_initialized(
            timeout_sec=max(1.0, min(remaining_sec, 10.0)),
            request=request,
            job_id=job_id,
            login=login,
            password=password,
            server=server,
        ):
            result.update(
                reason=f"terminal_initialize_failed:{self.last_error}" if self.last_error else "terminal_initialize_failed",
                phase="mt5_initialize_failed",
                mt5_last_error=self.last_error,
                elapsed_ms=int((time.monotonic() - started) * 1000),
            )
            return result

        remaining_sec = _request_timeout_sec(self.env, request)
        login_timeout_ms = max(1000, int(max(1.0, remaining_sec) * 1000))
        _write_status(
            self.env,
            "persistent_mt5_login",
            job_id=job_id,
            request=request,
            login_masked=_mask_login(login),
            server=server,
            login_timeout_ms=login_timeout_ms,
        )
        login_started = time.monotonic()
        try:
            ok_login = bool(mt5.login(int(login), password=password, server=server, timeout=login_timeout_ms))
        except TypeError:
            ok_login = bool(mt5.login(int(login), password=password, server=server))
        except Exception as exc:
            result.update(
                reason=f"mt5_login_exception:{exc}",
                phase="mt5_login_failed",
                error=str(exc),
                elapsed_ms=int((time.monotonic() - started) * 1000),
            )
            return result

        login_elapsed_ms = int((time.monotonic() - login_started) * 1000)
        mt5_last_error = _stringify_mt5_error(mt5.last_error())
        if not ok_login:
            reason = "authorization_failed" if _is_auth_failure_text(mt5_last_error) else "mt5_login_returned_false"
            result.update(
                reason=reason,
                phase="mt5_login_failed",
                mt5_last_error=mt5_last_error,
                login_elapsed_ms=login_elapsed_ms,
                elapsed_ms=int((time.monotonic() - started) * 1000),
            )
            _write_status(
                self.env,
                "persistent_mt5_login_failed",
                job_id=job_id,
                request=request,
                login_masked=_mask_login(login),
                server=server,
                login_elapsed_ms=login_elapsed_ms,
                mt5_last_error=mt5_last_error,
                reason=reason,
            )
            return result

        _write_status(
            self.env,
            "persistent_account_info",
            job_id=job_id,
            request=request,
            login_masked=_mask_login(login),
            server=server,
            login_elapsed_ms=login_elapsed_ms,
        )
        try:
            account_info = mt5.account_info()
        except Exception as exc:
            result.update(
                reason=f"account_info_exception:{exc}",
                phase="account_info_failed",
                error=str(exc),
                login_elapsed_ms=login_elapsed_ms,
                elapsed_ms=int((time.monotonic() - started) * 1000),
            )
            return result
        try:
            terminal_info = mt5.terminal_info()
        except Exception:
            terminal_info = None

        if account_info is None:
            result.update(
                reason="account_info_none",
                phase="account_info_none",
                mt5_last_error=_stringify_mt5_error(mt5.last_error()),
                login_elapsed_ms=login_elapsed_ms,
                elapsed_ms=int((time.monotonic() - started) * 1000),
            )
            return result

        current_login = int(getattr(account_info, "login", 0) or 0)
        if current_login != int(login):
            result.update(
                reason="verify_login_mismatch",
                phase="verify_login_failed",
                account_login=current_login,
                login_elapsed_ms=login_elapsed_ms,
                elapsed_ms=int((time.monotonic() - started) * 1000),
            )
            return result

        current_server = str(getattr(account_info, "server", "") or "")
        expected_server = _norm_server(server)
        actual_server = _norm_server(current_server)
        if expected_server and actual_server and expected_server not in actual_server and actual_server not in expected_server:
            result.update(
                reason="verify_server_mismatch",
                phase="verify_login_failed",
                account_server=current_server,
                login_elapsed_ms=login_elapsed_ms,
                elapsed_ms=int((time.monotonic() - started) * 1000),
            )
            return result

        result.update(
            verified=True,
            reason="ok",
            phase="verified",
            account_login=current_login,
            account_server=current_server,
            login_elapsed_ms=login_elapsed_ms,
            elapsed_ms=int((time.monotonic() - started) * 1000),
        )
        try:
            result["account_info"] = account_info._asdict()
        except Exception:
            result["account_info"] = {}
        if terminal_info is not None:
            try:
                result["terminal_info"] = terminal_info._asdict()
            except Exception:
                result["terminal_info"] = {}
        _write_status(
            self.env,
            "persistent_verified",
            job_id=job_id,
            request=request,
            login_masked=_mask_login(login),
            server=server,
            login_elapsed_ms=login_elapsed_ms,
            elapsed_ms=result["elapsed_ms"],
        )
        return result


def _process_request_direct(env: RunnerEnv, job_id: str) -> bool:
    started_at = time.monotonic()
    request = load_verification_request(env, job_id)
    if not request:
        write_verification_response(
            env,
            job_id,
            accepted=False,
            result={},
            error="template_verification_request_missing",
            current_session_id=_current_process_session_id(),
            target_session_id=None,
        )
        _write_status(env, "request_missing", job_id=job_id)
        return True
    if not _is_template_request(env, request):
        return False

    current_session_id = _current_process_session_id()
    target_session_id = request.get("target_session_id")
    try:
        target_session_id = int(target_session_id) if target_session_id is not None else None
    except Exception:
        target_session_id = None
    if target_session_id is not None and not _session_is_allowed(current_session_id, target_session_id):
        write_verification_response(
            env,
            job_id,
            accepted=False,
            result={},
            error="template_verification_session_mismatch",
            current_session_id=current_session_id,
            target_session_id=target_session_id,
        )
        clear_verification_request(env, job_id)
        _write_status(
            env,
            "session_mismatch",
            job_id=job_id,
            request=request,
            target_session_id=target_session_id,
        )
        return True

    bundle = dict(request.get("bundle") or {})
    if not bundle:
        result = _failed_result(request, env, "verification_bundle_missing")
    elif _terminal_log_template_enabled():
        _write_status(env, "template_terminal_log_start", job_id=job_id, request=request)
        try:
            result = _verify_template_with_terminal_log(env, request, job_id)
        except Exception as exc:
            log.exception("template terminal log verification failed job_id=%s", job_id)
            result = _failed_result(request, env, str(exc) or "template_terminal_log_failed")
    else:
        _write_status(env, "verifier_start", job_id=job_id, request=request)
        try:
            verifier = AccountVerifier(env, execution_adapter=None, slot_manager=None, interactive_consumer=True)
            result = dict(verifier.verify(bundle))
            result.setdefault("slot_id", _template_slot_id(env))
            result.setdefault("verification_method", "template_mt5_api_no_kill")
            result.setdefault("template_no_kill", True)
        except Exception as exc:
            log.exception("template verification failed job_id=%s", job_id)
            result = _failed_result(request, env, str(exc) or "template_verification_failed")

    write_verification_response(
        env,
        job_id,
        accepted=True,
        result=result,
        error="",
        current_session_id=current_session_id,
        target_session_id=target_session_id,
    )
    clear_verification_request(env, job_id)
    _write_status(
        env,
        "response_written",
        job_id=job_id,
        request=request,
        verified=bool(result.get("verified")),
        result_phase=str(result.get("phase") or ""),
        result_reason=str(result.get("reason") or ""),
        elapsed_ms=int((time.monotonic() - started_at) * 1000),
    )
    return True


def _process_request(env: RunnerEnv, job_id: str, session: PersistentTemplateMT5Session | None = None) -> bool:
    started_at = time.monotonic()
    request = load_verification_request(env, job_id)
    if not request or not _is_template_request(env, request):
        return _process_request_direct(env, job_id)

    request_terminal_path, request_terminal_path_source = _template_terminal_path_for_request(env, request)
    session_terminal_path = str(getattr(session, "terminal_path", "") or "").strip() if session is not None else ""
    use_persistent_session = bool(
        session is not None
        and (
            not request_terminal_path
            or not session_terminal_path
            or str(Path(request_terminal_path).resolve()).lower() == str(Path(session_terminal_path).resolve()).lower()
        )
    )
    if session is not None and not use_persistent_session:
        _write_status(
            env,
            "persistent_session_skipped_terminal_mismatch",
            job_id=job_id,
            request=request,
            request_terminal_path=request_terminal_path,
            request_terminal_path_source=request_terminal_path_source,
            session_terminal_path=session_terminal_path,
        )

    if use_persistent_session and str(os.getenv("RUNNER_TEMPLATE_VERIFICATION_CHILD_PER_JOB") or "").strip().lower() not in {
        "1",
        "true",
        "yes",
        "on",
    }:
        current_session_id = _current_process_session_id()
        target_session_id = request.get("target_session_id")
        try:
            target_session_id = int(target_session_id) if target_session_id is not None else None
        except Exception:
            target_session_id = None
        if target_session_id is not None and not _session_is_allowed(current_session_id, target_session_id):
            write_verification_response(
                env,
                job_id,
                accepted=False,
                result={},
                error="template_verification_session_mismatch",
                current_session_id=current_session_id,
                target_session_id=target_session_id,
            )
            clear_verification_request(env, job_id)
            _write_status(env, "session_mismatch", job_id=job_id, request=request, target_session_id=target_session_id)
            return True

        bundle = dict(request.get("bundle") or {})
        if not bundle:
            result = _failed_result(request, env, "verification_bundle_missing")
        else:
            _write_status(env, "persistent_verifier_start", job_id=job_id, request=request)
            try:
                result = dict(session.verify(request, job_id))
            except Exception as exc:
                log.exception("persistent template verification failed job_id=%s", job_id)
                result = _failed_result(request, env, str(exc) or "template_verification_failed")

        write_verification_response(
            env,
            job_id,
            accepted=True,
            result=result,
            error="",
            current_session_id=current_session_id,
            target_session_id=target_session_id,
        )
        clear_verification_request(env, job_id)
        _write_status(
            env,
            "persistent_response_written",
            job_id=job_id,
            request=request,
            verified=bool(result.get("verified")),
            result_phase=str(result.get("phase") or ""),
            result_reason=str(result.get("reason") or ""),
            elapsed_ms=int((time.monotonic() - started_at) * 1000),
        )
        return True

    timeout_sec = _request_timeout_sec(env, request)
    log_path = (env.logs_dir / "template_verification_worker.log").resolve()
    log_path.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        sys.executable,
        "-m",
        "runner.app.template_verification_worker",
        "--job-id",
        str(job_id),
        "--child",
    ]
    with log_path.open("ab") as stream:
        proc = subprocess.Popen(cmd, cwd=str(Path(__file__).resolve().parents[2]), stdout=stream, stderr=stream)
    update_verification_request(
        env,
        job_id,
        {
            "worker_pid": int(proc.pid),
            "worker_started_at": time.time(),
            "worker_deadline_at": time.time() + timeout_sec,
            "worker_status": "running",
            "template_worker_child": True,
        },
    )
    _write_status(
        env,
        "child_started",
        job_id=job_id,
        request=request,
        child_pid=int(proc.pid),
        timeout_sec=timeout_sec,
    )
    try:
        proc.wait(timeout=timeout_sec)
    except subprocess.TimeoutExpired:
        child_pid = int(proc.pid)
        _terminate_python_child(child_pid)
        removed_locks = _clear_template_locks_owned_by_pid(env, child_pid)
        result = _failed_result(request, env, "template_verification_worker_timeout")
        result["elapsed_ms"] = int((time.monotonic() - started_at) * 1000)
        result["timeout_sec"] = timeout_sec
        result["template_locks_removed"] = removed_locks
        write_verification_response(
            env,
            job_id,
            accepted=True,
            result=result,
            error="",
            current_session_id=_current_process_session_id(),
            target_session_id=request.get("target_session_id"),
        )
        clear_verification_request(env, job_id)
        _write_status(
            env,
            "child_timeout",
            job_id=job_id,
            request=request,
            child_pid=child_pid,
            timeout_sec=timeout_sec,
            template_locks_removed=removed_locks,
            elapsed_ms=result["elapsed_ms"],
        )
        return True

    if load_verification_response(env, job_id):
        _write_status(
            env,
            "child_response_ready",
            job_id=job_id,
            request=request,
            child_pid=int(proc.pid),
            exit_code=int(proc.returncode or 0),
            elapsed_ms=int((time.monotonic() - started_at) * 1000),
        )
        return True

    result = _failed_result(request, env, f"template_verification_worker_child_exit:{int(proc.returncode or 0)}")
    result["elapsed_ms"] = int((time.monotonic() - started_at) * 1000)
    write_verification_response(
        env,
        job_id,
        accepted=True,
        result=result,
        error="",
        current_session_id=_current_process_session_id(),
        target_session_id=request.get("target_session_id"),
    )
    clear_verification_request(env, job_id)
    _write_status(
        env,
        "child_no_response",
        job_id=job_id,
        request=request,
        child_pid=int(proc.pid),
        exit_code=int(proc.returncode or 0),
        elapsed_ms=result["elapsed_ms"],
    )
    return True


def _pending_template_job_ids(env: RunnerEnv) -> list[str]:
    pending = list_pending_verification_requests(env)
    rows = [
        (str(job_id), dict(request or {}))
        for job_id, request in pending.items()
        if _is_template_request(env, dict(request or {}))
    ]
    rows.sort(key=lambda item: (float(item[1].get("requested_at") or 0.0), item[0]))
    return [job_id for job_id, _request in rows]


def main() -> int:
    args = _parse_args()
    load_env()
    _force_template_worker_env()
    ensure_required_env()
    env = RunnerEnv()
    _setup_logging(env)
    poll_sec = max(0.05, float(args.poll_sec or 0.1))
    idle_exit_sec = max(0.0, float(args.idle_exit_sec or 0.0))
    _write_status(
        env,
        "child_started" if args.child else "worker_started",
        terminal_path=str(getattr(env, "template_terminal_path", "") or ""),
        poll_sec=poll_sec,
        idle_exit_sec=idle_exit_sec,
    )

    if args.child:
        if not args.job_id:
            _write_status(env, "child_job_id_missing")
            return 2
        processed = _process_request_direct(env, str(args.job_id))
        return 0 if processed else 3

    with _single_worker_lock(env):
        session = PersistentTemplateMT5Session(env) if _persistent_session_enabled() else None
        if session is not None:
            session.ensure_initialized(timeout_sec=60.0)
        idle_since = time.monotonic()
        if args.job_id:
            processed = _process_request(env, str(args.job_id), session)
            return 0 if processed else 3
        while True:
            job_ids = _pending_template_job_ids(env)
            if job_ids:
                idle_since = time.monotonic()
                for job_id in job_ids:
                    _process_request(env, job_id, session)
                if args.once:
                    return 0
                continue
            if args.once:
                _write_status(env, "idle_once_exit")
                return 0
            if idle_exit_sec > 0.0 and (time.monotonic() - idle_since) >= idle_exit_sec:
                _write_status(env, "idle_timeout_exit", idle_exit_sec=idle_exit_sec)
                return 0
            time.sleep(poll_sec)


if __name__ == "__main__":
    raise SystemExit(main())
