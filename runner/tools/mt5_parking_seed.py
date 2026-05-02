from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

try:
    import psutil
except ImportError:
    psutil = None

from runner.app.runner_live_status import (
    _current_process_session_id,
    _pid_session_id,
    _policy_target_session_id,
    _session_is_allowed,
)
from runner.app.shared.config import RunnerEnv, ensure_required_env, load_env
from runner.app.worker.bot_runner.mt5_core import _terminal_running
from runner.app.worker.mt5_surgeon import reset_warm_startup_profile, write_config_ini
from runner.app.worker.parking_policy import record_parking_state, slot_allows_parking
from runner.models.slot_contract import slot_storage_id
from runner.models.slot_runtime import SlotState, SlotStateMachine
from runner.mt5_adapter.worker_managed import WorkerManagedMT5Adapter
from runner.slot_manager.state_store import SlotStateStore


EXPECTED_PARKING_LOGIN = 415572012
EXPECTED_PARKING_SERVER = "Exness-MT5Trial14"


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2, default=str), encoding="utf-8")


def _normalize_slot_id(raw: str) -> str:
    return slot_storage_id(str(raw or "").strip() or "slot-03")


def _is_relative_to(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
        return True
    except Exception:
        return False


def _parking_config_status(env: RunnerEnv) -> dict[str, Any]:
    login = int(getattr(env, "parking_login", 0) or 0)
    server = str(getattr(env, "parking_server", "") or "").strip()
    return {
        "parking_enabled": bool(getattr(env, "parking_enabled", False)),
        "parking_login": login,
        "parking_server": server,
        "parking_password_present": bool(str(getattr(env, "parking_password", "") or "").strip()),
        "parking_is_sticky_owner": bool(getattr(env, "parking_is_sticky_owner", False)),
        "parking_allow_trading": bool(getattr(env, "parking_allow_trading", False)),
        "parking_disable_algo": bool(getattr(env, "parking_disable_algo", True)),
        "expected_login": EXPECTED_PARKING_LOGIN,
        "expected_server": EXPECTED_PARKING_SERVER,
    }


def _parking_config_error(env: RunnerEnv) -> str:
    status = _parking_config_status(env)
    if not status["parking_enabled"]:
        return "parking_disabled"
    if int(status["parking_login"] or 0) != EXPECTED_PARKING_LOGIN:
        return "parking_login_mismatch"
    if str(status["parking_server"] or "").strip().lower() != EXPECTED_PARKING_SERVER.lower():
        return "parking_server_mismatch"
    if not status["parking_password_present"]:
        return "parking_password_missing"
    if bool(status["parking_is_sticky_owner"]):
        return "parking_sticky_owner_forbidden"
    if bool(status["parking_allow_trading"]):
        return "parking_allow_trading_forbidden"
    if not bool(status["parking_disable_algo"]):
        return "parking_disable_algo_required"
    return ""


def _read_ini_summary(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {"exists": False}
    try:
        raw = path.read_bytes()
        try:
            text = raw.decode("utf-16le", errors="ignore")
        except Exception:
            text = raw.decode("utf-8", errors="ignore")
    except Exception as exc:
        return {"exists": True, "error": f"{type(exc).__name__}:{exc}"}

    def value(name: str) -> str:
        prefix = f"{name}="
        for line in text.splitlines():
            if line.startswith(prefix):
                return line.partition("=")[2].strip()
        return ""

    return {
        "exists": True,
        "login": value("Login"),
        "server": value("Server"),
        "autoconnect": value("AutoConnect"),
        "password": "<present>" if value("Password") else "<empty>",
        "experts_enabled": value("ExpertsEnable") or value("Enabled"),
        "allow_live_trading": value("AllowLiveTrading"),
    }


def _slot_config_summary(slot_dir: Path) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for base in ("config", "Config"):
        cfg_dir = slot_dir / base
        out[base] = {
            "config_ini": _read_ini_summary(cfg_dir / "config.ini"),
            "common_ini": _read_ini_summary(cfg_dir / "common.ini"),
            "terminal_ini": _read_ini_summary(cfg_dir / "terminal.ini"),
            "servers_dat": {
                "exists": (cfg_dir / "servers.dat").is_file(),
                "length": (cfg_dir / "servers.dat").stat().st_size if (cfg_dir / "servers.dat").is_file() else 0,
            },
        }
    return out


def _write_parking_config(env: RunnerEnv, slot_id: str, terminal: Path) -> dict[str, Any]:
    login = int(getattr(env, "parking_login", 0) or 0)
    server = str(getattr(env, "parking_server", "") or "").strip()
    password = str(getattr(env, "parking_password", "") or "")
    lower_path = Path(
        write_config_ini(
            terminal_path=str(terminal),
            login=login,
            password=password,
            server=server,
            warm_mode=True,
            warm_parking_mode=True,
        )
    ).resolve()
    mirrored_path = ""
    upper_dir = terminal.parent / "Config"
    if upper_dir.is_dir():
        upper_path = upper_dir / "config.ini"
        upper_path.write_bytes(lower_path.read_bytes())
        mirrored_path = str(upper_path)
    touched = reset_warm_startup_profile(
        str(terminal),
        server=server,
        templates_root=str(getattr(env, "templates_root", "") or "") or None,
    )
    record_parking_state(env, slot_id, "seeded", reason="parking_seed_config", terminal_path=str(terminal))
    return {
        "config_ini": str(lower_path),
        "config_ini_mirrored": mirrored_path,
        "startup_profile_touched": touched,
    }


def _slot_terminal_pids(terminal: Path, target_session_id: int | None) -> list[int]:
    if psutil is None:
        return []
    target = str(terminal.resolve()).lower()
    pids: list[int] = []
    for proc in psutil.process_iter(attrs=["pid", "exe"]):
        try:
            exe = str(proc.info.get("exe") or "").lower()
            pid = int(proc.info.get("pid") or 0)
            if exe != target:
                continue
            if not _session_is_allowed(_pid_session_id(pid), target_session_id):
                continue
            pids.append(pid)
        except (psutil.NoSuchProcess, psutil.AccessDenied, KeyError, TypeError, ValueError):
            continue
    return sorted(set(pids))


def _terminate_exact_slot_terminal(terminal: Path, target_session_id: int | None, timeout_sec: float = 5.0) -> dict[str, Any]:
    if psutil is None:
        raise RuntimeError("psutil_required_for_relaunch")
    pids = _slot_terminal_pids(terminal, target_session_id)
    terminated: list[int] = []
    killed: list[int] = []
    for pid in pids:
        try:
            proc = psutil.Process(pid)
            proc.terminate()
            terminated.append(pid)
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
    deadline = time.monotonic() + max(1.0, float(timeout_sec))
    while time.monotonic() < deadline:
        if not _slot_terminal_pids(terminal, target_session_id):
            break
        time.sleep(0.25)
    for pid in _slot_terminal_pids(terminal, target_session_id):
        try:
            proc = psutil.Process(pid)
            proc.kill()
            killed.append(pid)
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
    deadline = time.monotonic() + max(1.0, float(timeout_sec))
    while time.monotonic() < deadline:
        if not _slot_terminal_pids(terminal, target_session_id):
            break
        time.sleep(0.25)
    return {
        "terminated_pids": terminated,
        "killed_pids": killed,
        "remaining_pids": _slot_terminal_pids(terminal, target_session_id),
    }


def _launch_slot_terminal(terminal: Path) -> int:
    cmd = [str(terminal), "/portable", r"/config:config\config.ini", "/nobanner"]
    creationflags = 0
    startupinfo = None
    if sys.platform == "win32":
        creationflags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
        startupinfo = subprocess.STARTUPINFO()
        startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        startupinfo.wShowWindow = 2  # SW_SHOWMINIMIZED
    proc = subprocess.Popen(
        cmd,
        cwd=str(terminal.parent),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        close_fds=True,
        creationflags=creationflags,
        startupinfo=startupinfo,
    )
    return int(proc.pid)


def _relaunch_exact_slot_terminal(
    terminal: Path,
    target_session_id: int | None,
    *,
    settle_sec: float,
) -> dict[str, Any]:
    before = _slot_terminal_pids(terminal, target_session_id)
    termination = _terminate_exact_slot_terminal(terminal, target_session_id)
    launched_pid = _launch_slot_terminal(terminal)
    time.sleep(max(0.0, float(settle_sec)))
    after = _slot_terminal_pids(terminal, target_session_id)
    return {
        "before_pids": before,
        "termination": termination,
        "launched_pid": launched_pid,
        "after_pids": after,
        "settle_sec": float(settle_sec),
    }


def _mark_ready_if_unreserved(env: RunnerEnv, slot_id: str, terminal: Path) -> dict[str, Any]:
    store = SlotStateStore(env.storage_dir / "slot_registry", env.node_id, "normal")
    record = store.load(slot_id)
    if record is None:
        return {"changed": False, "reason": "missing_slot_record"}
    if record.binding:
        return {"changed": False, "reason": "active_binding_present"}
    if str(record.sticky_account_id or "").strip():
        return {"changed": False, "reason": "sticky_account_id_present"}
    if record.state == SlotState.READY:
        record.terminal_path = str(terminal)
        record.last_reason = "parking_seed_probe_passed"
        record.last_error = ""
        record.failure_category = ""
        record.updated_at = time.time()
        store.save(record)
        return {"changed": False, "reason": "already_ready"}
    machine = SlotStateMachine(record, persist=store.save)
    if not machine.can_transition(SlotState.READY):
        return {"changed": False, "reason": f"transition_blocked_from_{record.state.value.lower()}"}
    machine.transition(
        SlotState.READY,
        reason="parking_seed_probe_passed",
        error="",
        failure_category="",
        metadata={"parking_probe_passed_at": time.time()},
    )
    return {"changed": True, "reason": "transitioned_to_ready"}


def _child(argv: list[str]) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--terminal-path", required=True)
    parser.add_argument("--trace-path", required=True)
    parser.add_argument("--single-call-timeout-ms", type=int, default=5000)
    args = parser.parse_args(argv)

    load_env()
    env = RunnerEnv()
    trace_path = Path(args.trace_path).resolve()
    terminal = Path(args.terminal_path).resolve()
    started = time.monotonic()
    login = int(getattr(env, "parking_login", 0) or 0)
    server = str(getattr(env, "parking_server", "") or "").strip()
    password = str(getattr(env, "parking_password", "") or "")
    payload: dict[str, Any] = {
        "terminal_path": str(terminal),
        "phase": "import_metatrader5",
        "started_at": time.time(),
        "parking_login": login,
        "parking_server": server,
        "parking_password": "<present>" if password else "<missing>",
    }
    _write_json(trace_path, payload)

    try:
        import MetaTrader5 as mt5
    except Exception as exc:
        payload.update({"ok": False, "phase": "import_metatrader5_failed", "error": f"{type(exc).__name__}:{exc}"})
        payload["elapsed_ms"] = int((time.monotonic() - started) * 1000)
        _write_json(trace_path, payload)
        print(json.dumps(payload, ensure_ascii=False, default=str), flush=True)
        return 0

    try:
        payload.update({"phase": "mt5_initialize_path_portable", "phase_started_at": time.time(), "portable": True})
        _write_json(trace_path, payload)
        t0 = time.monotonic()
        init_ok = bool(
            mt5.initialize(
                path=str(terminal),
                portable=True,
                timeout=max(1000, int(args.single_call_timeout_ms)),
            )
        )
        payload.update(
            {
                "mt5_initialize_ok": init_ok,
                "mt5_initialize_elapsed_ms": int((time.monotonic() - t0) * 1000),
                "mt5_last_error": str(mt5.last_error()),
            }
        )
        if not init_ok:
            payload.update({"ok": False, "phase": "mt5_initialize_failed"})
            _write_json(trace_path, payload)
            print(json.dumps(payload, ensure_ascii=False, default=str), flush=True)
            return 0

        payload.update({"phase": "mt5_login_parking", "phase_started_at": time.time()})
        _write_json(trace_path, payload)
        t1 = time.monotonic()
        login_ok = bool(mt5.login(login, password=password, server=server))
        payload.update(
            {
                "mt5_login_ok": login_ok,
                "mt5_login_elapsed_ms": int((time.monotonic() - t1) * 1000),
                "mt5_last_error": str(mt5.last_error()),
            }
        )
        if not login_ok:
            payload.update({"ok": False, "phase": "mt5_login_failed"})
            _write_json(trace_path, payload)
            print(json.dumps(payload, ensure_ascii=False, default=str), flush=True)
            return 0

        payload.update({"phase": "terminal_info", "phase_started_at": time.time()})
        _write_json(trace_path, payload)
        terminal_info = mt5.terminal_info()
        ti = dict(terminal_info._asdict()) if terminal_info and hasattr(terminal_info, "_asdict") else {}
        payload["terminal_info"] = {
            "connected": ti.get("connected"),
            "trade_allowed": ti.get("trade_allowed"),
            "tradeapi_disabled": ti.get("tradeapi_disabled"),
            "community_connection": ti.get("community_connection"),
        }

        payload.update({"phase": "account_info", "phase_started_at": time.time()})
        _write_json(trace_path, payload)
        account_info = mt5.account_info()
        ai = dict(account_info._asdict()) if account_info and hasattr(account_info, "_asdict") else {}
        payload["account_info"] = {
            "login": ai.get("login"),
            "server": ai.get("server"),
            "trade_mode": ai.get("trade_mode"),
            "margin_mode": ai.get("margin_mode"),
        }

        payload.update({"phase": "shutdown", "phase_started_at": time.time()})
        _write_json(trace_path, payload)
        mt5.shutdown()
        payload.update({"ok": True, "phase": "completed", "elapsed_ms": int((time.monotonic() - started) * 1000)})
        _write_json(trace_path, payload)
        print(json.dumps(payload, ensure_ascii=False, default=str), flush=True)
        return 0
    except Exception as exc:
        payload.update({"ok": False, "phase": "exception", "error": f"{type(exc).__name__}:{exc}"})
        payload["elapsed_ms"] = int((time.monotonic() - started) * 1000)
        try:
            payload["mt5_last_error"] = str(mt5.last_error())
        except Exception:
            pass
        _write_json(trace_path, payload)
        print(json.dumps(payload, ensure_ascii=False, default=str), flush=True)
        return 0


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Seed one unreserved warm slot with the parking account and probe MT5 attach.")
    parser.add_argument("--slot-id", default="slot-03")
    parser.add_argument("--terminal-path", default="")
    parser.add_argument("--timeout-sec", type=float, default=15.0)
    parser.add_argument("--single-call-timeout-ms", type=int, default=5000)
    parser.add_argument("--out", default="")
    parser.add_argument("--config-only", action="store_true")
    parser.add_argument(
        "--relaunch-slot",
        action="store_true",
        help="After writing parking config, terminate and relaunch only this exact slot terminal in the current interactive session.",
    )
    parser.add_argument("--settle-sec", type=float, default=6.0)
    parser.add_argument("--no-mark-ready", action="store_true")
    parser.add_argument("--child", action="store_true")
    parser.add_argument("--trace-path", default="")
    return parser.parse_args()


def main() -> int:
    args = _parse_args()
    if args.child:
        child_argv = [
            "--terminal-path",
            str(args.terminal_path),
            "--trace-path",
            str(args.trace_path),
            "--single-call-timeout-ms",
            str(max(1000, int(args.single_call_timeout_ms))),
        ]
        return _child(child_argv)

    load_env()
    ensure_required_env()
    env = RunnerEnv()
    slot_id = _normalize_slot_id(str(args.slot_id or "slot-03"))
    terminal_path = str(args.terminal_path or "").strip()
    if not terminal_path:
        terminal_path = WorkerManagedMT5Adapter(env).resolve_terminal_path(slot_id)
    terminal = Path(terminal_path).resolve()
    slots_root = terminal.parent.parent.resolve()
    current_session_id = _current_process_session_id()
    target_session_id = _policy_target_session_id([slots_root])
    report_path = Path(args.out).resolve() if str(args.out or "").strip() else (
        env.logs_dir / f"mt5_parking_seed_{slot_id}.json"
    ).resolve()
    trace_path = report_path.with_suffix(".trace.json")
    payload: dict[str, Any] = {
        "slot_id": slot_id,
        "terminal_path": str(terminal),
        "current_session_id": current_session_id,
        "target_session_id": target_session_id,
        "terminal_running": _terminal_running(str(terminal)),
        "started_at": time.time(),
        "parking_config": _parking_config_status(env),
    }

    workspace_root = Path(__file__).resolve().parents[2]
    if not _is_relative_to(terminal, workspace_root):
        payload.update({"ok": False, "phase": "path_rejected", "error": "terminal_path_outside_workspace"})
        _write_json(report_path, payload)
        print(json.dumps(payload, ensure_ascii=False, indent=2, default=str))
        return 2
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
    if not terminal.is_file():
        payload.update({"ok": False, "phase": "terminal_missing", "error": "terminal64_missing"})
        _write_json(report_path, payload)
        print(json.dumps(payload, ensure_ascii=False, indent=2, default=str))
        return 2

    config_error = _parking_config_error(env)
    if config_error:
        payload.update({"ok": False, "phase": "parking_config_rejected", "error": config_error})
        _write_json(report_path, payload)
        print(json.dumps(payload, ensure_ascii=False, indent=2, default=str))
        return 2

    parking_allowed, parking_reason = slot_allows_parking(env, slot_id)
    payload["slot_allows_parking"] = parking_allowed
    payload["slot_parking_reason"] = parking_reason
    payload["config_before"] = _slot_config_summary(terminal.parent)
    if not parking_allowed:
        payload.update({"ok": False, "phase": "slot_rejected", "error": parking_reason or "slot_not_eligible"})
        _write_json(report_path, payload)
        print(json.dumps(payload, ensure_ascii=False, indent=2, default=str))
        return 2

    try:
        payload.update({"phase": "write_parking_config", "phase_started_at": time.time()})
        _write_json(report_path, payload)
        payload["write_parking_config"] = _write_parking_config(env, slot_id, terminal)
        payload["config_after"] = _slot_config_summary(terminal.parent)
    except Exception as exc:
        payload.update({"ok": False, "phase": "write_parking_config_failed", "error": f"{type(exc).__name__}:{exc}"})
        _write_json(report_path, payload)
        print(json.dumps(payload, ensure_ascii=False, indent=2, default=str))
        return 1

    if args.relaunch_slot:
        try:
            payload.update({"phase": "relaunch_slot_terminal", "phase_started_at": time.time()})
            _write_json(report_path, payload)
            payload["relaunch_slot_terminal"] = _relaunch_exact_slot_terminal(
                terminal,
                target_session_id,
                settle_sec=float(args.settle_sec),
            )
            payload["terminal_running_after_relaunch"] = _terminal_running(str(terminal))
        except Exception as exc:
            payload.update({"ok": False, "phase": "relaunch_slot_terminal_failed", "error": f"{type(exc).__name__}:{exc}"})
            _write_json(report_path, payload)
            print(json.dumps(payload, ensure_ascii=False, indent=2, default=str))
            return 1

    if args.config_only:
        payload.update({"ok": True, "phase": "config_seeded", "finished_at": time.time()})
        _write_json(report_path, payload)
        print(json.dumps(payload, ensure_ascii=False, indent=2, default=str))
        return 0

    cmd = [
        sys.executable,
        "-m",
        "runner.tools.mt5_parking_seed",
        "--child",
        "--terminal-path",
        str(terminal),
        "--trace-path",
        str(trace_path),
        "--single-call-timeout-ms",
        str(max(1000, int(args.single_call_timeout_ms))),
    ]
    try:
        completed = subprocess.run(
            cmd,
            cwd=str(workspace_root),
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
                "phase": "parking_probe_subprocess_timeout",
                "timeout_sec": float(args.timeout_sec),
                "subprocess_timeout_child_killed": True,
                "subprocess_timeout_last_phase": str(trace.get("phase") or ""),
            }
        )

    if bool(payload.get("ok")):
        record_parking_state(env, slot_id, "logged_in", reason="parking_seed_probe_passed", terminal_path=str(terminal))
        if not bool(args.no_mark_ready):
            payload["mark_ready"] = _mark_ready_if_unreserved(env, slot_id, terminal)

    payload["finished_at"] = time.time()
    _write_json(report_path, payload)
    print(json.dumps(payload, ensure_ascii=False, indent=2, default=str))
    return 0 if bool(payload.get("ok")) else 1


if __name__ == "__main__":
    raise SystemExit(main())
