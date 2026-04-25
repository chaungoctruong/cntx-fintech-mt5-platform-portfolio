"""MANDATORY: Read repository-root AGENTS.md before editing MT5 recovery probe behavior."""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path
from typing import Any

_repo_root = Path(__file__).resolve().parents[2]
if str(_repo_root) not in sys.path:
    sys.path.insert(0, str(_repo_root))

try:
    from shared.config import RunnerEnv, ensure_required_env, load_env
except Exception:
    from runner.app.shared.config import RunnerEnv, ensure_required_env, load_env

from runner.models.slot_contract import slot_contract_id, slot_storage_id
from runner.monitoring.mt5_liveness import MT5TerminalLivenessWatchdog
from runner.slot_manager.state_store import SlotStateStore

try:
    from worker.mt5_surgeon import kill_existing_terminal
except Exception:
    from runner.app.worker.mt5_surgeon import kill_existing_terminal


def parse_args() -> argparse.Namespace:
    ap = argparse.ArgumentParser(description="Safe sandbox probe for MT5 auto-recovery on runner-owned slots")
    ap.add_argument("--slot-id", default="slot-01", help="Public or storage slot id, e.g. slot-01 or slot_01")
    ap.add_argument("--inspect-only", action="store_true", help="Only inspect slot state/liveness and print JSON")
    ap.add_argument("--kill-terminal", action="store_true", help="Kill the runner-owned MT5 terminal for this slot")
    ap.add_argument("--wait-sec", type=int, default=60, help="Wait budget after kill-terminal")
    ap.add_argument("--poll-sec", type=float, default=2.0, help="Polling interval during wait")
    ap.add_argument("--require-active", action="store_true", help="Require an active binding/active job before kill")
    ap.add_argument("--pretty", action="store_true", help="Pretty-print JSON output")
    return ap.parse_args()


def _read_json(path: Path) -> dict[str, Any]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}
    return dict(payload) if isinstance(payload, dict) else {}


def _find_active_job_for_slot(env: RunnerEnv, storage_slot_id: str) -> tuple[Path | None, dict[str, Any]]:
    for path in sorted(env.active_jobs_dir().glob("*.json")):
        payload = _read_json(path)
        if slot_storage_id(payload.get("slot_id")) == storage_slot_id:
            return path, payload
    return None, {}


def _resolve_repo_slot_root(env: RunnerEnv, storage_slot_id: str) -> Path:
    if env.mt5_instances_dir:
        return (Path(env.mt5_instances_dir).resolve() / storage_slot_id).resolve()
    return (_repo_root / "engineer" / "slots" / storage_slot_id).resolve()


def _guarded_terminal_dir(env: RunnerEnv, storage_slot_id: str, terminal_path: str) -> Path:
    terminal = str(terminal_path or "").strip()
    if not terminal:
        raise RuntimeError("terminal_path_missing")
    slot_dir = Path(terminal).resolve().parent
    allowed = _resolve_repo_slot_root(env, storage_slot_id)
    try:
        slot_dir.relative_to(allowed)
    except Exception:
        if slot_dir != allowed:
            raise RuntimeError(
                "terminal_outside_runner_owned_slot slot_dir=%s expected=%s" % (slot_dir, allowed)
            )
    return slot_dir


def _probe_slot(env: RunnerEnv, state_store: SlotStateStore, liveness: MT5TerminalLivenessWatchdog, slot_id: str) -> dict[str, Any]:
    storage_slot = slot_storage_id(slot_id)
    record = state_store.load(storage_slot)
    if record is None:
        raise RuntimeError("slot_not_found")
    active_job_path, active_job = _find_active_job_for_slot(env, storage_slot)
    report = liveness.inspect_record(record)
    return {
        "slot_id": slot_contract_id(storage_slot),
        "storage_slot_id": storage_slot,
        "record": record.to_dict(),
        "active_job_path": str(active_job_path) if active_job_path else "",
        "active_job": active_job,
        "liveness": report.to_debug_dict(),
    }


def _kill_slot_terminal(env: RunnerEnv, storage_slot_id: str, terminal_path: str) -> dict[str, Any]:
    slot_dir = _guarded_terminal_dir(env, storage_slot_id, terminal_path)
    kill_existing_terminal(str(slot_dir))
    return {
        "slot_dir": str(slot_dir),
        "runner_owned_guard": True,
    }


def _is_recovered(snapshot: dict[str, Any]) -> bool:
    record_state = str(((snapshot.get("record") or {}).get("state") or "")).upper()
    liveness_state = str(((snapshot.get("liveness") or {}).get("state") or "")).lower()
    account_id = str(((snapshot.get("record") or {}).get("binding") or {}).get("account_id") or "").strip()
    if not account_id:
        return False
    return record_state == "ACTIVE" and liveness_state == "healthy"


def main() -> int:
    args = parse_args()
    load_env()
    ensure_required_env()
    env = RunnerEnv()
    runner_profile = str(os.getenv("RUNNER_PROFILE_CLASS") or "normal").strip().lower() or "normal"
    state_store = SlotStateStore(env.storage_dir / "slot_registry", env.node_id, runner_profile)
    liveness = MT5TerminalLivenessWatchdog(env)
    slot_id = slot_storage_id(args.slot_id)

    result: dict[str, Any] = {
        "action": "inspect_only" if args.inspect_only or not args.kill_terminal else "kill_terminal",
        "slot_id": slot_contract_id(slot_id),
        "storage_slot_id": slot_id,
        "timestamp": time.time(),
    }

    before = _probe_slot(env, state_store, liveness, slot_id)
    result["before"] = before

    if args.inspect_only or not args.kill_terminal:
        print(json.dumps(result, ensure_ascii=False, indent=2 if args.pretty else None))
        return 0

    if args.require_active:
        if not before.get("active_job") or not ((before.get("record") or {}).get("binding")):
            raise SystemExit("Refusing kill-terminal because slot has no active binding/active_job")

    terminal_path = str((before.get("active_job") or {}).get("terminal_path") or (before.get("record") or {}).get("terminal_path") or "")
    result["kill"] = _kill_slot_terminal(env, slot_id, terminal_path)

    timeline: list[dict[str, Any]] = []
    deadline = time.time() + max(5, int(args.wait_sec))
    while time.time() < deadline:
        current = _probe_slot(env, state_store, liveness, slot_id)
        timeline.append(
            {
                "ts": time.time(),
                "record_state": ((current.get("record") or {}).get("state") or ""),
                "liveness_state": ((current.get("liveness") or {}).get("state") or ""),
                "liveness_reason": ((current.get("liveness") or {}).get("reason") or ""),
                "worker_pid": ((current.get("record") or {}).get("worker_pid")),
                "adapter_pid": (((current.get("record") or {}).get("metadata") or {}).get("adapter_pid")),
            }
        )
        if _is_recovered(current):
            result["recovered"] = True
            result["after"] = current
            result["timeline"] = timeline
            print(json.dumps(result, ensure_ascii=False, indent=2 if args.pretty else None))
            return 0
        time.sleep(max(0.5, float(args.poll_sec)))

    result["recovered"] = False
    result["after"] = _probe_slot(env, state_store, liveness, slot_id)
    result["timeline"] = timeline
    print(json.dumps(result, ensure_ascii=False, indent=2 if args.pretty else None))
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
