"""Detached system watchdog for the Windows runner node.

This watchdog is intended to be supervised by NSSM. It deliberately does not
own MT5 slot terminals. It does own the repo-local node_control lifecycle so a
service restart cannot leave an old runner process handling new work with stale code.
"""

from __future__ import annotations

import logging
import os
import http.client
import json
import signal
import socket
import subprocess
import sys
import time
import ctypes
from pathlib import Path
from typing import Iterable

import psutil


REPO_ROOT = Path(__file__).resolve().parents[1]
LOG_DIR = REPO_ROOT / "logs"
NODE_MODULE = "runner.services.node_control"
WARM_GUARD_MODULE = "runner.app.warm_slot_guard"
WARM_GUARD_TASK_NAME = "CntxWarmSlotGuard"
CODE_RELOAD_DIR = REPO_ROOT / "runner" / "app" / "storage" / "code_reload"
CODE_RELOAD_REQUEST_NAME = "runner_code_reload.request.json"
CODE_RELOAD_STATE_NAME = "runner_code_reload.state.json"

_running = True


def _load_env() -> None:
    try:
        from dotenv import load_dotenv

        load_dotenv(dotenv_path=REPO_ROOT / ".env")
    except Exception:
        return


def _env_int(name: str, default: int) -> int:
    try:
        return int(str(os.getenv(name, default)).strip())
    except Exception:
        return default


def _env_float(name: str, default: float) -> float:
    try:
        return float(str(os.getenv(name, default)).strip())
    except Exception:
        return default


def _env_bool(name: str, default: bool) -> bool:
    value = str(os.getenv(name, "1" if default else "0")).strip().lower()
    if value in {"1", "true", "yes", "on"}:
        return True
    if value in {"0", "false", "no", "off"}:
        return False
    return default


def _resolve_repo_path(raw: str, default: Path) -> Path:
    text = str(raw or "").strip()
    path = Path(text) if text else default
    if not path.is_absolute():
        path = REPO_ROOT / path
    return path.resolve()


def _read_json_file(path: Path) -> dict:
    try:
        payload = json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return {}
    except Exception:
        return {}
    return dict(payload) if isinstance(payload, dict) else {}


def _write_json_file(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8")
    os.replace(str(tmp), str(path))


def _python_exe() -> str:
    candidates = [
        os.getenv("RUNNER_NODE_PYTHON", "").strip(),
        str(REPO_ROOT / ".venv" / "Scripts" / "python.exe"),
        sys.executable,
    ]
    for candidate in candidates:
        if not candidate:
            continue
        path = Path(candidate)
        if not path.is_absolute():
            path = REPO_ROOT / path
        if path.is_file():
            return str(path.resolve())
    return sys.executable


def _profile() -> str:
    value = str(os.getenv("RUNNER_PROFILE_CLASS", "normal")).strip().lower()
    return value if value in {"light", "normal", "heavy"} else "normal"


def _api_port() -> int:
    return _env_int("RUNNER_API_PORT", 8811)


def _bridge_port() -> int:
    return _env_int("RUNNER_BRIDGE_PORT", 18811)


def _code_reload_enabled() -> bool:
    return _env_bool("RUNNER_CODE_RELOAD_ENABLED", True)


def _code_reload_request_path() -> Path:
    return _resolve_repo_path(
        os.getenv("RUNNER_CODE_RELOAD_REQUEST_PATH", "").strip(),
        CODE_RELOAD_DIR / CODE_RELOAD_REQUEST_NAME,
    )


def _code_reload_state_path() -> Path:
    return _resolve_repo_path(
        os.getenv("RUNNER_CODE_RELOAD_STATE_PATH", "").strip(),
        CODE_RELOAD_DIR / CODE_RELOAD_STATE_NAME,
    )


def _reload_request_identity(path: Path, payload: dict, stat_result: os.stat_result) -> str:
    request_id = str(payload.get("request_id") or payload.get("reload_id") or "").strip()
    if request_id:
        return request_id
    return f"mtime_ns:{int(stat_result.st_mtime_ns)}:size:{int(stat_result.st_size)}"


def _reload_request_snapshot(path: Path) -> dict | None:
    try:
        stat_result = path.stat()
    except FileNotFoundError:
        return None
    except OSError:
        return None
    payload = _read_json_file(path)
    if not payload:
        payload = {}
    if str(payload.get("enabled", "true")).strip().lower() in {"0", "false", "no", "off"}:
        return None
    identity = _reload_request_identity(path, payload, stat_result)
    return {
        "request_id": identity,
        "mtime_ns": int(stat_result.st_mtime_ns),
        "size": int(stat_result.st_size),
        "payload": payload,
        "path": str(path),
    }


def _reload_request_ready(
    *,
    log: logging.Logger,
    pending: dict | None,
    processed_request_id: str,
) -> tuple[dict | None, dict | None]:
    if not _code_reload_enabled():
        return None, None
    path = _code_reload_request_path()
    snapshot = _reload_request_snapshot(path)
    if snapshot is None:
        return None, None
    request_id = str(snapshot.get("request_id") or "")
    if request_id and request_id == processed_request_id:
        return None, None

    now = time.monotonic()
    debounce_sec = max(0.0, _env_float("RUNNER_CODE_RELOAD_DEBOUNCE_SEC", 5.0))
    if not pending or pending.get("request_id") != request_id or pending.get("mtime_ns") != snapshot.get("mtime_ns"):
        snapshot["first_seen_monotonic"] = now
        log.info(
            "code reload request observed",
            extra={
                "request_id": request_id,
                "request_path": str(path),
                "debounce_sec": debounce_sec,
                "reason": str(snapshot.get("payload", {}).get("reason") or "code_reload_requested"),
            },
        )
        return snapshot, None

    pending["payload"] = snapshot.get("payload") or {}
    pending["mtime_ns"] = snapshot.get("mtime_ns")
    pending["size"] = snapshot.get("size")
    first_seen = float(pending.get("first_seen_monotonic") or now)
    if now - first_seen < debounce_sec:
        return pending, None
    return None, pending


def _record_code_reload_processed(request: dict, *, ok: bool, error: str = "") -> None:
    payload = dict(request.get("payload") or {})
    state = {
        "last_request_id": str(request.get("request_id") or ""),
        "last_request_path": str(request.get("path") or ""),
        "last_reason": str(payload.get("reason") or "code_reload_requested"),
        "last_ok": bool(ok),
        "last_error": str(error or ""),
        "last_processed_at": time.time(),
        "last_pid": os.getpid(),
    }
    _write_json_file(_code_reload_state_path(), state)


def _node_control_args() -> list[str]:
    return [
        "-m",
        NODE_MODULE,
        "--runner-profile",
        _profile(),
        "--api-port",
        str(_api_port()),
        "--bridge-port",
        str(_bridge_port()),
    ]


def _warm_guard_args() -> list[str]:
    return ["-m", WARM_GUARD_MODULE]


def _warm_guard_python_exe() -> str:
    python_exe = Path(_python_exe())
    pythonw_exe = python_exe.with_name("pythonw.exe")
    if os.name == "nt" and pythonw_exe.exists():
        return str(pythonw_exe)
    return str(python_exe)


def _build_logger() -> logging.Logger:
    """Bootstrap structured JSON logging for the watchdog.

    The watchdog runs under NSSM. ``bootstrap_logging`` writes JSON to
    ``logs/system_watchdog.log`` with daily+size rotation, captures stray
    ``print()`` output, and routes ERROR records into ``central_errors.log``.
    """
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    from runner.app.shared.logger import bootstrap_logging

    return bootstrap_logging(component="system_watchdog", log_dir=LOG_DIR)


def _process_cmdline(proc: psutil.Process) -> str:
    try:
        return " ".join(proc.cmdline())
    except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
        return ""


def _process_cwd(proc: psutil.Process) -> str:
    try:
        return str(Path(proc.cwd()).resolve()).casefold()
    except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess, OSError):
        return ""


def _process_session_id(pid: int) -> int | None:
    if os.name != "nt":
        return None
    session_id = ctypes.c_uint()
    ok = ctypes.windll.kernel32.ProcessIdToSessionId(int(pid), ctypes.byref(session_id))
    return int(session_id.value) if ok else None


def _module_processes(module: str) -> list[psutil.Process]:
    repo = str(REPO_ROOT.resolve()).casefold()
    found: list[psutil.Process] = []
    for proc in psutil.process_iter(["pid", "name"]):
        try:
            name = str(proc.info.get("name") or "").casefold()
            if "python" not in name:
                continue
            cmdline = _process_cmdline(proc)
            if module not in cmdline:
                continue
            cwd = _process_cwd(proc)
            if cwd and cwd != repo:
                continue
            found.append(proc)
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
            continue
    return found


def _node_control_processes() -> list[psutil.Process]:
    return _module_processes(NODE_MODULE)


def _warm_guard_processes() -> list[psutil.Process]:
    return [proc for proc in _module_processes(WARM_GUARD_MODULE) if int(_process_session_id(proc.pid) or 0) > 0]


def _port_open(port: int, host: str = "127.0.0.1", timeout_sec: float = 1.0) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout_sec):
            return True
    except OSError:
        return False


def _api_healthy(port: int, host: str = "127.0.0.1", timeout_sec: float = 8.0) -> bool:
    try:
        conn = http.client.HTTPConnection(host, port, timeout=timeout_sec)
        conn.request("GET", "/metrics")
        response = conn.getresponse()
        response.read(1024)
        conn.close()
        return response.status == 200
    except Exception:
        return False


def _ports_healthy() -> bool:
    return _api_healthy(_api_port()) and _port_open(_bridge_port())


def _ps_quote(value: str | Path) -> str:
    return "'" + str(value).replace("'", "''") + "'"


def _ps_array(values: Iterable[str]) -> str:
    return "@(" + ",".join(_ps_quote(value) for value in values) + ")"


def _start_node_control_detached(log: logging.Logger) -> bool:
    """Launch node_control as a fully-detached process.

    ``stdout`` and ``stderr`` are bound to ``DEVNULL``: node_control bootstraps
    its own JSON logger to ``logs/node_control.log`` (see
    docs/LOGGING_CONVENTION.md §7). Inherited file handles caused the previous
    22MB null-padded ``node_control.detached.err.log`` because the parent's
    ``with`` block closes the handle while the child still holds a duplicated
    fd, leaving sparse writes.
    """
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    args = _node_control_args()
    creationflags = 0
    if os.name == "nt":
        creationflags = subprocess.CREATE_NO_WINDOW | subprocess.DETACHED_PROCESS
    try:
        process = subprocess.Popen(
            [_python_exe(), *args],
            cwd=str(REPO_ROOT),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            env=os.environ.copy(),
            creationflags=creationflags,
        )
    except Exception:
        log.exception("start node_control failed")
        return False
    log.info(
        "started detached node_control",
        extra={
            "child_pid": process.pid,
            "python": _python_exe(),
            "cmd_args": args,
        },
    )
    return True


def _start_warm_guard_detached(log: logging.Logger) -> bool:
    if os.name != "nt":
        log.warning("interactive warm_slot_guard task is Windows-only")
        return False
    user = (
        os.getenv("RUNNER_INTERACTIVE_TASK_USER", "").strip()
        or os.getenv("CNTX_INTERACTIVE_TASK_USER", "").strip()
        or "Administrator"
    )
    ps = (
        "$ErrorActionPreference='Stop';"
        f"$action=New-ScheduledTaskAction -Execute {_ps_quote(_warm_guard_python_exe())} "
        f"-Argument {_ps_quote(' '.join(_warm_guard_args()))} -WorkingDirectory {_ps_quote(REPO_ROOT)};"
        f"$principal=New-ScheduledTaskPrincipal -UserId {_ps_quote(user)} -LogonType Interactive -RunLevel Highest;"
        "$settings=New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew "
        "-ExecutionTimeLimit (New-TimeSpan -Seconds 0) "
        "-RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) -StartWhenAvailable;"
        f"Register-ScheduledTask -TaskName {_ps_quote(WARM_GUARD_TASK_NAME)} -Action $action -Principal $principal -Settings $settings -Force | Out-Null;"
        f"Start-ScheduledTask -TaskName {_ps_quote(WARM_GUARD_TASK_NAME)};"
    )
    try:
        subprocess.run(["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps], check=True)
    except Exception:
        log.exception("start interactive warm_slot_guard task failed", extra={"task_name": WARM_GUARD_TASK_NAME})
        return False
    log.info("started interactive warm_slot_guard task", extra={"task_name": WARM_GUARD_TASK_NAME, "user": user, "python": _warm_guard_python_exe()})
    return True


def _terminate_node_control_only(procs: list[psutil.Process], log: logging.Logger, reason: str) -> None:
    for proc in procs:
        try:
            log.warning("terminating node_control", extra={"pid": proc.pid, "reason": reason})
            proc.terminate()
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
    _, alive = psutil.wait_procs(procs, timeout=10)
    for proc in alive:
        try:
            log.error("killing stubborn node_control", extra={"pid": proc.pid, "reason": reason})
            proc.kill()
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue


def _cleanup_node_control_for_watchdog_lifecycle(log: logging.Logger, reason: str) -> None:
    # Product runner restart hygiene:
    # node_control is started detached so NSSM can restart this watchdog without
    # touching visible MT5 slot/template terminals. The trade-off is that an old
    # node_control may survive a service restart and keep running old code against
    # new Redis traffic. Kill only repo-local node_control processes here; never
    # walk child trees or kill terminal64.exe from this watchdog.
    procs = _node_control_processes()
    if not procs:
        return
    log.warning(
        "cleaning repo-local node_control processes",
        extra={"pids": [proc.pid for proc in procs], "reason": reason},
    )
    _terminate_node_control_only(procs, log, reason)


def _handle_signal(signum, frame) -> None:
    global _running
    _running = False


def main() -> int:
    _load_env()
    log = _build_logger()
    signal.signal(signal.SIGINT, _handle_signal)
    signal.signal(signal.SIGTERM, _handle_signal)
    if hasattr(signal, "SIGBREAK"):
        signal.signal(signal.SIGBREAK, _handle_signal)

    loop_sec = max(1.0, _env_float("SYSTEM_WATCHDOG_LOOP_SEC", 5.0))
    start_cooldown_sec = max(loop_sec, _env_float("SYSTEM_WATCHDOG_START_COOLDOWN_SEC", 15.0))
    health_grace_sec = max(loop_sec, _env_float("SYSTEM_WATCHDOG_HEALTH_GRACE_SEC", 180.0))
    unhealthy_limit = max(1, _env_int("SYSTEM_WATCHDOG_UNHEALTHY_LIMIT", 12))
    last_start_ts = 0.0
    last_warm_guard_start_ts = 0.0
    unhealthy_count = 0
    health_grace_logged = False
    reload_state = _read_json_file(_code_reload_state_path())
    processed_reload_request_id = str(reload_state.get("last_request_id") or "").strip()
    pending_reload_request: dict | None = None
    last_reload_ts = 0.0
    warm_guard_enabled = _env_bool("INTERACTIVE_MT5_HANDOFF_ENABLED", True) and _env_bool(
        "SYSTEM_WATCHDOG_WARM_SLOT_GUARD_ENABLED",
        True,
    )

    log.info(
        "system_watchdog started",
        extra={
            "repo": str(REPO_ROOT),
            "node_module": NODE_MODULE,
            "api_port": _api_port(),
            "bridge_port": _bridge_port(),
            "profile": _profile(),
            "health_grace_sec": health_grace_sec,
            "unhealthy_limit": unhealthy_limit,
            "warm_guard_enabled": warm_guard_enabled,
            "code_reload_enabled": _code_reload_enabled(),
            "code_reload_request_path": str(_code_reload_request_path()),
        },
    )
    log.info(
        "NSSM may stop this watchdog; MT5 slot/template terminals are left untouched by watchdog lifecycle cleanup",
    )
    _cleanup_node_control_for_watchdog_lifecycle(log, "watchdog_start_cleanup")

    while _running:
        try:
            procs = _node_control_processes()
            pending_reload_request, ready_reload_request = _reload_request_ready(
                log=log,
                pending=pending_reload_request,
                processed_request_id=processed_reload_request_id,
            )
            if ready_reload_request is not None:
                now = time.monotonic()
                reload_cooldown_sec = max(
                    loop_sec,
                    _env_float("RUNNER_CODE_RELOAD_COOLDOWN_SEC", 30.0),
                )
                if last_reload_ts and now - last_reload_ts < reload_cooldown_sec:
                    ready_reload_request["first_seen_monotonic"] = now
                    pending_reload_request = ready_reload_request
                    log.info(
                        "code reload request waiting for cooldown",
                        extra={
                            "request_id": str(ready_reload_request.get("request_id") or ""),
                            "cooldown_remaining_sec": round(reload_cooldown_sec - (now - last_reload_ts), 1),
                        },
                    )
                else:
                    request_payload = dict(ready_reload_request.get("payload") or {})
                    reason = str(request_payload.get("reason") or "code_reload_requested").strip()
                    drain_grace_sec = max(
                        0.0,
                        float(request_payload.get("drain_grace_sec") or _env_float("RUNNER_CODE_RELOAD_DRAIN_GRACE_SEC", 3.0)),
                    )
                    log.warning(
                        "code reload request accepted; restarting node_control only",
                        extra={
                            "request_id": str(ready_reload_request.get("request_id") or ""),
                            "reason": reason,
                            "pids": [proc.pid for proc in procs],
                            "drain_grace_sec": drain_grace_sec,
                            "note": "MT5 slot terminals are left untouched",
                        },
                    )
                    if drain_grace_sec > 0:
                        time.sleep(min(drain_grace_sec, 300.0))
                    try:
                        refreshed_procs = _node_control_processes()
                        if refreshed_procs:
                            _terminate_node_control_only(refreshed_procs, log, reason or "code_reload_requested")
                        _record_code_reload_processed(ready_reload_request, ok=True)
                        processed_reload_request_id = str(ready_reload_request.get("request_id") or "").strip()
                        last_reload_ts = time.monotonic()
                        last_start_ts = 0.0
                        unhealthy_count = 0
                        health_grace_logged = False
                    except Exception as exc:
                        _record_code_reload_processed(ready_reload_request, ok=False, error=str(exc))
                        log.exception(
                            "code reload request failed",
                            extra={"request_id": str(ready_reload_request.get("request_id") or "")},
                        )
                    time.sleep(loop_sec)
                    continue

            ports_ok = _ports_healthy()
            if procs and ports_ok:
                if warm_guard_enabled and not _warm_guard_processes():
                    now = time.monotonic()
                    if now - last_warm_guard_start_ts >= start_cooldown_sec:
                        last_warm_guard_start_ts = now
                        _start_warm_guard_detached(log)
                if unhealthy_count > 0:
                    log.info(
                        "node_control recovered",
                        extra={
                            "pids": [proc.pid for proc in procs],
                            "previous_failure_count": unhealthy_count,
                        },
                    )
                unhealthy_count = 0
                health_grace_logged = False
                time.sleep(loop_sec)
                continue

            if procs and not ports_ok:
                now = time.monotonic()
                if last_start_ts and now - last_start_ts < health_grace_sec:
                    unhealthy_count = 0
                    if not health_grace_logged:
                        log.info(
                            "node_control health grace active",
                            extra={
                                "pids": [proc.pid for proc in procs],
                                "grace_remaining_sec": round(health_grace_sec - (now - last_start_ts), 1),
                            },
                        )
                        health_grace_logged = True
                    time.sleep(loop_sec)
                    continue
                unhealthy_count += 1
                # Only log on the first observation of unhealth, on the limit
                # crossing (escalation point), and once per minute thereafter.
                # Otherwise a stuck node would emit a warning every loop tick.
                should_log = (
                    unhealthy_count == 1
                    or unhealthy_count == unhealthy_limit
                    or (unhealthy_count % max(1, int(60.0 / loop_sec)) == 0)
                )
                if should_log:
                    log.warning(
                        "node_control unhealthy",
                        extra={
                            "pids": [proc.pid for proc in procs],
                            "api_port": _api_port(),
                            "bridge_port": _bridge_port(),
                            "failure_count": unhealthy_count,
                            "unhealthy_limit": unhealthy_limit,
                        },
                    )
                if unhealthy_count >= unhealthy_limit:
                    _terminate_node_control_only(procs, log, "health_ports_unavailable")
                    unhealthy_count = 0
                time.sleep(loop_sec)
                continue

            unhealthy_count = 0
            now = time.monotonic()
            if now - last_start_ts >= start_cooldown_sec:
                last_start_ts = now
                health_grace_logged = False
                _start_node_control_detached(log)
            else:
                log.info("node_control absent; waiting for cooldown before restart")
        except Exception:
            log.exception("watchdog loop error")
        time.sleep(loop_sec)

    _cleanup_node_control_for_watchdog_lifecycle(log, "watchdog_shutdown_cleanup")
    log.info("stopping system_watchdog; MT5 slot/template terminals were left untouched")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
