"""Detached system watchdog for the Windows runner node.

This watchdog is intended to be supervised by NSSM. It deliberately does not
own MT5 slot terminals. It does own the repo-local node_control lifecycle so a
service restart cannot leave an old runner process handling new work with stale code.
"""

from __future__ import annotations

import logging
import os
import http.client
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import Iterable

import psutil


REPO_ROOT = Path(__file__).resolve().parents[1]
LOG_DIR = REPO_ROOT / "logs"
NODE_MODULE = "runner.services.node_control"
INTERACTIVE_GUARD_MODULE = "runner.app.interactive_verification_guard"
INTERACTIVE_GUARD_TASK_DEFAULT = "CntxInteractiveVerificationGuard"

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
    value = os.getenv(name)
    if value is None:
        return default
    return str(value).strip().lower() in {"1", "true", "yes", "on"}


def _python_exe() -> str:
    candidates = [
        os.getenv("RUNNER_NODE_PYTHON", "").strip(),
        str(REPO_ROOT / ".venv" / "Scripts" / "python.exe"),
        sys.executable,
    ]
    for candidate in candidates:
        if candidate and Path(candidate).is_file():
            return str(Path(candidate).resolve())
    return sys.executable


def _profile() -> str:
    value = str(os.getenv("RUNNER_PROFILE_CLASS", "normal")).strip().lower()
    return value if value in {"light", "normal", "heavy"} else "normal"


def _api_port() -> int:
    return _env_int("RUNNER_API_PORT", 8811)


def _bridge_port() -> int:
    return _env_int("RUNNER_BRIDGE_PORT", 18811)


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


def _node_control_processes() -> list[psutil.Process]:
    repo = str(REPO_ROOT.resolve()).casefold()
    found: list[psutil.Process] = []
    for proc in psutil.process_iter(["pid", "name"]):
        try:
            name = str(proc.info.get("name") or "").casefold()
            if "python" not in name:
                continue
            cmdline = _process_cmdline(proc)
            if NODE_MODULE not in cmdline:
                continue
            cwd = _process_cwd(proc)
            if cwd and cwd != repo:
                continue
            found.append(proc)
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
            continue
    return found


def _interactive_guard_processes() -> list[psutil.Process]:
    repo = str(REPO_ROOT.resolve()).casefold()
    found: list[psutil.Process] = []
    for proc in psutil.process_iter(["pid", "name"]):
        try:
            name = str(proc.info.get("name") or "").casefold()
            if "python" not in name:
                continue
            cmdline = _process_cmdline(proc)
            if INTERACTIVE_GUARD_MODULE not in cmdline:
                continue
            cwd = _process_cwd(proc)
            if cwd and cwd != repo:
                continue
            found.append(proc)
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
            continue
    return found


def _interactive_guard_task_name() -> str:
    return (
        str(os.getenv("SYSTEM_WATCHDOG_INTERACTIVE_GUARD_TASK") or "").strip()
        or str(os.getenv("CNTX_INTERACTIVE_GUARD_TASK") or "").strip()
        or INTERACTIVE_GUARD_TASK_DEFAULT
    )


def _interactive_guard_required() -> bool:
    return (
        _env_bool("INTERACTIVE_MT5_HANDOFF_ENABLED", False)
        or _env_bool("RUNNER_INTERACTIVE_VERIFICATION_HANDOFF_ENABLED", False)
    )


def _ensure_interactive_guard_running(
    log: logging.Logger,
    *,
    last_start_ts: float,
    cooldown_sec: float,
) -> float:
    # Product interactive-session hygiene:
    # START_BOT is queued to session 1 when MT5 must be visible. If this guard is
    # not running, queued handoff requests expire and no worker/MT5 process is
    # spawned. Start only the scheduled task; do not spawn workers directly here.
    if os.name != "nt" or not _interactive_guard_required():
        return last_start_ts
    if _interactive_guard_processes():
        return last_start_ts

    now = time.monotonic()
    if last_start_ts and now - last_start_ts < cooldown_sec:
        return last_start_ts

    task_name = _interactive_guard_task_name()
    log.warning("interactive guard absent; requesting scheduled task start", extra={"task": task_name})
    try:
        completed = subprocess.run(
            ["schtasks", "/Run", "/TN", task_name],
            cwd=str(REPO_ROOT),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=10,
            check=False,
        )
    except Exception:
        log.exception("interactive guard scheduled task start failed", extra={"task": task_name})
        return now

    output = " ".join(part.strip() for part in [completed.stdout, completed.stderr] if part and part.strip())
    if completed.returncode != 0:
        log.error(
            "interactive guard scheduled task start returned nonzero",
            extra={"task": task_name, "rc": completed.returncode, "output": output},
        )
    else:
        log.info(
            "interactive guard scheduled task start requested",
            extra={"task": task_name, "output": output},
        )
    return now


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
    guard_start_cooldown_sec = max(loop_sec, _env_float("SYSTEM_WATCHDOG_GUARD_START_COOLDOWN_SEC", 30.0))
    unhealthy_limit = max(1, _env_int("SYSTEM_WATCHDOG_UNHEALTHY_LIMIT", 3))
    last_start_ts = 0.0
    last_guard_start_ts = 0.0
    unhealthy_count = 0

    log.info(
        "system_watchdog started",
        extra={
            "repo": str(REPO_ROOT),
            "node_module": NODE_MODULE,
            "api_port": _api_port(),
            "bridge_port": _bridge_port(),
            "profile": _profile(),
        },
    )
    log.info(
        "NSSM may stop this watchdog; MT5 slot/template terminals are left untouched by watchdog lifecycle cleanup",
    )
    _cleanup_node_control_for_watchdog_lifecycle(log, "watchdog_start_cleanup")

    while _running:
        try:
            last_guard_start_ts = _ensure_interactive_guard_running(
                log,
                last_start_ts=last_guard_start_ts,
                cooldown_sec=guard_start_cooldown_sec,
            )

            procs = _node_control_processes()
            ports_ok = _ports_healthy()
            if procs and ports_ok:
                if unhealthy_count > 0:
                    log.info(
                        "node_control recovered",
                        extra={
                            "pids": [proc.pid for proc in procs],
                            "previous_failure_count": unhealthy_count,
                        },
                    )
                unhealthy_count = 0
                time.sleep(loop_sec)
                continue

            if procs and not ports_ok:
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
