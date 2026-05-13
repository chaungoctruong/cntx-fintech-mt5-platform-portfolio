from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import psutil

from runner.app.interactive_mt5_handoff import (
    clear_launch_request,
    list_pending_requests,
    write_launch_response,
)
from runner.app.interactive_verification_handoff import (
    clear_verification_request,
    list_pending_verification_requests,
    update_verification_request,
    write_verification_response,
)
from runner.app.runner_live_status import _current_process_session_id, policy_target_session_id
from runner.app.shared.config import RunnerEnv, ensure_required_env, load_env
from runner.app.warm_slot_guard import _start_interactive_start_worker


REPO_ROOT = Path(__file__).resolve().parents[2]


def _json_write(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2, default=str), encoding="utf-8")


def _status_path(env: RunnerEnv) -> Path:
    return env.storage_dir / "interactive_verification_guard_status.json"


def _lock_path(env: RunnerEnv) -> Path:
    return env.storage_dir / "interactive_verification_guard.lock"


def _process_running(pid: Any) -> bool:
    try:
        value = int(pid or 0)
    except Exception:
        return False
    if value <= 0:
        return False
    return psutil.pid_exists(value)


def _terminate_process(pid: Any) -> None:
    try:
        value = int(pid or 0)
    except Exception:
        return
    if value <= 0:
        return
    try:
        proc = psutil.Process(value)
        proc.terminate()
    except Exception:
        return


def _env_bool(name: str, default: bool = False) -> bool:
    raw = str(os.getenv(name) or "").strip().lower()
    if not raw:
        return bool(default)
    return raw in {"1", "true", "yes", "on"}


def _terminal_running(terminal_path: str) -> bool:
    target = str(Path(terminal_path).expanduser().resolve()).casefold()
    for proc in psutil.process_iter(["name", "exe"]):
        try:
            if str(proc.info.get("name") or "").strip().casefold() != "terminal64.exe":
                continue
            exe = str(proc.info.get("exe") or "").strip()
            if exe and str(Path(exe).resolve()).casefold() == target:
                return True
        except (psutil.NoSuchProcess, psutil.AccessDenied, OSError):
            continue
    return False


def _preopen_template_terminal(env: RunnerEnv) -> str:
    if not _env_bool("RUNNER_TEMPLATE_VERIFICATION_PREOPEN", False):
        return "disabled"
    if not bool(getattr(env, "template_verification_no_kill", True)):
        return "disabled_reset_mode"
    terminal_path = ""
    if bool(getattr(env, "verification_use_template", False)):
        terminal_path = str(os.getenv("RUNNER_VERIFICATION_TEMPLATE_TERMINAL_PATH") or "").strip()
        if not terminal_path:
            verification_root = str(os.getenv("RUNNER_VERIFICATION_TEMPLATE_ROOT") or "").strip()
            if verification_root:
                terminal_path = str((Path(verification_root).expanduser().resolve() / "terminal64.exe").resolve())
    if not terminal_path:
        terminal_path = str(getattr(env, "template_terminal_path", "") or "").strip()
    if not terminal_path:
        terminal_path = str((Path(env.templates_root).resolve() / "terminal64.exe").resolve())
    terminal = Path(terminal_path).expanduser().resolve()
    if not terminal.is_file():
        return f"terminal_missing:{terminal}"
    if _terminal_running(str(terminal)):
        return "already_running"
    startupinfo = None
    if os.name == "nt":
        startupinfo = subprocess.STARTUPINFO()
        startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        startupinfo.wShowWindow = 1
    subprocess.Popen(
        [str(terminal), "/portable", "/nobanner"],
        cwd=str(terminal.parent),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        startupinfo=startupinfo,
    )
    return f"started:{terminal}"


def _session_allowed(current_session_id: int | None, target_session_id: int | None) -> tuple[bool, str]:
    if current_session_id is None or int(current_session_id) <= 0:
        return False, "interactive_verification_guard_requires_interactive_session"
    if target_session_id is not None and int(current_session_id) != int(target_session_id):
        return False, f"interactive_verification_guard_session_mismatch:{current_session_id}!={target_session_id}"
    return True, ""


def _failed_result(request: dict[str, Any], env: RunnerEnv, reason: str) -> dict[str, Any]:
    return {
        "account_id": str(request.get("account_id") or ""),
        "slot_id": str(request.get("slot_id") or ""),
        "runner_id": env.node_id,
        "verified": False,
        "reason": str(reason or "interactive_verification_guard_failed"),
        "phase": "interactive_verification_guard_failed",
    }


def _start_worker(env: RunnerEnv, job_id: str, request: dict[str, Any], *, timeout_sec: float) -> int:
    log_path = env.logs_dir / "interactive_verification_worker.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with log_path.open("ab") as stream:
        proc = subprocess.Popen(
            [sys.executable, "-m", "runner.app.interactive_verification_worker", "--job-id", str(job_id)],
            cwd=str(REPO_ROOT),
            stdout=stream,
            stderr=stream,
        )
    update_verification_request(
        env,
        job_id,
        {
            "worker_pid": int(proc.pid),
            "worker_started_at": time.time(),
            "worker_deadline_at": time.time() + max(1.0, float(timeout_sec)),
            "worker_status": "running",
            "guard_pid": os.getpid(),
        },
    )
    return int(proc.pid)


def _quick_verification_timeout(request: dict[str, Any], fallback_sec: float) -> float:
    try:
        expires_at = float(request.get("expires_at") or 0.0)
    except Exception:
        expires_at = 0.0
    if expires_at > 0.0:
        return max(1.0, min(6.0, expires_at - time.time()))
    return max(1.0, min(6.0, float(fallback_sec)))


def _process_requests(env: RunnerEnv, *, worker_timeout_sec: float) -> list[str]:
    current_session_id = _current_process_session_id()
    target_session_id = policy_target_session_id([])
    session_ok, session_error = _session_allowed(current_session_id, target_session_id)
    processed: list[str] = []
    for job_id, request in sorted(list_pending_verification_requests(env).items()):
        if not session_ok:
            write_verification_response(
                env,
                job_id,
                accepted=False,
                result={},
                error=session_error,
                current_session_id=current_session_id,
                target_session_id=target_session_id,
            )
            clear_verification_request(env, job_id)
            processed.append(f"{job_id}:session-rejected")
            continue

        worker_pid = request.get("worker_pid")
        if _process_running(worker_pid):
            processed.append(f"{job_id}:running:{worker_pid}")
            continue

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
                result=_failed_result(request, env, "interactive_verification_worker_timeout"),
                error="",
                current_session_id=current_session_id,
                target_session_id=target_session_id,
            )
            clear_verification_request(env, job_id)
            processed.append(f"{job_id}:timeout")
            continue

        if not dict(request.get("bundle") or {}):
            write_verification_response(
                env,
                job_id,
                accepted=True,
                result=_failed_result(request, env, "verification_bundle_missing"),
                error="",
                current_session_id=current_session_id,
                target_session_id=target_session_id,
            )
            clear_verification_request(env, job_id)
            processed.append(f"{job_id}:bundle-missing")
            continue

        pid = _start_worker(env, job_id, request, timeout_sec=_quick_verification_timeout(request, worker_timeout_sec))
        processed.append(f"{job_id}:queued:{pid}")
    return processed


def _process_runtime_launch_requests(env: RunnerEnv) -> list[str]:
    current_session_id = _current_process_session_id()
    target_session_id = policy_target_session_id([])
    session_ok, session_error = _session_allowed(current_session_id, target_session_id)
    processed: list[str] = []
    for slot_id, request in sorted(list_pending_requests(env).items()):
        request_type = str((request or {}).get("request_type") or "").strip().lower()
        if request_type != "start_bot":
            continue
        if not session_ok:
            write_launch_response(
                env,
                slot_id,
                accepted=False,
                ready=False,
                error=session_error,
                current_session_id=current_session_id,
                target_session_id=target_session_id,
                request=request,
            )
            clear_launch_request(env, slot_id)
            processed.append(f"{slot_id}:session-rejected")
            continue

        worker_pid, worker_status, worker_error, active_job_path = _start_interactive_start_worker(
            env,
            slot_id,
            request,
        )
        ready = bool(worker_pid)
        write_launch_response(
            env,
            slot_id,
            accepted=True,
            ready=ready,
            error="" if ready else worker_error,
            current_session_id=current_session_id,
            target_session_id=target_session_id,
            request=request,
            worker_pid=worker_pid,
            worker_status=worker_status,
            active_job_path=active_job_path,
        )
        if ready:
            clear_launch_request(env, slot_id)
        processed.append(f"{slot_id}:{worker_status or ('ready' if ready else 'failed')}")
    return processed


def _acquire_lock(env: RunnerEnv) -> int | None:
    path = _lock_path(env)
    if path.exists():
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
            owner_pid = int(payload.get("pid") or 0)
        except Exception:
            owner_pid = 0
        if _process_running(owner_pid):
            return None
        try:
            path.unlink(missing_ok=True)
        except Exception:
            return None
    _json_write(path, {"pid": os.getpid(), "created_at": time.time()})
    return os.getpid()


def main() -> int:
    parser = argparse.ArgumentParser(description="Run interactive MT5 verification request guard.")
    parser.add_argument("--poll-sec", type=float, default=0.5)
    parser.add_argument("--worker-timeout-sec", type=float, default=6.0)
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args()

    load_env()
    ensure_required_env()
    env = RunnerEnv()

    from runner.app.shared.logger import bootstrap_logging

    log = bootstrap_logging(component="interactive_verification_guard", log_dir=env.logs_dir)
    log.info(
        "interactive_verification_guard starting",
        extra={
            "pid": os.getpid(),
            "poll_sec": args.poll_sec,
            "worker_timeout_sec": args.worker_timeout_sec,
            "once": args.once,
        },
    )

    if _acquire_lock(env) is None:
        log.info("interactive_verification_guard lock not acquired; another instance is running")
        return 0

    while True:
        started_at = time.time()
        try:
            preopen_status = _preopen_template_terminal(env)
            processed = _process_requests(env, worker_timeout_sec=max(1.0, float(args.worker_timeout_sec)))
            processed_runtime = _process_runtime_launch_requests(env)
        except Exception:
            log.exception("interactive_verification_guard loop error")
            preopen_status = "error"
            processed = []
            processed_runtime = []
        _json_write(
            _status_path(env),
            {
                "runner_id": env.node_id,
                "guard_pid": os.getpid(),
                "current_session_id": _current_process_session_id(),
                "target_session_id": policy_target_session_id([]),
                "template_preopen_status": preopen_status,
                "processed": processed,
                "processed_runtime": processed_runtime,
                "updated_at": time.time(),
            },
        )
        if args.once:
            log.info("interactive_verification_guard once-mode complete")
            return 0
        sleep_sec = max(0.1, float(args.poll_sec)) - max(0.0, time.time() - started_at)
        time.sleep(max(0.1, sleep_sec))


if __name__ == "__main__":
    raise SystemExit(main())
