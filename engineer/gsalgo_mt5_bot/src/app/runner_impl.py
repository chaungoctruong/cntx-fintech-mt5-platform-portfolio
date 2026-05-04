from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

try:
    from runner.alerts.vietnamese_messages import contains_alert_text
except Exception:
    def contains_alert_text(*parts: Any) -> bool:
        return False


# This file intentionally contains no trading strategy logic.
# Python worker/runtime remains the owner of lifecycle and risk handoff; the
# actual GsAlgo package is launched from bot-trading through external_bot_runtime.
# Keep this wrapper in engineer/ so START_BOT can resolve strategy_id
# "gsalgo_mt5_bot" without depending on ad hoc paths or old cleanup artifacts.


def _runtime_payload(ctx: Any) -> dict[str, Any]:
    job = getattr(ctx, "job", {}) or {}
    external = job.get("external_bot_runtime") if isinstance(job, dict) else None
    return dict(external or {})


def _stop_event(ctx: Any) -> threading.Event:
    event = getattr(ctx, "stop_event", None)
    if isinstance(event, threading.Event):
        return event
    return threading.Event()


def _release_parent_mt5_ipc(log: Any) -> None:
    try:
        import MetaTrader5 as mt5  # type: ignore

        mt5.shutdown()
        log.info("[GSALGO_WRAPPER] parent_mt5_ipc_released")
    except Exception as exc:
        try:
            log.debug("[GSALGO_WRAPPER] parent_mt5_ipc_release_skipped err=%s", exc)
        except Exception:
            pass


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[4]


def _active_job_path(ctx: Any) -> Path | None:
    job = getattr(ctx, "job", {}) or {}
    profile_id = str(job.get("profile_id") or job.get("account_id") or "").strip()
    if not profile_id:
        return None
    return _repo_root() / "runner" / "app" / "storage" / "active_jobs" / f"{profile_id}.json"


def _external_process_tree(process: subprocess.Popen[str]) -> dict[str, Any]:
    try:
        import psutil  # type: ignore
    except Exception:
        return {}
    try:
        parent = psutil.Process(int(process.pid or 0))
    except Exception:
        return {}

    children: list[int] = []
    deadline = time.monotonic() + 1.0
    while time.monotonic() <= deadline:
        try:
            children = [int(child.pid) for child in parent.children(recursive=True)]
        except Exception:
            children = []
        if children:
            break
        time.sleep(0.1)

    return {
        "external_bot_launcher_pid": int(process.pid or 0),
        "external_bot_child_pids": children,
        "external_bot_primary_pid": int(children[-1] if children else process.pid or 0),
    }


def _mark_external_process(ctx: Any, process: subprocess.Popen[str], log: Any) -> None:
    path = _active_job_path(ctx)
    if path is None or not path.is_file():
        return
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return
        now = time.time()
        process_tree = _external_process_tree(process)
        data.setdefault("launcher_pid", os.getpid())
        data["runtime_worker_pid"] = int(process.pid or 0)
        data["external_bot_pid"] = int(process.pid or 0)
        data.update(process_tree)
        data["runtime_state"] = "running"
        data["spawn_pending"] = False
        data["external_runtime_owns_mt5"] = True
        data["heartbeat_at"] = now
        data["updated_at"] = now
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(str(tmp), str(path))
        primary_pid = process_tree.get("external_bot_primary_pid") or process.pid
        child_pids = process_tree.get("external_bot_child_pids") or []
        log.info(
            "[GSALGO_WRAPPER] external_bot_pid=%s primary_pid=%s child_pids=%s active_job_updated",
            process.pid,
            primary_pid,
            child_pids,
        )
    except Exception as exc:
        try:
            log.debug("[GSALGO_WRAPPER] active_job_update_skipped err=%s", exc)
        except Exception:
            pass


def _pipe_output(process: subprocess.Popen[str], log: Any, stop: threading.Event) -> threading.Thread:
    def _run() -> None:
        stream = process.stdout
        if stream is None:
            return
        while not stop.is_set():
            line = stream.readline()
            if not line:
                if process.poll() is not None:
                    break
                time.sleep(0.1)
                continue
            text = line.rstrip()
            try:
                if contains_alert_text(text):
                    log.warning("[GSALGO] %s", text)
                else:
                    log.info("[GSALGO] %s", text)
            except Exception:
                pass

    thread = threading.Thread(target=_run, name="gsalgo_stdout", daemon=True)
    thread.start()
    return thread


def run(ctx: Any) -> None:
    log = getattr(ctx, "log", None)
    if log is None:
        import logging

        log = logging.getLogger("gsalgo-wrapper")

    runtime = _runtime_payload(ctx)
    source_root = Path(str(runtime.get("source_root") or "")).resolve()
    python_exe = Path(str(runtime.get("python") or sys.executable)).resolve()
    bot_py = Path(str(runtime.get("bot_py") or source_root / "bot.py")).resolve()
    config_path = Path(str(runtime.get("config_path") or "")).resolve()

    if not source_root.is_dir():
        raise RuntimeError(f"GsAlgo source_root missing: {source_root}")
    if not bot_py.is_file():
        raise RuntimeError(f"GsAlgo bot.py missing: {bot_py}")
    if not config_path.is_file():
        raise RuntimeError(f"GsAlgo runtime config missing: {config_path}")

    _release_parent_mt5_ipc(log)

    env = os.environ.copy()
    existing_pythonpath = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = str(source_root) + (os.pathsep + existing_pythonpath if existing_pythonpath else "")
    env["RUNNER_EXTERNAL_BOT"] = "gsalgo_mt5_bot"
    env["RUNNER_GSALGO_CONFIG"] = str(config_path)
    # PRODUCT LOCK: runner has already verified login/account and re-applied
    # live-trading config. Let GsAlgo continue if MT5 API reports terminal
    # trade_allowed=false late; account trade_allowed remains fatal in GsAlgo.
    env["GSALGO_ALLOW_TERMINAL_TRADE_DISABLED"] = "1"

    cmd = [str(python_exe), str(bot_py), "--config", str(config_path)]
    log.info(
        "[GSALGO_WRAPPER] starting source_root=%s python=%s config=%s",
        source_root,
        python_exe,
        config_path,
    )
    process = subprocess.Popen(
        cmd,
        cwd=str(source_root),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    _mark_external_process(ctx, process, log)
    output_stop = threading.Event()
    output_thread = _pipe_output(process, log, output_stop)
    stop = _stop_event(ctx)

    try:
        while process.poll() is None:
            if stop.is_set():
                log.info("[GSALGO_WRAPPER] stop_requested pid=%s", process.pid)
                process.terminate()
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    log.warning("[GSALGO_WRAPPER] terminate_timeout_kill pid=%s", process.pid)
                    process.kill()
                    process.wait(timeout=10)
                return
            time.sleep(0.5)
        code = int(process.returncode or 0)
        if code != 0 and not stop.is_set():
            raise RuntimeError(f"GsAlgo exited with code {code}")
        log.info("[GSALGO_WRAPPER] exited code=%s", code)
    finally:
        output_stop.set()
        try:
            output_thread.join(timeout=2)
        except Exception:
            pass
