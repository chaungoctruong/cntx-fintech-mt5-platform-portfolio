from __future__ import annotations

import argparse
import json
import os
import socket
import subprocess
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

try:
    import psutil
except ImportError:
    psutil = None

from runner.app.shared.config import RunnerEnv, load_env
from runner.app.session_shards import current_shard_name, shard_target_session_id, suffixed_path
from runner.models.slot_contract import slot_inventory_entry, summarize_mt5_recovery
from runner.scale_vps_bridge import evaluate_scale_vps
from runner.slot_manager.state_store import SlotStateStore


def parse_args() -> argparse.Namespace:
    ap = argparse.ArgumentParser(description="Read-only live status for the Windows runner cluster")
    ap.add_argument("--service-name", default="CntxRunnerCluster", help="NSSM Windows service name")
    ap.add_argument("--include-slots", action="store_true", help="Include full slot inventory")
    ap.add_argument("--pretty", action="store_true", help="Pretty-print JSON output")
    return ap.parse_args()


def _probe_local_port(port: int, host: str = "127.0.0.1", timeout_sec: float = 1.0) -> dict[str, Any]:
    result = {"host": host, "port": int(port), "listening": False}
    try:
        with socket.create_connection((host, int(port)), timeout=timeout_sec):
            result["listening"] = True
    except Exception as exc:
        result["error"] = str(exc)
    return result


def _service_status(service_name: str) -> dict[str, Any]:
    command = ["sc.exe", "query", service_name]
    try:
        completed = subprocess.run(command, capture_output=True, text=True, timeout=10, check=False)
    except Exception as exc:
        return {"name": service_name, "ok": False, "error": str(exc)}
    output = "\n".join(part for part in (completed.stdout, completed.stderr) if part)
    payload = {
        "name": service_name,
        "ok": completed.returncode == 0,
        "raw_exit_code": int(completed.returncode),
        "status": "",
        "state_code": 0,
        "state_label": "",
        "pid": None,
    }
    for line in output.splitlines():
        text = line.strip()
        if text.startswith("STATE"):
            # Example: STATE              : 4  RUNNING
            _, _, state_part = text.partition(":")
            state_part = state_part.strip()
            pieces = state_part.split()
            if pieces:
                try:
                    payload["state_code"] = int(pieces[0])
                except Exception:
                    payload["state_code"] = 0
            if len(pieces) > 1:
                payload["state_label"] = " ".join(pieces[1:])
                payload["status"] = payload["state_label"].lower()
        elif text.startswith("PID"):
            _, _, pid_part = text.partition(":")
            try:
                payload["pid"] = int(pid_part.strip())
            except Exception:
                payload["pid"] = None
    if not payload["status"]:
        payload["status"] = "running" if payload["ok"] else "unknown"
    return payload


def _runner_owned_roots(env: RunnerEnv) -> list[Path]:
    roots: list[Path] = []
    if str(env.mt5_instances_dir or "").strip():
        try:
            roots.append(Path(env.mt5_instances_dir).resolve())
        except Exception:
            pass
    try:
        roots.append((ROOT / "engineer" / "slots").resolve())
    except Exception:
        pass
    deduped: list[Path] = []
    seen: set[str] = set()
    for root in roots:
        key = str(root).lower()
        if key in seen:
            continue
        seen.add(key)
        deduped.append(root)
    return deduped


def _session_policy_path() -> Path:
    return suffixed_path((ROOT / "logs" / "mt5_session_policy.json").resolve())


def _pid_session_id(pid: int) -> int | None:
    if int(pid or 0) <= 0 or os.name != "nt":
        return None
    try:
        import ctypes

        session_id = ctypes.c_uint()
        ok = ctypes.windll.kernel32.ProcessIdToSessionId(int(pid), ctypes.byref(session_id))
        if ok:
            return int(session_id.value)
    except Exception:
        return None
    return None


def _current_process_session_id() -> int | None:
    return _pid_session_id(os.getpid())


def _coerce_session_id(raw: Any) -> int | None:
    try:
        value = int(str(raw).strip())
    except Exception:
        return None
    return value if value >= 0 else None


def _normalize_target_session_id(raw: Any) -> int | None:
    value = _coerce_session_id(raw)
    if value is None or int(value) <= 0:
        return None
    return int(value)


def _infer_target_session_id(roots: list[Path] | None = None) -> int | None:
    if psutil is None:
        return None
    slot_roots = [Path(root).resolve() for root in (roots or [])]
    if not slot_roots:
        return None
    session_counts: dict[int, int] = {}
    for proc in psutil.process_iter(attrs=["pid", "name", "exe"]):
        try:
            name = str(proc.info.get("name") or "").lower()
            exe = str(proc.info.get("exe") or "")
            pid = int(proc.info.get("pid") or 0)
        except (psutil.NoSuchProcess, psutil.AccessDenied, TypeError, ValueError):
            continue
        if name != "terminal64.exe" or not exe or not _is_runner_owned_terminal(exe, slot_roots):
            continue
        session_id = _normalize_target_session_id(_pid_session_id(pid))
        if session_id is None:
            continue
        session_counts[session_id] = int(session_counts.get(session_id, 0)) + 1
    if not session_counts:
        return None
    return sorted(session_counts.items(), key=lambda item: (-item[1], item[0]))[0][0]


def _policy_target_session_id(roots: list[Path] | None = None) -> int | None:
    for name in ("CNTX_MT5_TARGET_SESSION_ID", "RUNNER_MT5_REQUIRED_SESSION_ID"):
        value = _normalize_target_session_id(os.getenv(name))
        if value is not None:
            return value

    manifest_value = _normalize_target_session_id(
        shard_target_session_id(current_shard_name(""), str(os.getenv("SESSION_SHARD_MANIFEST_PATH", "") or ""))
    )
    if manifest_value is not None:
        return manifest_value

    path = _session_policy_path()
    if path.is_file():
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            payload = {}
        value = _normalize_target_session_id((payload or {}).get("target_session_id"))
        if value is not None:
            return value

    if str(os.getenv("RUNNER_MT5_FORCE_SESSION1", "1") or "1").strip().lower() in {"1", "true", "yes", "on"}:
        return 1

    current = _normalize_target_session_id(_current_process_session_id())
    if current is not None and current > 0:
        return current
    return _infer_target_session_id(roots)


def policy_target_session_id(roots: list[Path] | None = None) -> int | None:
    return _policy_target_session_id(roots)


def _session_is_allowed(session_id: int | None, target_session_id: int | None) -> bool:
    if session_id is None or int(session_id) <= 0:
        return False
    if target_session_id is None:
        return True
    return int(session_id) == int(target_session_id)


def _is_runner_owned_terminal(exe_path: str, roots: list[Path]) -> bool:
    try:
        resolved = Path(exe_path).resolve()
    except Exception:
        return False
    lowered = str(resolved).lower()
    for root in roots:
        prefix = str(root).lower()
        if lowered == prefix or lowered.startswith(prefix + "\\"):
            return True
    return False


def _terminal_processes(env: RunnerEnv) -> dict[str, Any]:
    owned: list[dict[str, Any]] = []
    out_of_policy: list[dict[str, Any]] = []
    foreign: list[dict[str, Any]] = []
    roots = _runner_owned_roots(env)
    target_session_id = _policy_target_session_id(roots)
    if psutil is None:
        return {
            "runner_owned": owned,
            "out_of_policy": out_of_policy,
            "foreign": foreign,
            "runner_owned_count": 0,
            "out_of_policy_count": 0,
            "foreign_count": 0,
            "target_session_id": target_session_id,
            "warning": "psutil_not_installed",
        }
    for proc in psutil.process_iter(attrs=["pid", "name", "exe"]):
        try:
            name = str(proc.info.get("name") or "").lower()
            exe = str(proc.info.get("exe") or "")
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
        if name != "terminal64.exe" or not exe:
            continue
        item = {
            "pid": int(proc.info.get("pid") or 0),
            "process_name": proc.info.get("name") or "",
            "path": exe,
            "session_id": _pid_session_id(int(proc.info.get("pid") or 0)),
        }
        if _is_runner_owned_terminal(exe, roots):
            if _session_is_allowed(item["session_id"], target_session_id):
                owned.append(item)
            else:
                item["policy_reason"] = (
                    "session_0_forbidden"
                    if int(item["session_id"] or 0) == 0
                    else "session_mismatch"
                )
                out_of_policy.append(item)
        else:
            foreign.append(item)
    return {
        "runner_owned": owned,
        "out_of_policy": out_of_policy,
        "foreign": foreign,
        "runner_owned_count": len(owned),
        "out_of_policy_count": len(out_of_policy),
        "foreign_count": len(foreign),
        "runner_owned_roots": [str(root) for root in roots],
        "target_session_id": target_session_id,
    }


def _active_jobs(env: RunnerEnv) -> list[dict[str, Any]]:
    jobs: list[dict[str, Any]] = []
    for path in sorted(env.active_jobs_dir().glob("*.json")):
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            payload = {}
        jobs.append(
            {
                "file": path.name,
                "account_id": str(payload.get("account_id") or payload.get("profile_id") or "").strip(),
                "deployment_id": str(payload.get("deployment_id") or "").strip(),
                "slot_id": str(payload.get("slot_id") or "").strip(),
                "runtime_state": str(payload.get("runtime_state") or "").strip(),
                "pid": payload.get("pid"),
                "adapter_pid": payload.get("adapter_pid"),
                "updated_at": payload.get("updated_at") or payload.get("created_at"),
            }
        )
    return jobs


def main() -> int:
    args = parse_args()
    load_env()
    env = RunnerEnv()
    runner_profile = "normal"
    state_store = SlotStateStore(env.storage_dir / "slot_registry", env.node_id, runner_profile)
    records = state_store.iter_records()
    observed_at = __import__("time").time()
    recent_recovery_window_sec = max(60.0, float(getattr(env, "mt5_recovery_cooldown_sec", 15.0)) * 4.0)

    payload: dict[str, Any] = {
        "runner_id": env.node_id,
        "service": _service_status(str(args.service_name or "CntxRunnerCluster").strip()),
        "ports": {
            "api": _probe_local_port(8811),
            "bridge": _probe_local_port(18811),
        },
        "active_jobs": _active_jobs(env),
        "active_job_count": 0,
        "terminals": _terminal_processes(env),
        "decision": evaluate_scale_vps(
            records=records,
            runner_id=env.node_id,
            max_slots=env.max_slots,
            soft_redirect_at=env.scale_vps_redirect_at,
            hard_limit=env.scale_vps_hard_limit,
        ),
        "mt5_recovery": {
            "enabled": bool(getattr(env, "mt5_auto_recovery_enabled", True)),
            "cooldown_sec": float(getattr(env, "mt5_recovery_cooldown_sec", 15.0)),
            **summarize_mt5_recovery(
                records,
                now=observed_at,
                recent_recovery_window_sec=recent_recovery_window_sec,
            ),
        },
    }
    payload["active_job_count"] = len(payload["active_jobs"])
    if args.include_slots:
        payload["slot_inventory"] = [
            slot_inventory_entry(
                record,
                now=observed_at,
                recent_recovery_window_sec=recent_recovery_window_sec,
            )
            for record in records
        ]

    if args.pretty:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(json.dumps(payload, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
