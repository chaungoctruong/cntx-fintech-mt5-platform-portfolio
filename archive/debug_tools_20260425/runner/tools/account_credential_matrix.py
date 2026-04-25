from __future__ import annotations

import argparse
import csv
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

try:
    import psutil
except ImportError:
    psutil = None

from runner.app.runner_live_status import (
    _current_process_session_id,
    _policy_target_session_id,
    _session_is_allowed,
)
from runner.app.shared.config import RunnerEnv, ensure_required_env, load_env
from runner.control_plane.client import LinuxBackendClient
from runner.control_plane.registration import build_runner_registration_payload
from runner.models.slot_runtime import SlotState, SlotStateMachine
from runner.mt5_adapter.worker_managed import WorkerManagedMT5Adapter
from runner.schemas.events import EventType, RunnerEvent
from runner.slot_manager.state_store import SlotStateStore


DEFAULT_ACCOUNTS: list[dict[str, str]] = [
    {"login": "63262242", "server": "Exness-MT5Trial17"},
    {"login": "433452933", "server": "Exness-MT5Trial7"},
    {"login": "413654821", "server": "Exness-MT5Trial6"},
    {"login": "433452935", "server": "Exness-MT5Trial7"},
    {"login": "433452937", "server": "Exness-MT5Trial7"},
    {"login": "413654825", "server": "Exness-MT5Trial6"},
    {"login": "463286358", "server": "Exness-MT5Trial17"},
    {"login": "415553342", "server": "Exness-MT5Trial14"},
    {"login": "463256255", "server": "Exness-MT5Trial17"},
    {"login": "463298561", "server": "Exness-MT5Trial17"},
    {"login": "415572012", "server": "Exness-MT5Trial14"},
]

PASSWORD_SOURCE_LABELS = {
    "verification_subprocess_cache": "verification_subprocess_cache",
    "parking_env": "parking_env",
    "slot_config_runtime": "slot_config_runtime",
}


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[2]


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2, default=str), encoding="utf-8")


def _read_json(path: Path) -> dict[str, Any]:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _mask_last_error(value: Any) -> str:
    return str(value or "").strip()[:300]


def _slot_terminal_info(terminal_path: str) -> dict[str, Any]:
    target = str(Path(terminal_path).resolve()).lower()
    result = {"pid": None, "session_id": None, "cmdline": "", "path": str(Path(terminal_path).resolve())}
    if not psutil:
        return result
    for proc in psutil.process_iter(attrs=["pid", "exe", "cmdline"]):
        try:
            exe = str(proc.info.get("exe") or "").lower()
            if exe != target:
                continue
            result["pid"] = int(proc.info.get("pid") or 0) or None
            try:
                result["session_id"] = int(proc.pid and psutil.Process(proc.pid).num_ctx_switches() is not None and proc.pid)
            except Exception:
                result["session_id"] = None
            try:
                result["session_id"] = int(proc.pid and proc.pid and proc.pid) if result["session_id"] is None else result["session_id"]
            except Exception:
                pass
            try:
                result["cmdline"] = " ".join(proc.info.get("cmdline") or [])
            except Exception:
                result["cmdline"] = ""
            try:
                result["session_id"] = int(psutil.Process(int(result["pid"])).environ().get("SESSIONNAME", "0") == "Console") if False else result["session_id"]
            except Exception:
                pass
            return result
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
    return result


def _current_terminal_process_info(terminal_path: str) -> dict[str, Any]:
    target = str(Path(terminal_path).resolve()).lower()
    result = {"pid": None, "session_id": None, "cmdline": "", "path": str(Path(terminal_path).resolve())}
    if not psutil:
        return result
    for proc in psutil.process_iter(attrs=["pid", "exe", "cmdline"]):
        try:
            exe = str(proc.info.get("exe") or "").lower()
            if exe != target:
                continue
            result["pid"] = int(proc.info.get("pid") or 0) or None
            result["cmdline"] = " ".join(proc.info.get("cmdline") or [])
            try:
                result["session_id"] = proc._proc.as_dict(attrs=["pid"]).get("pid")
            except Exception:
                result["session_id"] = None
            return result
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
    return result


def _resolve_session_id_for_terminal_pid(pid: int | None) -> int | None:
    if not pid:
        return None
    try:
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        process_id = wintypes.DWORD(int(pid))
        session_id = wintypes.DWORD(0)
        ok = kernel32.ProcessIdToSessionId(process_id, ctypes.byref(session_id))
        if ok:
            return int(session_id.value)
    except Exception:
        return None
    return None


def _terminal_process_snapshot(terminal_path: str) -> dict[str, Any]:
    info = _current_terminal_process_info(terminal_path)
    info["session_id"] = _resolve_session_id_for_terminal_pid(info.get("pid"))
    return info


def _slot_config_candidates(slot_root: Path) -> list[Path]:
    return [
        slot_root / "config" / "config.ini",
        slot_root / "Config" / "config.ini",
        slot_root / "config" / "common.ini",
        slot_root / "Config" / "common.ini",
    ]


def _read_ini_value(path: Path, key: str) -> str:
    if not path.is_file():
        return ""
    prefix = f"{key}="
    try:
        for raw in path.read_text(encoding="utf-8", errors="ignore").splitlines():
            line = raw.strip()
            if line.lower().startswith(prefix.lower()):
                return line.split("=", 1)[1].strip()
    except Exception:
        return ""
    return ""


def _secret_roots(slot_root: Path) -> list[Path]:
    repo = _repo_root()
    roots = [
        slot_root,
        repo / "engineer" / "templates" / "exness_parking_template",
        repo / "engineer" / "templates" / "templates",
    ]
    seen: set[str] = set()
    ordered: list[Path] = []
    for root in roots:
        key = str(root.resolve())
        if key in seen:
            continue
        seen.add(key)
        ordered.append(root.resolve())
    return ordered


def _find_local_password(login: str, server: str, slot_root: Path) -> tuple[str, str]:
    login = str(login or "").strip()
    server = str(server or "").strip().lower()
    if not login or not server:
        return "", ""

    for root in _secret_roots(slot_root):
        for path in _slot_config_candidates(root):
            cfg_login = _read_ini_value(path, "Login").strip()
            cfg_server = _read_ini_value(path, "Server").strip().lower()
            cfg_password = _read_ini_value(path, "Password")
            if cfg_login == login and cfg_server == server and cfg_password:
                return cfg_password, PASSWORD_SOURCE_LABELS["slot_config_runtime"]

    for path in sorted((_repo_root() / "runner" / "app" / "storage" / "verification_subprocess").glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True):
        data = _read_json(path)
        if str(data.get("login") or data.get("account_login") or "").strip() != login:
            continue
        if str(data.get("server") or "").strip().lower() != server:
            continue
        password = str(data.get("password") or data.get("account_password") or "").strip()
        if password:
            return password, PASSWORD_SOURCE_LABELS["verification_subprocess_cache"]

    parking_login = str(os.getenv("PARKING_LOGIN") or "").strip()
    parking_server = str(os.getenv("PARKING_SERVER") or "").strip().lower()
    parking_password = str(os.getenv("PARKING_PASSWORD") or "")
    if login == parking_login and server == parking_server and parking_password:
        return parking_password, PASSWORD_SOURCE_LABELS["parking_env"]

    return "", ""


def _restore_credentials(slot_root: Path) -> tuple[str, str, str, str]:
    parking_login = str(os.getenv("PARKING_LOGIN") or "").strip()
    parking_server = str(os.getenv("PARKING_SERVER") or "").strip()
    for root in _secret_roots(slot_root):
        for path in _slot_config_candidates(root):
            if not parking_login:
                parking_login = _read_ini_value(path, "Login").strip()
            if not parking_server:
                parking_server = _read_ini_value(path, "Server").strip()
            if parking_login and parking_server:
                break
        if parking_login and parking_server:
            break

    parking_password = str(os.getenv("PARKING_PASSWORD") or "")
    if parking_login and parking_server and parking_password:
        runtime_password, runtime_source = _find_local_password(parking_login, parking_server, slot_root)
        if runtime_password:
            return parking_login, parking_server, runtime_password, runtime_source
        return parking_login, parking_server, parking_password, PASSWORD_SOURCE_LABELS["parking_env"]
    password, source = _find_local_password(parking_login, parking_server, slot_root)
    return parking_login, parking_server, password, source


def _child_login(argv: list[str]) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--terminal-path", required=True)
    parser.add_argument("--login", required=True)
    parser.add_argument("--server", required=True)
    parser.add_argument("--timeout-ms", type=int, default=5000)
    parser.add_argument("--trace-path", required=True)
    args = parser.parse_args(argv)

    trace_path = Path(args.trace_path).resolve()
    started = time.monotonic()
    payload: dict[str, Any] = {
        "terminal_path": str(Path(args.terminal_path).resolve()),
        "login": str(args.login),
        "server": str(args.server),
        "phase": "import_metatrader5",
        "started_at": time.time(),
    }
    _write_json(trace_path, payload)

    password = str(os.getenv("ACCOUNT_TEST_PASSWORD") or "")
    if not password:
        payload.update({"ok": False, "phase": "password_missing", "error": "password_missing"})
        _write_json(trace_path, payload)
        print(json.dumps(payload, ensure_ascii=False, default=str), flush=True)
        return 0

    try:
        import MetaTrader5 as mt5
    except Exception as exc:
        payload.update({"ok": False, "phase": "import_metatrader5_failed", "error": f"{type(exc).__name__}:{exc}"})
        _write_json(trace_path, payload)
        print(json.dumps(payload, ensure_ascii=False, default=str), flush=True)
        return 0

    try:
        payload["phase"] = "mt5_initialize"
        _write_json(trace_path, payload)
        init_started = time.monotonic()
        timeout_ms = max(1000, int(args.timeout_ms))
        init_ok = bool(
            mt5.initialize(
                path=str(Path(args.terminal_path).resolve()),
                portable=True,
                timeout=timeout_ms,
            )
        )
        payload["initialize_mode"] = "path_only"
        payload["initialize_pass"] = bool(init_ok)
        payload["initialize_elapsed_ms"] = int((time.monotonic() - init_started) * 1000)
        payload["mt5_last_error"] = str(mt5.last_error())
        if not init_ok:
            payload["phase"] = "mt5_initialize_direct_fallback"
            _write_json(trace_path, payload)
            direct_started = time.monotonic()
            init_ok = bool(
                mt5.initialize(
                    path=str(Path(args.terminal_path).resolve()),
                    login=int(str(args.login).strip()),
                    password=password,
                    server=str(args.server).strip(),
                    portable=True,
                    timeout=timeout_ms,
                )
            )
            payload["initialize_mode"] = "direct_credentials"
            payload["initialize_pass"] = bool(init_ok)
            payload["initialize_elapsed_ms"] = int((time.monotonic() - init_started) * 1000)
            payload["initialize_direct_elapsed_ms"] = int((time.monotonic() - direct_started) * 1000)
            payload["mt5_last_error"] = str(mt5.last_error())
        _write_json(trace_path, payload)
        if not init_ok:
            payload.update({"ok": False, "phase": "mt5_initialize_failed"})
            print(json.dumps(payload, ensure_ascii=False, default=str), flush=True)
            return 0

        payload["phase"] = "mt5_login"
        _write_json(trace_path, payload)
        login_result: dict[str, Any] = {"ok": False, "done": False}

        def _do_login() -> None:
            try:
                login_result["ok"] = bool(
                    mt5.login(
                        int(str(args.login).strip()),
                        password=password,
                        server=str(args.server).strip(),
                    )
                )
            except Exception as exc:
                login_result["error"] = f"{type(exc).__name__}:{exc}"
            finally:
                login_result["done"] = True

        th = threading.Thread(target=_do_login, daemon=True)
        th.start()
        th.join(timeout=max(1.0, float(args.timeout_ms) / 1000.0))
        payload["login_elapsed_ms"] = int((time.monotonic() - init_started) * 1000) - int(payload["initialize_elapsed_ms"])
        if th.is_alive():
            payload["login_pass"] = False
            payload["phase"] = "mt5_login_timeout"
            payload["mt5_last_error"] = str(mt5.last_error())
            payload["ok"] = False
            _write_json(trace_path, payload)
            print(json.dumps(payload, ensure_ascii=False, default=str), flush=True)
            return 0
        payload["login_pass"] = bool(login_result.get("ok"))
        if login_result.get("error"):
            payload["login_error"] = str(login_result["error"])
        payload["mt5_last_error"] = str(mt5.last_error())
        _write_json(trace_path, payload)
        if not payload["login_pass"]:
            payload.update({"ok": False, "phase": "mt5_login_failed"})
            print(json.dumps(payload, ensure_ascii=False, default=str), flush=True)
            return 0

        payload["phase"] = "account_info"
        _write_json(trace_path, payload)
        account_info = mt5.account_info()
        account_payload = dict(account_info._asdict()) if account_info and hasattr(account_info, "_asdict") else {}
        actual_login = str(account_payload.get("login") or "")
        actual_server = str(account_payload.get("server") or "")
        account_ok = bool(actual_login == str(args.login).strip() and actual_server.strip().lower() == str(args.server).strip().lower())
        payload["account_info_pass"] = account_ok
        payload["account_info"] = {
            "login": actual_login,
            "server": actual_server,
            "trade_mode": account_payload.get("trade_mode"),
            "margin_mode": account_payload.get("margin_mode"),
            "trade_allowed": account_payload.get("trade_allowed"),
        }
        payload["mt5_last_error"] = str(mt5.last_error())
        payload["ok"] = bool(payload.get("initialize_pass") and payload.get("login_pass") and payload.get("account_info_pass"))
        payload["phase"] = "completed"
        payload["elapsed_ms"] = int((time.monotonic() - started) * 1000)
        try:
            mt5.shutdown()
        except Exception:
            pass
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
            payload["mt5_last_error"] = str(mt5.last_error())
        except Exception:
            pass
        _write_json(trace_path, payload)
        print(json.dumps(payload, ensure_ascii=False, default=str), flush=True)
        return 0


def _run_child_login(
    *,
    terminal_path: str,
    login: str,
    server: str,
    password: str,
    timeout_sec: float,
    single_call_timeout_ms: int,
    report_prefix: str,
) -> dict[str, Any]:
    repo = _repo_root()
    trace_path = repo / "runner" / "logs" / f"{report_prefix}.trace.json"
    cmd = [
        sys.executable,
        "-m",
        "runner.tools.account_credential_matrix",
        "--child",
        "--terminal-path",
        str(Path(terminal_path).resolve()),
        "--login",
        str(login),
        "--server",
        str(server),
        "--timeout-ms",
        str(max(1000, int(single_call_timeout_ms))),
        "--trace-path",
        str(trace_path),
    ]
    env = os.environ.copy()
    env["ACCOUNT_TEST_PASSWORD"] = password
    started = time.monotonic()
    try:
        completed = subprocess.run(
            cmd,
            cwd=str(repo),
            capture_output=True,
            text=True,
            timeout=max(2.0, float(timeout_sec)),
            check=False,
            env=env,
        )
        stdout = str(completed.stdout or "").strip()
        payload = json.loads(stdout) if stdout else {}
        payload["child_exit_code"] = int(completed.returncode)
    except subprocess.TimeoutExpired:
        trace = _read_json(trace_path) if trace_path.is_file() else {}
        payload = {
            "ok": False,
            "phase": "subprocess_timeout",
            "subprocess_timeout_last_phase": str(trace.get("phase") or ""),
            "mt5_last_error": str(trace.get("mt5_last_error") or ""),
            "initialize_pass": bool(trace.get("initialize_pass")),
            "login_pass": bool(trace.get("login_pass")),
            "account_info_pass": bool(trace.get("account_info_pass")),
            "elapsed_ms": int((time.monotonic() - started) * 1000),
            "child_exit_code": None,
        }
    payload["trace_path"] = str(trace_path)
    return payload


def _classify_result(result: dict[str, Any]) -> tuple[str, str, str]:
    initialize_status = "PASS" if bool(result.get("initialize_pass")) else "FAIL"
    login_status = "PASS" if bool(result.get("login_pass")) else "FAIL"
    account_status = "PASS" if bool(result.get("account_info_pass")) else "FAIL"
    if initialize_status == "PASS" and login_status == "PASS" and account_status == "PASS":
        return initialize_status, login_status, account_status
    return initialize_status, login_status, account_status


def _flatten_note(result: dict[str, Any]) -> str:
    parts: list[str] = []
    phase = str(result.get("phase") or "").strip()
    if phase:
        parts.append(f"phase={phase}")
    if result.get("subprocess_timeout_last_phase"):
        parts.append(f"timeout_phase={result['subprocess_timeout_last_phase']}")
    if result.get("login_error"):
        parts.append(f"login_error={result['login_error']}")
    if result.get("error"):
        parts.append(f"error={result['error']}")
    return "; ".join(parts)


def _record_to_csv_rows(section: str, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    flat: list[dict[str, Any]] = []
    for row in rows:
        flat.append(
            {
                "section": section,
                "account_login": row.get("account_login", ""),
                "server": row.get("server", ""),
                "slot_id": row.get("slot_id", ""),
                "password_source": row.get("password_source", ""),
                "password_present": row.get("password_present", False),
                "initialize": row.get("initialize", ""),
                "login": row.get("login", ""),
                "account_info": row.get("account_info", ""),
                "status": row.get("status", ""),
                "mt5_last_error": row.get("mt5_last_error", ""),
                "pid": row.get("pid"),
                "session": row.get("session"),
                "elapsed_ms": row.get("elapsed_ms"),
                "note": row.get("note", ""),
                "trace_path": row.get("trace_path", ""),
            }
        )
    return flat


def _write_csv(path: Path, rows: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fieldnames = [
        "section",
        "account_login",
        "server",
        "slot_id",
        "password_source",
        "password_present",
        "initialize",
        "login",
        "account_info",
        "status",
        "mt5_last_error",
        "pid",
        "session",
        "elapsed_ms",
        "note",
        "trace_path",
    ]
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        for row in rows:
            writer.writerow(row)


def _restore_slot(
    *,
    terminal_path: str,
    slot_id: str,
    slot_root: Path,
    timeout_sec: float,
    single_call_timeout_ms: int,
) -> dict[str, Any]:
    login, server, password, source = _restore_credentials(slot_root)
    if not (login and server and password):
        return {"ok": False, "reason": "restore_credentials_missing", "password_source": source}
    result = _run_child_login(
        terminal_path=terminal_path,
        login=login,
        server=server,
        password=password,
        timeout_sec=timeout_sec,
        single_call_timeout_ms=single_call_timeout_ms,
        report_prefix=f"account_restore_{slot_id.replace('-', '_')}_{login}",
    )
    result["password_source"] = source
    return result


def _load_slot_record(env: RunnerEnv, slot_id: str) -> Any:
    store = SlotStateStore(env.storage_dir / "slot_registry", env.node_id, "normal")
    return store.load(slot_id.replace("-", "_"))


def _mark_slot_ready(env: RunnerEnv, slot_id: str, reason: str) -> None:
    store = SlotStateStore(env.storage_dir / "slot_registry", env.node_id, "normal")
    record = store.load(slot_id.replace("-", "_"))
    if record is None:
        return
    machine = SlotStateMachine(record, persist=store.save)
    machine.transition(
        SlotState.READY,
        reason=reason,
        error="",
        failure_category="",
        metadata={
            "mt5_liveness": {
                **dict(record.metadata.get("mt5_liveness") or {}),
                "state": "healthy",
                "reason": reason,
            }
        },
    )


def _warm_pool_snapshot(repo: Path, slots: int) -> dict[str, Any]:
    cmd = [sys.executable, "-m", "runner.app.warm_pool_report", "--slots", str(int(slots))]
    completed = subprocess.run(cmd, cwd=str(repo), capture_output=True, text=True, timeout=30, check=False)
    stdout = str(completed.stdout or "").strip()
    if not stdout:
        return {}
    try:
        return json.loads(stdout)
    except Exception:
        return {}


def _push_reconcile(env: RunnerEnv, *, slots: int, reason: str) -> dict[str, Any]:
    repo = _repo_root()
    store = SlotStateStore(env.storage_dir / "slot_registry", env.node_id, "normal")
    records = list(store.load_all(max(10, int(slots))).values())[: int(slots)]
    client = LinuxBackendClient(env)
    if not client.enabled:
        return {"registration_posted": False, "heartbeat_posted": False, "reason": "backend_client_disabled"}
    warm = _warm_pool_snapshot(repo, slots)
    slots_payload = list(warm.get("slots") or [])
    ready = sum(1 for item in slots_payload if str(item.get("slot_state") or "") == "READY")
    degraded = sum(1 for item in slots_payload if str(item.get("slot_state") or "") == "DEGRADED")
    scale_vps = {
        "shift_to_other_vps": degraded > 0,
        "accepting_new_accounts": degraded == 0 and not list(warm.get("missing_slots") or []) and not list(warm.get("out_of_policy_slots") or []),
        "sticky_reuse_only": False,
        "allow_start_on_this_runner": degraded == 0,
        "accepts_new_work": degraded == 0,
        "reason": reason,
    }
    registration_payload = build_runner_registration_payload(
        env=env,
        runner_id=env.node_id,
        runner_profile="normal",
        records=records,
        scale_vps=scale_vps,
    )
    registration_response = client.post_runner_registration(registration_payload)
    heartbeat_payload = {
        "slots_total": int(slots),
        "slots_ready": int(ready),
        "slots_active": sum(1 for item in slots_payload if str(item.get("slot_state") or "") == "ACTIVE"),
        "slots_broken": sum(1 for item in slots_payload if str(item.get("slot_state") or "") == "BROKEN"),
        "running_slots": int(warm.get("running_slots") or 0),
        "missing_slots": list(warm.get("missing_slots") or []),
        "out_of_policy_slots": list(warm.get("out_of_policy_slots") or []),
        "scale_vps": scale_vps,
        "mt5_recovery": {
            "healthy_slots": int(ready),
            "degraded_slots": int(degraded),
            "broken_slots": sum(1 for item in slots_payload if str(item.get("slot_state") or "") == "BROKEN"),
            "recovering_slots": 0,
            "failed_slots": 0,
            "retry_pending_slots": 0,
            "problem_slots": [
                {
                    "slot_id": item.get("slot_id"),
                    "state": item.get("slot_state"),
                    "last_reason": item.get("last_reason"),
                }
                for item in slots_payload
                if str(item.get("slot_state") or "") in {"DEGRADED", "BROKEN"}
            ],
        },
    }
    heartbeat_response = client.post_event(
        RunnerEvent(
            event_type=EventType.HEARTBEAT,
            runner_id=env.node_id,
            payload=heartbeat_payload,
        )
    )
    return {
        "registration_posted": True,
        "heartbeat_posted": True,
        "registration_response": registration_response,
        "heartbeat_response": heartbeat_response,
        "summary": {
            "running_slots": warm.get("running_slots"),
            "ready_slots": ready,
            "degraded_slots": degraded,
            "missing_slots": warm.get("missing_slots"),
            "out_of_policy_slots": warm.get("out_of_policy_slots"),
            "accepts_new_work": bool(scale_vps["accepts_new_work"]),
        },
    }


def _phase_a_row(
    *,
    account: dict[str, str],
    slot_id: str,
    terminal_info: dict[str, Any],
    password_source: str,
    password_present: bool,
    result: dict[str, Any] | None,
    status: str,
    note: str,
) -> dict[str, Any]:
    initialize = "SKIP"
    login = "SKIP"
    account_info = "SKIP"
    mt5_last_error = ""
    elapsed_ms = None
    trace_path = ""
    if result is not None:
        initialize, login, account_info = _classify_result(result)
        mt5_last_error = _mask_last_error(result.get("mt5_last_error"))
        elapsed_ms = result.get("elapsed_ms") or result.get("initialize_elapsed_ms")
        trace_path = str(result.get("trace_path") or "")
    return {
        "account_login": account["login"],
        "server": account["server"],
        "slot_id": slot_id,
        "password_source": password_source,
        "password_present": password_present,
        "initialize": initialize,
        "login": login,
        "account_info": account_info,
        "status": status,
        "mt5_last_error": mt5_last_error,
        "pid": terminal_info.get("pid"),
        "session": terminal_info.get("session_id"),
        "elapsed_ms": elapsed_ms,
        "note": note,
        "trace_path": trace_path,
    }


def _update_tracker(report_json: Path, summary: dict[str, Any]) -> None:
    tracker = _repo_root() / "PRODUCT_HANDOFF_CLEANUP_TRACKER.md"
    if not tracker.is_file():
        return
    lines = [
        "",
        "## Credential Matrix",
        f"- generated_at: `{time.strftime('%Y-%m-%d %H:%M:%S')}`",
        f"- report_json: `{report_json}`",
        f"- valid_accounts: `{', '.join(summary.get('valid_accounts') or []) or 'none'}`",
        f"- invalid_accounts: `{', '.join(summary.get('invalid_accounts') or []) or 'none'}`",
        f"- missing_password_accounts: `{', '.join(summary.get('missing_password_accounts') or []) or 'none'}`",
        f"- slot_runtime_issues: `{', '.join(summary.get('slot_runtime_issues') or []) or 'none'}`",
    ]
    with tracker.open("a", encoding="utf-8") as handle:
        handle.write("\n".join(lines) + "\n")


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Bounded MT5 account credential matrix on one healthy slot.")
    parser.add_argument("--slot-id", default="slot-01")
    parser.add_argument("--slots", default="10")
    parser.add_argument("--timeout-sec", type=float, default=15.0)
    parser.add_argument("--single-call-timeout-ms", type=int, default=5000)
    parser.add_argument("--out-json", default="")
    parser.add_argument("--out-csv", default="")
    parser.add_argument("--child", action="store_true")
    parser.add_argument("--terminal-path", default="")
    parser.add_argument("--login", default="")
    parser.add_argument("--server", default="")
    parser.add_argument("--timeout-ms", type=int, default=5000)
    parser.add_argument("--trace-path", default="")
    return parser.parse_args()


def main() -> int:
    args = _parse_args()
    if args.child:
        child_argv = [
            "--terminal-path",
            args.terminal_path,
            "--login",
            args.login,
            "--server",
            args.server,
            "--timeout-ms",
            str(args.timeout_ms),
            "--trace-path",
            args.trace_path,
        ]
        return _child_login(child_argv)

    load_env()
    ensure_required_env()
    env = RunnerEnv()
    repo = _repo_root()
    current_session_id = _current_process_session_id()
    target_session_id = _policy_target_session_id([repo / "engineer" / "slots"])
    if current_session_id is None or int(current_session_id or 0) <= 0:
        raise SystemExit("account_credential_matrix_requires_interactive_session")
    if target_session_id is not None and not _session_is_allowed(current_session_id, target_session_id):
        raise SystemExit(f"account_credential_matrix_session_mismatch current={current_session_id} target={target_session_id}")

    stamp = time.strftime("%Y%m%d_%H%M%S")
    out_json = Path(args.out_json).resolve() if str(args.out_json).strip() else (repo / "runner" / "logs" / f"account_credential_matrix_{stamp}.json")
    out_csv = Path(args.out_csv).resolve() if str(args.out_csv).strip() else (repo / "runner" / "logs" / f"account_credential_matrix_{stamp}.csv")
    slot_id = str(args.slot_id or "slot-01").strip()
    terminal_path = WorkerManagedMT5Adapter(env).resolve_terminal_path(slot_id)
    terminal_snapshot = _terminal_process_snapshot(terminal_path)
    slot_root = Path(terminal_path).resolve().parent

    phase_a: list[dict[str, Any]] = []
    phase_b: list[dict[str, Any]] = []
    valid_accounts: list[dict[str, str]] = []
    invalid_accounts: list[str] = []
    missing_password_accounts: list[str] = []
    slot_runtime_issues: list[str] = []

    restore_failed = False
    for account in DEFAULT_ACCOUNTS:
        password, password_source = _find_local_password(account["login"], account["server"], slot_root)
        if not password:
            phase_a.append(
                _phase_a_row(
                    account=account,
                    slot_id=slot_id,
                    terminal_info=terminal_snapshot,
                    password_source=password_source,
                    password_present=False,
                    result=None,
                    status="PASSWORD_MISSING",
                    note="no local secure source found; login not attempted",
                )
            )
            missing_password_accounts.append(account["login"])
            continue

        result = _run_child_login(
            terminal_path=terminal_path,
            login=account["login"],
            server=account["server"],
            password=password,
            timeout_sec=float(args.timeout_sec),
            single_call_timeout_ms=int(args.single_call_timeout_ms),
            report_prefix=f"account_credential_{slot_id.replace('-', '_')}_{account['login']}_{stamp}",
        )
        initialize, login_status, account_status = _classify_result(result)
        note = _flatten_note(result)
        status = "FAILED"
        last_error = str(result.get("mt5_last_error") or "")
        if initialize == "PASS" and login_status == "PASS" and account_status == "PASS":
            status = "VALID"
            valid_accounts.append({"login": account["login"], "server": account["server"], "password_source": password_source})
        elif initialize == "PASS" and login_status == "FAIL" and ("authorization failed" in last_error.lower() or "-6" in last_error):
            status = "INVALID_CREDENTIALS"
            invalid_accounts.append(account["login"])
        elif initialize == "FAIL":
            status = "SLOT_RUNTIME_ISSUE"
            slot_runtime_issues.append(f"{slot_id}:{account['login']}")
        else:
            invalid_accounts.append(account["login"])
        phase_a.append(
            _phase_a_row(
                account=account,
                slot_id=slot_id,
                terminal_info=terminal_snapshot,
                password_source=password_source,
                password_present=True,
                result=result,
                status=status,
                note=note,
            )
        )

        restore = _restore_slot(
            terminal_path=terminal_path,
            slot_id=slot_id,
            slot_root=slot_root,
            timeout_sec=float(args.timeout_sec),
            single_call_timeout_ms=int(args.single_call_timeout_ms),
        )
        if not bool(restore.get("ok")):
            restore_failed = True
            slot_runtime_issues.append(f"{slot_id}:restore_failed")
            break

    if not restore_failed:
        for account in valid_accounts[:2]:
            for cross_slot in ("slot-01", "slot-02", "slot-03"):
                cross_terminal = WorkerManagedMT5Adapter(env).resolve_terminal_path(cross_slot)
                cross_root = Path(cross_terminal).resolve().parent
                cross_snapshot = _terminal_process_snapshot(cross_terminal)
                password, password_source = _find_local_password(account["login"], account["server"], cross_root)
                if not password:
                    phase_b.append(
                        _phase_a_row(
                            account=account,
                            slot_id=cross_slot,
                            terminal_info=cross_snapshot,
                            password_source=password_source,
                            password_present=False,
                            result=None,
                            status="PASSWORD_MISSING",
                            note="cross-check skipped: password missing",
                        )
                    )
                    continue
                result = _run_child_login(
                    terminal_path=cross_terminal,
                    login=account["login"],
                    server=account["server"],
                    password=password,
                    timeout_sec=float(args.timeout_sec),
                    single_call_timeout_ms=int(args.single_call_timeout_ms),
                    report_prefix=f"account_crosscheck_{cross_slot.replace('-', '_')}_{account['login']}_{stamp}",
                )
                initialize, login_status, account_status = _classify_result(result)
                status = "VALID" if initialize == "PASS" and login_status == "PASS" and account_status == "PASS" else "FAILED"
                phase_b.append(
                    _phase_a_row(
                        account=account,
                        slot_id=cross_slot,
                        terminal_info=cross_snapshot,
                        password_source=password_source,
                        password_present=True,
                        result=result,
                        status=status,
                        note=_flatten_note(result),
                    )
                )
                restore = _restore_slot(
                    terminal_path=cross_terminal,
                    slot_id=cross_slot,
                    slot_root=cross_root,
                    timeout_sec=float(args.timeout_sec),
                    single_call_timeout_ms=int(args.single_call_timeout_ms),
                )
                if status == "VALID" and cross_slot in {"slot-02", "slot-03"}:
                    _mark_slot_ready(env, cross_slot, "credential_matrix_crosscheck_passed")
                if not bool(restore.get("ok")):
                    slot_runtime_issues.append(f"{cross_slot}:restore_failed")
                    break

    warm_after = _warm_pool_snapshot(repo, int(args.slots))
    reconcile = _push_reconcile(env, slots=int(args.slots), reason="credential_matrix_phase_complete")

    summary = {
        "valid_accounts": sorted({item["login"] for item in valid_accounts}),
        "invalid_accounts": sorted(set(invalid_accounts)),
        "missing_password_accounts": sorted(set(missing_password_accounts)),
        "slot_runtime_issues": sorted(set(slot_runtime_issues)),
    }
    payload = {
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "slot_id": slot_id,
        "session_id": current_session_id,
        "target_session_id": target_session_id,
        "terminal_path": str(Path(terminal_path).resolve()),
        "terminal_snapshot": terminal_snapshot,
        "phase_a": phase_a,
        "phase_b": phase_b,
        "warm_pool_after": {
            "running_slots": warm_after.get("running_slots"),
            "ready_slots": sum(1 for item in list(warm_after.get("slots") or []) if str(item.get("slot_state") or "") == "READY"),
            "degraded_slots": sum(1 for item in list(warm_after.get("slots") or []) if str(item.get("slot_state") or "") == "DEGRADED"),
            "missing_slots": warm_after.get("missing_slots"),
            "out_of_policy_slots": warm_after.get("out_of_policy_slots"),
        },
        "reconcile": reconcile,
        "summary": summary,
    }
    _write_json(out_json, payload)
    csv_rows = _record_to_csv_rows("phase_a", phase_a) + _record_to_csv_rows("phase_b", phase_b)
    _write_csv(out_csv, csv_rows)
    _update_tracker(out_json, summary)
    print(json.dumps({"ok": True, "report_json": str(out_json), "report_csv": str(out_csv), **summary}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
