"""MANDATORY: Read repository-root AGENTS.md before editing stress-watch behavior."""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Any

_repo_root = Path(__file__).resolve().parents[2]
if str(_repo_root) not in sys.path:
    sys.path.insert(0, str(_repo_root))

try:
    import redis as redis_lib
except ImportError:
    redis_lib = None

from runner.app.runner_live_status import (
    _active_jobs,
    _probe_local_port,
    _service_status,
    _terminal_processes,
)
from runner.app.shared.config import RunnerEnv, load_env
from runner.models.slot_contract import summarize_mt5_recovery
from runner.scale_vps_bridge import evaluate_scale_vps
from runner.slot_manager.state_store import SlotStateStore


def parse_args() -> argparse.Namespace:
    ap = argparse.ArgumentParser(description="Read-only stress watcher for the Windows runner cluster")
    ap.add_argument("--service-name", default="SpiderRunnerCluster", help="NSSM Windows service name")
    ap.add_argument("--interval-sec", type=float, default=2.0, help="Polling interval")
    ap.add_argument("--duration-sec", type=float, default=0.0, help="Watch duration; 0 means run until interrupted")
    ap.add_argument(
        "--log-file",
        default="",
        help="Optional JSONL output file. Default: runner/logs/service/stress_watch.jsonl",
    )
    ap.add_argument("--once", action="store_true", help="Collect one snapshot and exit")
    ap.add_argument("--pretty", action="store_true", help="Pretty-print snapshot to stdout")
    return ap.parse_args()


def _redis_metrics(env: RunnerEnv) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "enabled": redis_lib is not None,
        "runner_command_queue": {"key": env.runner_command_queue_key, "type": "unknown", "length": None},
        "runner_verification_queue": {"key": env.runner_verification_queue_key, "type": "unknown", "length": None},
        "execution_command_stream": {"key": env.execution_command_stream_key, "type": "unknown", "length": None},
        "execution_event_stream": {"key": env.execution_event_stream_key, "type": "unknown", "length": None},
    }
    if redis_lib is None:
        payload["error"] = "redis_library_unavailable"
        return payload
    try:
        client = redis_lib.from_url(env.redis_url, decode_responses=True)
        try:
            for name, key, kind in (
                ("runner_command_queue", env.runner_command_queue_key, "list"),
                ("runner_verification_queue", env.runner_verification_queue_key, "list"),
                ("execution_command_stream", env.execution_command_stream_key, "stream"),
                ("execution_event_stream", env.execution_event_stream_key, "stream"),
            ):
                key_type = str(client.type(key) or "none")
                payload[name]["type"] = key_type
                if key_type == "list":
                    payload[name]["length"] = int(client.llen(key))
                elif key_type == "stream":
                    payload[name]["length"] = int(client.xlen(key))
                else:
                    payload[name]["length"] = 0
        finally:
            client.close()
    except Exception as exc:
        payload["error"] = str(exc)
    return payload


def _build_snapshot(env: RunnerEnv, service_name: str) -> dict[str, Any]:
    state_store = SlotStateStore(env.storage_dir / "slot_registry", env.node_id, "normal")
    records = state_store.iter_records()
    observed_at = time.time()
    recent_recovery_window_sec = max(60.0, float(getattr(env, "mt5_recovery_cooldown_sec", 15.0)) * 4.0)
    scale = evaluate_scale_vps(
        records=records,
        runner_id=env.node_id,
        max_slots=env.max_slots,
        soft_redirect_at=env.scale_vps_redirect_at,
        hard_limit=env.scale_vps_hard_limit,
    )
    recovery = {
        "enabled": bool(getattr(env, "mt5_auto_recovery_enabled", True)),
        "cooldown_sec": float(getattr(env, "mt5_recovery_cooldown_sec", 15.0)),
        **summarize_mt5_recovery(
            records,
            now=observed_at,
            recent_recovery_window_sec=recent_recovery_window_sec,
        ),
    }
    active_jobs = _active_jobs(env)
    terminals = _terminal_processes(env)
    redis_metrics = _redis_metrics(env)
    return {
        "timestamp": observed_at,
        "runner_id": env.node_id,
        "service": _service_status(service_name),
        "ports": {
            "api": _probe_local_port(8811),
            "bridge": _probe_local_port(18811),
        },
        "active_job_count": len(active_jobs),
        "active_jobs": active_jobs,
        "terminals": {
            "runner_owned_count": int(terminals.get("runner_owned_count") or 0),
            "foreign_count": int(terminals.get("foreign_count") or 0),
        },
        "scale_vps": scale,
        "mt5_recovery": recovery,
        "redis": redis_metrics,
    }


def _signature(snapshot: dict[str, Any]) -> tuple[Any, ...]:
    scale = dict(snapshot.get("scale_vps") or {})
    recovery = dict(snapshot.get("mt5_recovery") or {})
    redis_metrics = dict(snapshot.get("redis") or {})
    return (
        str((snapshot.get("service") or {}).get("status") or ""),
        bool(((snapshot.get("ports") or {}).get("api") or {}).get("listening")),
        bool(((snapshot.get("ports") or {}).get("bridge") or {}).get("listening")),
        int(snapshot.get("active_job_count") or 0),
        int(((snapshot.get("terminals") or {}).get("runner_owned_count") or 0)),
        int(((snapshot.get("terminals") or {}).get("foreign_count") or 0)),
        int(scale.get("active_users") or 0),
        bool(scale.get("shift_to_other_vps")),
        bool(scale.get("accepting_new_accounts")),
        str(scale.get("reason") or ""),
        int(recovery.get("degraded_slots") or 0),
        int(recovery.get("broken_slots") or 0),
        int(recovery.get("recovering_slots") or 0),
        int(recovery.get("failed_slots") or 0),
        int(recovery.get("retry_pending_slots") or 0),
        int(((redis_metrics.get("runner_command_queue") or {}).get("length") or 0)),
        int(((redis_metrics.get("runner_verification_queue") or {}).get("length") or 0)),
        int(((redis_metrics.get("execution_command_stream") or {}).get("length") or 0)),
        int(((redis_metrics.get("execution_event_stream") or {}).get("length") or 0)),
    )


def _compact_line(snapshot: dict[str, Any]) -> str:
    scale = dict(snapshot.get("scale_vps") or {})
    recovery = dict(snapshot.get("mt5_recovery") or {})
    redis_metrics = dict(snapshot.get("redis") or {})
    return (
        f"service={((snapshot.get('service') or {}).get('status') or '?')} "
        f"api={bool(((snapshot.get('ports') or {}).get('api') or {}).get('listening'))} "
        f"bridge={bool(((snapshot.get('ports') or {}).get('bridge') or {}).get('listening'))} "
        f"jobs={int(snapshot.get('active_job_count') or 0)} "
        f"users={int(scale.get('active_users') or 0)} "
        f"redirect={bool(scale.get('shift_to_other_vps'))} "
        f"accepting={bool(scale.get('accepting_new_accounts'))} "
        f"mt5(degraded={int(recovery.get('degraded_slots') or 0)},broken={int(recovery.get('broken_slots') or 0)},recovering={int(recovery.get('recovering_slots') or 0)}) "
        f"redis(cmd={int(((redis_metrics.get('runner_command_queue') or {}).get('length') or 0))},"
        f"verify={int(((redis_metrics.get('runner_verification_queue') or {}).get('length') or 0))},"
        f"events={int(((redis_metrics.get('execution_event_stream') or {}).get('length') or 0))})"
    )


def main() -> int:
    args = parse_args()
    load_env()
    env = RunnerEnv()
    logs_dir = env.logs_dir / "service"
    logs_dir.mkdir(parents=True, exist_ok=True)
    log_file = Path(args.log_file).resolve() if str(args.log_file or "").strip() else (logs_dir / "stress_watch.jsonl").resolve()
    service_name = str(args.service_name or "SpiderRunnerCluster").strip()
    interval_sec = max(0.5, float(args.interval_sec))
    duration_sec = max(0.0, float(args.duration_sec))

    start_ts = time.time()
    last_signature: tuple[Any, ...] | None = None
    iterations = 0
    while True:
        snapshot = _build_snapshot(env, service_name)
        line = json.dumps(snapshot, ensure_ascii=False)
        with log_file.open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")
        signature = _signature(snapshot)
        if args.pretty or signature != last_signature:
            print(json.dumps(snapshot, ensure_ascii=False, indent=2 if args.pretty else None))
            if not args.pretty:
                print(_compact_line(snapshot))
        last_signature = signature
        iterations += 1
        if args.once:
            break
        if duration_sec > 0.0 and (time.time() - start_ts) >= duration_sec:
            break
        time.sleep(interval_sec)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
