from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from runner.app.runner_live_status import (
    _current_process_session_id,
    _policy_target_session_id,
    _session_is_allowed,
)
from runner.app.shared.config import RunnerEnv, ensure_required_env, load_env
from runner.app.worker.bot_runner.mt5_core import _terminal_running
from runner.mt5_adapter.worker_managed import WorkerManagedMT5Adapter


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2, default=str), encoding="utf-8")


def _child(argv: list[str]) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--terminal-path", required=True)
    parser.add_argument("--timeout-ms", type=int, default=5000)
    parser.add_argument("--trace-path", required=True)
    args = parser.parse_args(argv)
    trace_path = Path(args.trace_path).resolve()
    started = time.monotonic()
    payload: dict[str, Any] = {
        "terminal_path": str(Path(args.terminal_path).resolve()),
        "phase": "import_metatrader5",
        "started_at": time.time(),
    }
    _write_json(trace_path, payload)

    try:
        import MetaTrader5 as mt5
    except Exception as exc:
        payload.update(
            {
                "ok": False,
                "phase": "import_metatrader5_failed",
                "error": f"{type(exc).__name__}:{exc}",
                "elapsed_ms": int((time.monotonic() - started) * 1000),
            }
        )
        _write_json(trace_path, payload)
        print(json.dumps(payload, ensure_ascii=False, default=str), flush=True)
        return 0

    try:
        payload.update({"phase": "mt5_initialize_path_portable", "phase_started_at": time.time(), "portable": True})
        _write_json(trace_path, payload)
        t0 = time.monotonic()
        ok = bool(
            mt5.initialize(
                path=str(Path(args.terminal_path).resolve()),
                portable=True,
                timeout=max(1000, int(args.timeout_ms)),
            )
        )
        payload.update(
            {
                "mt5_initialize_ok": ok,
                "mt5_initialize_elapsed_ms": int((time.monotonic() - t0) * 1000),
                "mt5_last_error": str(mt5.last_error()),
            }
        )
        if not ok:
            payload.update({"ok": False, "phase": "mt5_initialize_failed"})
            _write_json(trace_path, payload)
            print(json.dumps(payload, ensure_ascii=False, default=str), flush=True)
            return 0

        payload.update({"phase": "terminal_info", "phase_started_at": time.time()})
        _write_json(trace_path, payload)
        terminal_info = mt5.terminal_info()
        payload["terminal_info"] = dict(terminal_info._asdict()) if terminal_info and hasattr(terminal_info, "_asdict") else {}

        payload.update({"phase": "account_info", "phase_started_at": time.time()})
        _write_json(trace_path, payload)
        account_info = mt5.account_info()
        account_payload = dict(account_info._asdict()) if account_info and hasattr(account_info, "_asdict") else {}
        payload["account_info"] = {
            "login": account_payload.get("login"),
            "server": account_payload.get("server"),
            "trade_mode": account_payload.get("trade_mode"),
            "margin_mode": account_payload.get("margin_mode"),
        }

        payload.update({"phase": "shutdown", "phase_started_at": time.time()})
        _write_json(trace_path, payload)
        mt5.shutdown()
        payload.update(
            {
                "ok": True,
                "phase": "completed",
                "elapsed_ms": int((time.monotonic() - started) * 1000),
            }
        )
        _write_json(trace_path, payload)
        print(json.dumps(payload, ensure_ascii=False, default=str), flush=True)
        return 0
    except Exception as exc:
        payload.update(
            {
                "ok": False,
                "phase": "exception",
                "error": f"{type(exc).__name__}:{exc}",
                "elapsed_ms": int((time.monotonic() - started) * 1000),
            }
        )
        try:
            if "mt5" in locals():
                payload["mt5_last_error"] = str(mt5.last_error())
        except Exception:
            pass
        _write_json(trace_path, payload)
        print(json.dumps(payload, ensure_ascii=False, default=str), flush=True)
        return 0


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Bounded MT5 path-only attach probe for an already-live slot terminal.")
    parser.add_argument("--slot-id", default="slot-03")
    parser.add_argument("--terminal-path", default="")
    parser.add_argument("--timeout-sec", type=float, default=15.0)
    parser.add_argument("--single-call-timeout-ms", type=int, default=5000)
    parser.add_argument("--out", default="")
    parser.add_argument("--child", action="store_true")
    parser.add_argument("--trace-path", default="")
    return parser.parse_args()


def main() -> int:
    args = _parse_args()
    if args.child:
        child_argv = []
        if args.terminal_path:
            child_argv.extend(["--terminal-path", args.terminal_path])
        child_argv.extend(["--timeout-ms", str(args.single_call_timeout_ms)])
        child_argv.extend(["--trace-path", args.trace_path])
        return _child(child_argv)

    load_env()
    ensure_required_env()
    env = RunnerEnv()
    terminal_path = str(args.terminal_path or "").strip()
    if not terminal_path:
        terminal_path = WorkerManagedMT5Adapter(env).resolve_terminal_path(str(args.slot_id or "slot-03"))
    terminal = Path(terminal_path).resolve()
    roots = [terminal.parent.parent]
    current_session_id = _current_process_session_id()
    target_session_id = _policy_target_session_id(roots)
    report_path = Path(args.out).resolve() if str(args.out or "").strip() else (
        env.logs_dir / f"mt5_attach_probe_{str(args.slot_id or 'slot-03').replace('-', '_')}.json"
    ).resolve()
    trace_path = report_path.with_suffix(".trace.json")
    payload: dict[str, Any] = {
        "slot_id": str(args.slot_id or "").strip(),
        "terminal_path": str(terminal),
        "current_session_id": current_session_id,
        "target_session_id": target_session_id,
        "terminal_running": _terminal_running(str(terminal)),
        "started_at": time.time(),
    }
    if current_session_id is None or int(current_session_id or 0) <= 0:
        payload.update({"ok": False, "phase": "session_rejected", "error": "interactive_session_required"})
        _write_json(report_path, payload)
        print(json.dumps(payload, ensure_ascii=False, indent=2, default=str))
        return 2
    if target_session_id is not None and not _session_is_allowed(current_session_id, target_session_id):
        payload.update({"ok": False, "phase": "session_rejected", "error": "session_mismatch"})
        _write_json(report_path, payload)
        print(json.dumps(payload, ensure_ascii=False, indent=2, default=str))
        return 2
    if not payload["terminal_running"]:
        payload.update({"ok": False, "phase": "terminal_not_running", "error": "attach_only_probe_requires_live_terminal"})
        _write_json(report_path, payload)
        print(json.dumps(payload, ensure_ascii=False, indent=2, default=str))
        return 2

    cmd = [
        sys.executable,
        "-m",
        "runner.tools.mt5_attach_probe",
        "--child",
        "--terminal-path",
        str(terminal),
        "--single-call-timeout-ms",
        str(max(1000, int(args.single_call_timeout_ms))),
        "--trace-path",
        str(trace_path),
    ]
    try:
        completed = subprocess.run(
            cmd,
            cwd=str(Path(__file__).resolve().parents[2]),
            capture_output=True,
            text=True,
            timeout=max(1.0, float(args.timeout_sec)),
            check=False,
        )
        stdout = str(completed.stdout or "").strip()
        result = json.loads(stdout) if stdout else {}
        payload.update(dict(result or {}))
        payload["child_exit_code"] = int(completed.returncode)
    except subprocess.TimeoutExpired:
        trace = {}
        if trace_path.is_file():
            try:
                trace = json.loads(trace_path.read_text(encoding="utf-8"))
            except Exception:
                trace = {}
        payload.update(
            {
                "ok": False,
                "phase": "probe_subprocess_timeout",
                "timeout_sec": float(args.timeout_sec),
                "subprocess_timeout_child_killed": True,
                "subprocess_timeout_last_phase": str(trace.get("phase") or ""),
            }
        )
    payload["finished_at"] = time.time()
    _write_json(report_path, payload)
    print(json.dumps(payload, ensure_ascii=False, indent=2, default=str))
    return 0 if bool(payload.get("ok")) else 1


if __name__ == "__main__":
    raise SystemExit(main())
