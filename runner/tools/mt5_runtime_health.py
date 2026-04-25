from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any

try:
    import psutil
except ImportError:  # pragma: no cover
    psutil = None

from runner.app.runner_live_status import _current_process_session_id, _policy_target_session_id, _session_is_allowed
from runner.app.shared.config import RunnerEnv, ensure_required_env, load_env
from runner.models.slot_contract import slot_storage_id
from runner.mt5_adapter.worker_managed import WorkerManagedMT5Adapter


EXPECTED_PARKING_LOGIN = "415572012"
EXPECTED_PARKING_SERVER = "Exness-MT5Trial14"


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2, default=str), encoding="utf-8")


def _normalize_slot_ids(values: list[str]) -> list[str]:
    if not values:
        return [f"slot_{i:02d}" for i in range(1, 16)]
    out: list[str] = []
    for value in values:
        for item in str(value or "").replace(",", " ").split():
            if item.strip():
                out.append(slot_storage_id(item.strip()))
    return out or [f"slot_{i:02d}" for i in range(1, 16)]


def _public_slot_id(slot_id: str) -> str:
    return slot_storage_id(slot_id).replace("_", "-")


def _safe_read_json(path: Path) -> dict[str, Any]:
    try:
        if path.is_file():
            return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}
    return {}


def _read_shared_bytes(path: Path, *, max_bytes: int | None = None) -> bytes:
    if not path.is_file():
        return b""
    try:
        raw = path.read_bytes()
        return raw[-max_bytes:] if max_bytes and len(raw) > max_bytes else raw
    except OSError:
        pass

    if sys.platform != "win32":
        return b""

    try:
        import ctypes
        import msvcrt

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        generic_read = 0x80000000
        share_read = 0x00000001
        share_write = 0x00000002
        share_delete = 0x00000004
        open_existing = 3
        file_attribute_normal = 0x00000080
        invalid_handle = ctypes.c_void_p(-1).value

        handle = kernel32.CreateFileW(
            str(path),
            generic_read,
            share_read | share_write | share_delete,
            None,
            open_existing,
            file_attribute_normal,
            None,
        )
        if handle == invalid_handle:
            return b""
        fd: int | None = None
        try:
            fd = msvcrt.open_osfhandle(handle, os.O_RDONLY)
            handle = 0
            with os.fdopen(fd, "rb", closefd=True) as fp:
                if max_bytes:
                    fp.seek(0, os.SEEK_END)
                    size = fp.tell()
                    fp.seek(max(0, size - max_bytes), os.SEEK_SET)
                return fp.read()
        finally:
            if handle:
                kernel32.CloseHandle(handle)
    except Exception:
        return b""


def _decode_text(raw: bytes) -> tuple[str, str]:
    if not raw:
        return "", ""
    if raw.startswith(b"\xff\xfe") or raw[:4096].count(b"\x00") > max(8, len(raw[:4096]) // 8):
        try:
            return raw.decode("utf-16le", errors="ignore"), "utf-16le"
        except Exception:
            pass
    if raw.startswith(b"\xef\xbb\xbf"):
        try:
            return raw.decode("utf-8-sig", errors="ignore"), "utf-8-sig"
        except Exception:
            pass
    for encoding in ("utf-8", "cp1252"):
        try:
            return raw.decode(encoding, errors="ignore"), encoding
        except Exception:
            continue
    return raw.decode("utf-8", errors="ignore"), "utf-8-ignore"


def _read_ini_text(path: Path) -> str:
    return _decode_text(_read_shared_bytes(path))[0]


def _ini_value(text: str, key: str) -> str:
    prefix = f"{key}="
    for raw in str(text or "").splitlines():
        line = raw.strip()
        if line.startswith(prefix):
            return line.partition("=")[2].strip()
    return ""


def _config_summary(slot_dir: Path) -> dict[str, Any]:
    config_path = slot_dir / "config" / "config.ini"
    common_path = slot_dir / "config" / "common.ini"
    terminal_path = slot_dir / "config" / "terminal.ini"
    cfg = _read_ini_text(config_path)
    common = _read_ini_text(common_path)
    terminal = _read_ini_text(terminal_path)
    servers = slot_dir / "config" / "servers.dat"
    return {
        "config_ini_exists": config_path.is_file(),
        "login": _ini_value(cfg, "Login"),
        "server": _ini_value(cfg, "Server"),
        "autoconnect": _ini_value(cfg, "AutoConnect"),
        "password": "<present>" if _ini_value(cfg, "Password") else "<empty>",
        "experts_enabled": _ini_value(cfg, "ExpertsEnable") or _ini_value(cfg, "Enabled"),
        "allow_live_trading": _ini_value(cfg, "AllowLiveTrading"),
        "common_server": _ini_value(common, "Server"),
        "common_autoconnect": _ini_value(common, "AutoConnect"),
        "terminal_last_scan_server": _ini_value(terminal, "LastScanServer"),
        "servers_dat_exists": servers.is_file(),
        "servers_dat_length": servers.stat().st_size if servers.is_file() else 0,
    }


def _terminal_processes(terminal: Path) -> list[dict[str, Any]]:
    if psutil is None:
        return []
    target = str(terminal.resolve()).lower()
    rows: list[dict[str, Any]] = []
    for proc in psutil.process_iter(attrs=["pid", "exe", "cmdline"]):
        try:
            exe = str(proc.info.get("exe") or "").lower()
            if exe != target:
                continue
            rows.append(
                {
                    "pid": int(proc.info.get("pid") or 0),
                    "session_id": proc.pid and _pid_session_id(int(proc.info.get("pid") or 0)),
                    "cmdline": " ".join(proc.info.get("cmdline") or []),
                }
            )
        except (psutil.NoSuchProcess, psutil.AccessDenied, ValueError, TypeError):
            continue
    return rows


def _pid_session_id(pid: int) -> int | None:
    try:
        import ctypes

        sid = ctypes.c_ulong()
        ok = ctypes.windll.kernel32.ProcessIdToSessionId(ctypes.c_ulong(int(pid)), ctypes.byref(sid))
        return int(sid.value) if ok else None
    except Exception:
        return None


def _today_log(slot_dir: Path) -> Path:
    return slot_dir / "logs" / f"{datetime.now().strftime('%Y%m%d')}.log"


def _log_evidence(slot_dir: Path) -> dict[str, Any]:
    log_path = _today_log(slot_dir)
    text, encoding = _decode_text(_read_shared_bytes(log_path, max_bytes=512_000))
    lines = text.splitlines()

    def last_contains(pattern: str) -> str:
        pattern_lower = pattern.lower()
        for line in reversed(lines):
            if pattern_lower in line.lower():
                return line
        return ""

    auth = last_contains("authorized on Exness-MT5Trial14")
    sync = last_contains("terminal synchronized with Exness Technologies")
    metaquotes = last_contains("started for MetaQuotes Ltd.")
    auth_failed = last_contains("authorization failed")
    return {
        "log_path": str(log_path),
        "log_exists": log_path.is_file(),
        "log_encoding": encoding,
        "authorized_exness": bool(auth),
        "authorized_line": auth,
        "synchronized_exness": bool(sync),
        "synchronized_line": sync,
        "metaquotes_started_line": metaquotes,
        "authorization_failed_line": auth_failed,
        "open_account_popup_risk": not bool(sync),
        "reconnect_loop_risk": bool(auth_failed),
    }


def _run_attach_probe(slot_id: str, timeout_sec: float, single_call_timeout_ms: int) -> dict[str, Any]:
    started = time.monotonic()
    cmd = [
        sys.executable,
        "-m",
        "runner.tools.mt5_attach_probe",
        "--slot-id",
        _public_slot_id(slot_id),
        "--timeout-sec",
        str(float(timeout_sec)),
        "--single-call-timeout-ms",
        str(int(single_call_timeout_ms)),
    ]
    try:
        completed = subprocess.run(
            cmd,
            cwd=str(Path(__file__).resolve().parents[2]),
            capture_output=True,
            text=True,
            timeout=max(1.0, float(timeout_sec) + 5.0),
            check=False,
        )
        stdout = str(completed.stdout or "").strip()
        payload = json.loads(stdout) if stdout.startswith("{") else {}
        return {
            "ran": True,
            "ok": bool(payload.get("ok")),
            "exit_code": int(completed.returncode),
            "elapsed_ms": int((time.monotonic() - started) * 1000),
            "phase": payload.get("phase"),
            "last_phase": payload.get("subprocess_timeout_last_phase"),
            "mt5_last_error": payload.get("mt5_last_error"),
            "report": payload,
        }
    except subprocess.TimeoutExpired:
        return {
            "ran": True,
            "ok": False,
            "exit_code": None,
            "elapsed_ms": int((time.monotonic() - started) * 1000),
            "phase": "attach_probe_parent_timeout",
            "last_phase": "",
        }


def _slot_registry(env: RunnerEnv, slot_id: str) -> dict[str, Any]:
    record = _safe_read_json(env.storage_dir / "slot_registry" / f"{slot_storage_id(slot_id)}.json")
    binding = record.get("binding") if isinstance(record.get("binding"), dict) else {}
    metadata = record.get("metadata") if isinstance(record.get("metadata"), dict) else {}
    return {
        "state": record.get("state") or "",
        "sticky_account_id": record.get("sticky_account_id") or "",
        "active_account_id": binding.get("account_id") or "",
        "active_deployment_id": binding.get("deployment_id") or "",
        "parking_state": metadata.get("parking_state") or "",
        "parking_login": metadata.get("parking_login") or "",
        "parking_is_sticky_owner": metadata.get("parking_is_sticky_owner"),
        "parking_allow_trading": metadata.get("parking_allow_trading"),
        "last_error": record.get("last_error") or "",
    }


def _slot_health(
    env: RunnerEnv,
    slot_id: str,
    *,
    target_session_id: int | None,
    run_probe: bool,
    timeout_sec: float,
    single_call_timeout_ms: int,
) -> dict[str, Any]:
    adapter = WorkerManagedMT5Adapter(env)
    terminal = Path(adapter.resolve_terminal_path(slot_storage_id(slot_id))).resolve()
    slot_dir = terminal.parent
    processes = _terminal_processes(terminal)
    sessions = sorted({p.get("session_id") for p in processes})
    registry = _slot_registry(env, slot_id)
    config = _config_summary(slot_dir)
    log = _log_evidence(slot_dir)
    process_ok = len(processes) == 1
    session_ok = bool(processes) and all(_session_is_allowed(p.get("session_id"), target_session_id) for p in processes)
    terminal_path_ok = terminal.is_file()
    state = str(registry.get("state") or "").upper()
    registry_ready = state == "READY"
    sticky_present = bool(str(registry.get("sticky_account_id") or "").strip())
    active_present = bool(str(registry.get("active_account_id") or "").strip())
    parking_expected = not sticky_present and not active_present
    parking_contract_ok = not bool(registry.get("parking_is_sticky_owner")) and not bool(registry.get("parking_allow_trading"))
    parking_config_ok = (
        str(config.get("login") or "") == EXPECTED_PARKING_LOGIN
        and str(config.get("server") or "").lower() == EXPECTED_PARKING_SERVER.lower()
    )
    parking_log_ok = (
        bool(log.get("authorized_exness"))
        and bool(log.get("synchronized_exness"))
    )
    broker_seed_ok = (not parking_expected) or (parking_config_ok and parking_log_ok)
    attach_probe = (
        _run_attach_probe(slot_id, timeout_sec, single_call_timeout_ms)
        if run_probe
        else {"ran": False, "ok": None}
    )
    attach_ok = bool(attach_probe.get("ok")) if run_probe else False
    active_mismatch = bool(registry.get("active_account_id")) and str(registry.get("active_account_id")) != str(
        registry.get("sticky_account_id") or registry.get("active_account_id")
    )
    runtime_ready = (
        process_ok
        and session_ok
        and terminal_path_ok
        and registry_ready
        and broker_seed_ok
        and not bool(log.get("open_account_popup_risk"))
        and not bool(log.get("reconnect_loop_risk"))
        and not active_mismatch
        and (attach_ok if run_probe else True)
    )
    return {
        "slot_id": slot_storage_id(slot_id),
        "public_slot_id": _public_slot_id(slot_id),
        "terminal_path": str(terminal),
        "processes": processes,
        "process_ok": process_ok,
        "session_ids": sessions,
        "target_session_id": target_session_id,
        "session_ok": session_ok,
        "terminal_path_ok": terminal_path_ok,
        "registry": registry,
        "config": config,
        "log": log,
        "parking_contract_ok": parking_contract_ok,
        "parking_expected": parking_expected,
        "parking_config_ok": parking_config_ok,
        "parking_log_ok": parking_log_ok,
        "broker_seed_ok": broker_seed_ok,
        "attach_probe": attach_probe,
        "registry_ready": registry_ready,
        "runtime_ready": runtime_ready,
        "skip_reason": _skip_reason(
            process_ok=process_ok,
            session_ok=session_ok,
            terminal_path_ok=terminal_path_ok,
            registry_ready=registry_ready,
            state=state,
            broker_seed_ok=broker_seed_ok,
            parking_expected=parking_expected,
            parking_config_ok=parking_config_ok,
            parking_log_ok=parking_log_ok,
            log=log,
            run_probe=run_probe,
            attach_ok=attach_ok,
            active_mismatch=active_mismatch,
        ),
    }


def _skip_reason(
    *,
    process_ok: bool,
    session_ok: bool,
    terminal_path_ok: bool,
    registry_ready: bool,
    state: str,
    broker_seed_ok: bool,
    parking_expected: bool,
    parking_config_ok: bool,
    parking_log_ok: bool,
    log: dict[str, Any],
    run_probe: bool,
    attach_ok: bool,
    active_mismatch: bool,
) -> str:
    if not terminal_path_ok:
        return "terminal_missing"
    if not process_ok:
        return "terminal_process_count_not_one"
    if not session_ok:
        return "terminal_wrong_session"
    if not registry_ready:
        return f"registry_state_{state.lower() or 'unknown'}"
    if not broker_seed_ok:
        if parking_expected and not parking_config_ok:
            return "parking_config_missing_or_wrong"
        if parking_expected and not parking_log_ok:
            return "parking_log_not_authorized_or_not_synchronized"
        return "broker_seed_missing_or_not_authorized"
    if bool(log.get("open_account_popup_risk")):
        return "open_account_popup_or_no_sync_evidence"
    if bool(log.get("reconnect_loop_risk")):
        return "reconnect_or_authorization_failure"
    if active_mismatch:
        return "active_binding_mismatch"
    if run_probe and not attach_ok:
        return "attach_probe_failed"
    return ""


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="MT5 warm slot runtime health and attach stress probe.")
    parser.add_argument("--slot-id", default="", help="Single slot alias for --slots, e.g. slot-03.")
    parser.add_argument("--slots", nargs="*", default=[])
    parser.add_argument("--all-slots", action="store_true")
    parser.add_argument("--probe", action="store_true", help="Run bounded mt5_attach_probe for each selected slot.")
    parser.add_argument("--rounds", type=int, default=1)
    parser.add_argument("--timeout-sec", type=float, default=15.0)
    parser.add_argument("--single-call-timeout-ms", type=int, default=5000)
    parser.add_argument("--out", default="")
    return parser.parse_args()


def main() -> int:
    args = _parse_args()
    load_env()
    ensure_required_env()
    env = RunnerEnv()
    requested_slots = list(args.slots or [])
    if str(args.slot_id or "").strip():
        requested_slots.append(str(args.slot_id).strip())
    selected = _normalize_slot_ids([] if args.all_slots else requested_slots)
    current_session_id = _current_process_session_id()
    slots_root = Path(getattr(env, "mt5_instances_dir", "") or Path(__file__).resolve().parents[2] / "engineer" / "slots")
    target_session_id = _policy_target_session_id([slots_root])
    if args.probe and (current_session_id is None or not _session_is_allowed(current_session_id, target_session_id)):
        payload = {
            "ok": False,
            "phase": "session_rejected",
            "error": "probe_requires_interactive_target_session",
            "current_session_id": current_session_id,
            "target_session_id": target_session_id,
        }
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 2

    rounds = max(1, int(args.rounds or 1))
    all_rounds: list[dict[str, Any]] = []
    started = time.monotonic()
    for round_index in range(1, rounds + 1):
        slots = [
            _slot_health(
                env,
                slot_id,
                target_session_id=target_session_id,
                run_probe=bool(args.probe),
                timeout_sec=float(args.timeout_sec),
                single_call_timeout_ms=int(args.single_call_timeout_ms),
            )
            for slot_id in selected
        ]
        all_rounds.append({"round": round_index, "slots": slots})

    last_slots = all_rounds[-1]["slots"] if all_rounds else []
    summary = {
        "selected_slots": selected,
        "rounds": rounds,
        "current_session_id": current_session_id,
        "target_session_id": target_session_id,
        "probe_enabled": bool(args.probe),
        "running_slots": sum(1 for s in last_slots if s.get("process_ok")),
        "session_ok_slots": sum(1 for s in last_slots if s.get("session_ok")),
        "broker_seed_ok_slots": sum(1 for s in last_slots if s.get("broker_seed_ok")),
        "parking_contract_ok_slots": sum(1 for s in last_slots if s.get("parking_contract_ok")),
        "parking_expected_slots": sum(1 for s in last_slots if s.get("parking_expected")),
        "parking_config_ok_slots": sum(1 for s in last_slots if s.get("parking_config_ok")),
        "parking_log_ok_slots": sum(1 for s in last_slots if s.get("parking_log_ok")),
        "registry_ready_slots": sum(1 for s in last_slots if s.get("registry_ready")),
        "state_counts": {
            state: sum(1 for s in last_slots if str((s.get("registry") or {}).get("state") or "").upper() == state)
            for state in sorted({str((s.get("registry") or {}).get("state") or "").upper() for s in last_slots})
        },
        "attach_probe_pass_slots": sum(1 for s in last_slots if (s.get("attach_probe") or {}).get("ok") is True),
        "runtime_ready_slots": sum(1 for s in last_slots if s.get("runtime_ready")),
        "failed_slots": [
            {"slot_id": s.get("slot_id"), "reason": s.get("skip_reason")}
            for s in last_slots
            if not s.get("runtime_ready")
        ],
        "elapsed_ms": int((time.monotonic() - started) * 1000),
    }
    payload = {"ok": not summary["failed_slots"], "summary": summary, "round_results": all_rounds, "finished_at": time.time()}
    out = Path(args.out).resolve() if str(args.out or "").strip() else (env.logs_dir / "mt5_runtime_health_report.json")
    _write_json(out, payload)
    print(json.dumps(payload, ensure_ascii=False, indent=2, default=str))
    return 0 if payload["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
