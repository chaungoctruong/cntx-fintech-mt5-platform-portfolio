from __future__ import annotations

import argparse
import ctypes
import json
import os
import sys
import time
from pathlib import Path
from typing import Any

try:
    import psutil
except ImportError:
    psutil = None

APP = Path(__file__).resolve().parent
if str(APP) not in sys.path:
    sys.path.insert(0, str(APP))

try:
    from interactive_prewarm import _default_slots_root, _selected_slot_names
    from runner_live_status import _pid_session_id, _policy_target_session_id, _session_is_allowed
    from session_shards import current_report_suffix, current_shard_name, suffixed_path
    from shared.config import RunnerEnv, ensure_required_env, load_env
    from shared.event_contract import normalize_slot_id as _normalize_slot_id
except Exception:
    from runner.app.interactive_prewarm import _default_slots_root, _selected_slot_names
    from runner.app.runner_live_status import _pid_session_id, _policy_target_session_id, _session_is_allowed
    from runner.app.session_shards import current_report_suffix, current_shard_name, suffixed_path
    from runner.app.shared.config import RunnerEnv, ensure_required_env, load_env
    from runner.app.shared.event_contract import normalize_slot_id as _normalize_slot_id

from runner.models.slot_contract import slot_storage_id
from runner.slot_manager.state_store import SlotStateStore

_BLOCKING_UI_TITLE_MARKERS = (
    "open an account",
    "find your company",
    "list of companies",
    "login to trade account",
    "authorization",
)

_NETTING_ACCOUNT_TITLE_MARKERS = (
    " - netting -",
    " - netting",
    "netting -",
    " - nesting -",
    " - nesting",
    "nesting -",
)


def _runner_profile() -> str:
    return str(os.getenv("RUNNER_PROFILE_CLASS", "normal") or "normal").strip().lower() or "normal"


def _report_path(report_suffix: str = "") -> Path:
    return suffixed_path((APP.parents[1] / "logs" / "warm_pool_report.json").resolve(), report_suffix)


def _active_jobs_by_slot(env: RunnerEnv) -> dict[str, dict[str, Any]]:
    mapping: dict[str, dict[str, Any]] = {}
    for path in sorted(env.active_jobs_dir().glob("*.json")):
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            continue
        slot_id = slot_storage_id(_normalize_slot_id(payload.get("slot_id")))
        if not slot_id:
            continue
        mapping[slot_id] = payload if isinstance(payload, dict) else {}
    return mapping


def _coerce_pid(value: object) -> int:
    try:
        pid = int(value or 0)
    except Exception:
        return 0
    return pid if pid > 0 else 0


def _process_exists(pid: int) -> bool:
    if pid <= 0:
        return False
    if psutil is None:
        return True
    try:
        return bool(psutil.pid_exists(pid))
    except Exception:
        return True


def _window_titles_for_pid(pid: int) -> list[str]:
    if os.name != "nt" or pid <= 0:
        return []
    try:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        titles: list[str] = []
        EnumWindows = user32.EnumWindows
        EnumWindowsProc = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
        GetWindowTextLengthW = user32.GetWindowTextLengthW
        GetWindowTextW = user32.GetWindowTextW
        GetWindowThreadProcessId = user32.GetWindowThreadProcessId

        def _collect(hwnd: int) -> None:
            target_pid = ctypes.c_ulong()
            GetWindowThreadProcessId(hwnd, ctypes.byref(target_pid))
            if int(target_pid.value or 0) != int(pid):
                return
            length = int(GetWindowTextLengthW(hwnd) or 0)
            if length <= 0:
                return
            buffer = ctypes.create_unicode_buffer(length + 1)
            GetWindowTextW(hwnd, buffer, length + 1)
            title = str(buffer.value or "").strip()
            if title and title not in titles:
                titles.append(title)

        @EnumWindowsProc
        def _callback(hwnd, _lparam):
            _collect(int(hwnd))
            return True

        EnumWindows(_callback, None)
        return titles
    except Exception:
        return []


def _blocking_ui_for_pid(pid: int) -> dict[str, Any]:
    if str(os.getenv("MT5_BLOCKING_UI_DETECTION_ENABLED", "1")).strip().lower() not in ("1", "true", "yes", "on"):
        return {"blocked": False, "reason": "", "title": "", "titles": []}
    titles = _window_titles_for_pid(pid)
    for title in titles:
        lowered = title.strip().lower()
        if any(marker in lowered for marker in _BLOCKING_UI_TITLE_MARKERS):
            reason = "mt5_account_wizard_open" if "account" in lowered or "company" in lowered else "mt5_blocking_dialog_open"
            return {"blocked": True, "reason": reason, "title": title, "titles": titles}
    return {"blocked": False, "reason": "", "title": "", "titles": titles}


def _netting_account_for_pid(pid: int, titles: list[str] | None = None) -> dict[str, Any]:
    if str(os.getenv("MT5_WARM_REJECT_NETTING_ACCOUNT", "1")).strip().lower() not in ("1", "true", "yes", "on"):
        return {"blocked": False, "reason": "", "title": ""}
    effective_titles = titles if titles is not None else _window_titles_for_pid(pid)
    for title in effective_titles:
        lowered = title.strip().lower()
        if any(marker in lowered for marker in _NETTING_ACCOUNT_TITLE_MARKERS):
            return {
                "blocked": True,
                "reason": "mt5_warm_seed_account_netting",
                "title": title,
            }
    return {"blocked": False, "reason": "", "title": ""}


def _active_job_pids(payload: dict[str, Any]) -> list[int]:
    pids: list[int] = []
    for key in ("pid", "worker_pid", "interactive_worker_pid", "adapter_pid"):
        pid = _coerce_pid(payload.get(key))
        if pid and pid not in pids:
            pids.append(pid)
    return pids


def _active_job_blocks_warm_slot(payload: dict[str, Any]) -> bool:
    if not payload:
        return False
    pids = _active_job_pids(payload)
    if any(_process_exists(pid) for pid in pids):
        return True

    runtime_state = str(payload.get("runtime_state") or "").strip().lower()
    if runtime_state.startswith("fatal_") or runtime_state in {"detaching", "detached", "stopping", "stopped"}:
        return False
    if runtime_state in {"interactive_mt5_pending", "queued_by_runner_manager"}:
        return False
    return False


def _runner_terminal_processes(slots_root: Path) -> dict[str, Any]:
    found: dict[str, dict[str, Any]] = {}
    out_of_policy: list[dict[str, Any]] = []
    target_session_id = _policy_target_session_id([slots_root])
    if psutil is None:
        return {
            "allowed": found,
            "out_of_policy": out_of_policy,
            "target_session_id": target_session_id,
        }
    prefix = str(slots_root.resolve()).lower()
    for proc in psutil.process_iter(attrs=["pid", "name", "exe", "create_time", "memory_info"]):
        try:
            name = str(proc.info.get("name") or "").lower()
            exe = str(proc.info.get("exe") or "")
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
        if name != "terminal64.exe" or not exe:
            continue
        lowered = exe.lower()
        if not lowered.startswith(prefix + "\\"):
            continue
        slot_name = ""
        try:
            slot_name = Path(exe).resolve().parent.name.lower()
        except Exception:
            continue
        try:
            mem = proc.memory_full_info()
        except Exception:
            try:
                mem = proc.memory_info()
            except Exception:
                mem = None
        rss_mb = float(getattr(mem, "rss", 0) or 0) / (1024.0 * 1024.0)
        private_mb = float(getattr(mem, "private", getattr(mem, "uss", 0)) or 0) / (1024.0 * 1024.0)
        item = {
            "slot_id": slot_name,
            "pid": int(proc.info.get("pid") or 0),
            "path": exe,
            "rss_mb": round(rss_mb, 2),
            "private_mb": round(private_mb, 2),
            "create_time": float(proc.info.get("create_time") or 0.0),
            "uptime_sec": round(max(0.0, time.time() - float(proc.info.get("create_time") or time.time())), 1),
            "session_id": _pid_session_id(int(proc.info.get("pid") or 0)),
        }
        if not _session_is_allowed(item["session_id"], target_session_id):
            item["policy_reason"] = (
                "session_0_forbidden"
                if int(item.get("session_id") or 0) == 0
                else "session_mismatch"
            )
            out_of_policy.append(item)
            continue
        found[slot_name] = item
    return {
        "allowed": found,
        "out_of_policy": out_of_policy,
        "target_session_id": target_session_id,
    }


def build_report(env: RunnerEnv, *, slots: int, slot_ids: str = "", shard_name: str = "", report_suffix: str = "") -> dict[str, Any]:
    slots_root = _default_slots_root(env)
    effective_slot_ids = str(slot_ids or ",".join(list(getattr(env, "session_shard_slot_ids", []) or [])))
    selected = _selected_slot_names(int(env.max_slots), int(slots), effective_slot_ids)
    active_jobs = _active_jobs_by_slot(env)
    state_store = SlotStateStore(env.storage_dir / "slot_registry", env.node_id, _runner_profile())
    records = {slot_storage_id(record.slot_id): record for record in state_store.iter_records()}
    terminals_payload = _runner_terminal_processes(slots_root)
    terminals = dict(terminals_payload.get("allowed") or {})
    out_of_policy = list(terminals_payload.get("out_of_policy") or [])
    target_session_id = terminals_payload.get("target_session_id")

    slot_rows: list[dict[str, Any]] = []
    total_rss_mb = 0.0
    total_private_mb = 0.0
    running_count = 0
    missing_slots: list[str] = []

    for slot_name in selected:
        record = records.get(slot_name)
        terminal = terminals.get(slot_name)
        active_job = active_jobs.get(slot_name) or {}
        active_job_present = bool(active_job)
        active_job_blocks = _active_job_blocks_warm_slot(active_job)
        active_job_pids = _active_job_pids(active_job)
        active_job_runtime_state = str(active_job.get("runtime_state") or "").strip()
        terminal_pid = int((terminal or {}).get("pid") or 0)
        ui_status = _blocking_ui_for_pid(terminal_pid) if terminal_pid else {"blocked": False, "reason": "", "title": "", "titles": []}
        ui_blocked = bool(ui_status.get("blocked"))
        account_mode_status = _netting_account_for_pid(terminal_pid, list(ui_status.get("titles") or [])) if terminal_pid else {"blocked": False, "reason": "", "title": ""}
        account_mode_blocked = bool(account_mode_status.get("blocked"))
        has_binding = bool(record.binding) if record else False
        terminal_process_running = bool(terminal)
        idle_warm_terminal_blocked = (ui_blocked or account_mode_blocked) and not active_job_blocks and not has_binding
        terminal_usable = terminal_process_running and not idle_warm_terminal_blocked
        row = {
            "slot_id": slot_name,
            "running": terminal_usable,
            "terminal_process_running": terminal_process_running,
            "pid": terminal_pid,
            "path": str((terminal or {}).get("path") or (slots_root / slot_name / "terminal64.exe")),
            "rss_mb": float((terminal or {}).get("rss_mb") or 0.0),
            "private_mb": float((terminal or {}).get("private_mb") or 0.0),
            "uptime_sec": float((terminal or {}).get("uptime_sec") or 0.0),
            "slot_state": record.state.value if record else "",
            "has_binding": has_binding,
            "active_job": active_job_blocks,
            "active_job_present": active_job_present,
            "active_job_stale": active_job_present and not active_job_blocks,
            "active_job_runtime_state": active_job_runtime_state,
            "active_job_pid": active_job_pids[0] if active_job_pids else 0,
            "active_job_pids": active_job_pids,
            "ui_blocked": ui_blocked,
            "ui_block_reason": str(ui_status.get("reason") or ""),
            "ui_dialog_title": str(ui_status.get("title") or ""),
            "account_mode_blocked": account_mode_blocked,
            "account_mode_reason": str(account_mode_status.get("reason") or ""),
            "terminal_window_title": str(account_mode_status.get("title") or ""),
            "account_id": str((record.binding.account_id if record and record.binding else "") or (active_job.get("account_id") if active_job_blocks else "") or ""),
            "deployment_id": str((record.binding.deployment_id if record and record.binding else "") or (active_job.get("deployment_id") if active_job_blocks else "") or ""),
            "last_reason": str(record.last_reason if record else ""),
            "mode": "active" if active_job_blocks or (record and record.binding) else "warm",
        }
        if row["running"]:
            running_count += 1
            total_rss_mb += row["rss_mb"]
            total_private_mb += row["private_mb"]
        else:
            missing_slots.append(slot_name)
        slot_rows.append(row)

    payload: dict[str, Any] = {
        "runner_id": env.node_id,
        "shard_name": current_shard_name(shard_name),
        "report_suffix": current_report_suffix(report_suffix),
        "slots_root": str(slots_root),
        "target_session_id": target_session_id,
        "requested_slots": len(selected),
        "requested_slot_ids": list(selected),
        "running_slots": running_count,
        "missing_slots": missing_slots,
        "missing_count": len(missing_slots),
        "out_of_policy_slots": sorted(
            {
                str(item.get("slot_id") or "").strip()
                for item in out_of_policy
                if str(item.get("slot_id") or "").strip()
            }
        ),
        "out_of_policy_terminals": out_of_policy,
        "total_rss_mb": round(total_rss_mb, 2),
        "total_private_mb": round(total_private_mb, 2),
        "average_rss_mb": round((total_rss_mb / running_count), 2) if running_count else 0.0,
        "average_private_mb": round((total_private_mb / running_count), 2) if running_count else 0.0,
        "slots": slot_rows,
        "generated_at": time.time(),
    }
    if psutil is not None:
        try:
            vm = psutil.virtual_memory()
            payload["system_memory"] = {
                "total_gb": round(float(vm.total) / (1024.0 ** 3), 2),
                "available_gb": round(float(vm.available) / (1024.0 ** 3), 2),
                "used_percent": round(float(vm.percent), 2),
            }
        except Exception:
            pass
    return payload


def main() -> int:
    load_env()
    ensure_required_env()
    env = RunnerEnv()

    parser = argparse.ArgumentParser(description="Report RAM/process footprint for runner-owned warm MT5 terminals.")
    parser.add_argument("--slots", type=int, default=int(env.max_slots), help="Number of slots to report.")
    parser.add_argument("--slot-ids", default="", help="Comma-separated explicit slot ids, e.g. slot_01,slot_03,5")
    parser.add_argument("--shard-name", default="", help="Optional shard name for product multi-session partitioning.")
    parser.add_argument("--report-suffix", default="", help="Optional suffix for per-shard report files.")
    parser.add_argument("--pretty", action="store_true", help="Pretty-print JSON to stdout.")
    args = parser.parse_args()

    payload = build_report(
        env,
        slots=int(args.slots),
        slot_ids=str(args.slot_ids or ""),
        shard_name=str(args.shard_name or ""),
        report_suffix=str(args.report_suffix or ""),
    )
    report_path = _report_path(str(args.report_suffix or ""))
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    if args.pretty:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(json.dumps(payload, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
