"""MANDATORY: Read repository-root AGENTS.md before editing sandbox recovery flow behavior."""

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

from runner.control_plane.client import LinuxBackendClient
from runner.models.slot_contract import slot_contract_id, slot_storage_id
from runner.monitoring.mt5_liveness import MT5TerminalLivenessWatchdog
from runner.slot_manager.state_store import SlotStateStore

from runner.app.mt5_recovery_probe import (
    _is_recovered,
    _kill_slot_terminal,
    _probe_slot,
)


def parse_args() -> argparse.Namespace:
    ap = argparse.ArgumentParser(
        description="Wait for a sandbox slot to become active/healthy, then optionally run MT5 recovery probe"
    )
    ap.add_argument("--slot-id", default="slot-01", help="Public or storage slot id, e.g. slot-01 or slot_01")
    ap.add_argument("--account-id", default="", help="Expected sandbox account_id")
    ap.add_argument("--deployment-id", default="", help="Expected sandbox deployment_id")
    ap.add_argument("--wait-active-sec", type=int, default=180, help="How long to wait for the slot to become active")
    ap.add_argument("--poll-sec", type=float, default=2.0, help="Polling interval while waiting")
    ap.add_argument("--kill-terminal", action="store_true", help="Once active and healthy, kill runner-owned MT5 terminal and wait for recovery")
    ap.add_argument("--probe-wait-sec", type=int, default=90, help="Wait budget for recovery after kill-terminal")
    ap.add_argument("--fetch-package", action="store_true", help="Fetch deployment package from backend when deployment_id is provided")
    ap.add_argument("--pretty", action="store_true", help="Pretty-print JSON output")
    return ap.parse_args()


def _match_identity(snapshot: dict[str, Any], *, account_id: str = "", deployment_id: str = "") -> tuple[bool, list[str]]:
    reasons: list[str] = []
    binding = dict((snapshot.get("record") or {}).get("binding") or {})
    observed_account_id = str(binding.get("account_id") or (snapshot.get("active_job") or {}).get("account_id") or "").strip()
    observed_deployment_id = str(binding.get("deployment_id") or (snapshot.get("active_job") or {}).get("deployment_id") or "").strip()
    if account_id and observed_account_id and observed_account_id != str(account_id).strip():
        reasons.append("account_id_mismatch")
    if deployment_id and observed_deployment_id and observed_deployment_id != str(deployment_id).strip():
        reasons.append("deployment_id_mismatch")
    if account_id and not observed_account_id:
        reasons.append("account_id_missing")
    if deployment_id and not observed_deployment_id:
        reasons.append("deployment_id_missing")
    return not reasons, reasons


def _is_active_healthy(snapshot: dict[str, Any], *, account_id: str = "", deployment_id: str = "") -> tuple[bool, list[str]]:
    reasons: list[str] = []
    record = dict(snapshot.get("record") or {})
    liveness = dict(snapshot.get("liveness") or {})
    active_job = dict(snapshot.get("active_job") or {})

    if str(record.get("state") or "").upper() != "ACTIVE":
        reasons.append("slot_not_active")
    if str(liveness.get("state") or "").lower() != "healthy":
        reasons.append("slot_not_healthy")
    if not active_job:
        reasons.append("active_job_missing")
    identity_ok, identity_reasons = _match_identity(snapshot, account_id=account_id, deployment_id=deployment_id)
    if not identity_ok:
        reasons.extend(identity_reasons)
    return not reasons, reasons


def _maybe_fetch_package(backend: LinuxBackendClient, deployment_id: str) -> dict[str, Any]:
    if not deployment_id or not backend.enabled:
        return {}
    try:
        return backend.fetch_deployment_package(str(deployment_id).strip())
    except Exception as exc:
        return {"fetch_error": str(exc)}


def main() -> int:
    args = parse_args()
    load_env()
    ensure_required_env()
    env = RunnerEnv()
    backend = LinuxBackendClient(env)
    runner_profile = str(os.getenv("RUNNER_PROFILE_CLASS") or "normal").strip().lower() or "normal"
    state_store = SlotStateStore(env.storage_dir / "slot_registry", env.node_id, runner_profile)
    liveness = MT5TerminalLivenessWatchdog(env)
    storage_slot_id = slot_storage_id(args.slot_id)
    public_slot_id = slot_contract_id(storage_slot_id)
    account_id = str(args.account_id or "").strip()
    deployment_id = str(args.deployment_id or "").strip()

    result: dict[str, Any] = {
        "runner_id": env.node_id,
        "slot_id": public_slot_id,
        "storage_slot_id": storage_slot_id,
        "account_id": account_id,
        "deployment_id": deployment_id,
        "wait_active_sec": int(args.wait_active_sec),
        "poll_sec": float(args.poll_sec),
        "kill_terminal": bool(args.kill_terminal),
        "probe_wait_sec": int(args.probe_wait_sec),
        "timestamp": time.time(),
    }
    if args.fetch_package and deployment_id:
        result["deployment_package"] = _maybe_fetch_package(backend, deployment_id)

    timeline: list[dict[str, Any]] = []
    latest = _probe_slot(env, state_store, liveness, storage_slot_id)
    ready, reasons = _is_active_healthy(latest, account_id=account_id, deployment_id=deployment_id)
    deadline = time.time() + max(5, int(args.wait_active_sec))

    while not ready and time.time() < deadline:
        timeline.append(
            {
                "ts": time.time(),
                "record_state": str((latest.get("record") or {}).get("state") or ""),
                "liveness_state": str((latest.get("liveness") or {}).get("state") or ""),
                "liveness_reason": str((latest.get("liveness") or {}).get("reason") or ""),
                "runtime_state": str((latest.get("active_job") or {}).get("runtime_state") or ""),
                "wait_reasons": list(reasons),
            }
        )
        time.sleep(max(0.5, float(args.poll_sec)))
        latest = _probe_slot(env, state_store, liveness, storage_slot_id)
        ready, reasons = _is_active_healthy(latest, account_id=account_id, deployment_id=deployment_id)

    result["ready_for_recovery_test"] = bool(ready)
    result["wait_reasons"] = list(reasons)
    result["before"] = latest
    result["timeline"] = timeline

    if not ready:
        print(json.dumps(result, ensure_ascii=False, indent=2 if args.pretty else None))
        return 1

    if not args.kill_terminal:
        print(json.dumps(result, ensure_ascii=False, indent=2 if args.pretty else None))
        return 0

    terminal_path = str((latest.get("active_job") or {}).get("terminal_path") or (latest.get("record") or {}).get("terminal_path") or "")
    result["kill"] = _kill_slot_terminal(env, storage_slot_id, terminal_path)

    recovery_timeline: list[dict[str, Any]] = []
    recovery_deadline = time.time() + max(5, int(args.probe_wait_sec))
    current = latest
    while time.time() < recovery_deadline:
        current = _probe_slot(env, state_store, liveness, storage_slot_id)
        recovery_timeline.append(
            {
                "ts": time.time(),
                "record_state": str((current.get("record") or {}).get("state") or ""),
                "liveness_state": str((current.get("liveness") or {}).get("state") or ""),
                "liveness_reason": str((current.get("liveness") or {}).get("reason") or ""),
                "runtime_state": str((current.get("active_job") or {}).get("runtime_state") or ""),
            }
        )
        identity_ok, identity_reasons = _match_identity(current, account_id=account_id, deployment_id=deployment_id)
        if _is_recovered(current) and identity_ok:
            result["recovered"] = True
            result["recovery_wait_reasons"] = []
            result["after"] = current
            result["recovery_timeline"] = recovery_timeline
            print(json.dumps(result, ensure_ascii=False, indent=2 if args.pretty else None))
            return 0
        if not identity_ok:
            result["recovery_wait_reasons"] = identity_reasons
        time.sleep(max(0.5, float(args.poll_sec)))

    result["recovered"] = False
    result["after"] = current
    result.setdefault("recovery_wait_reasons", ["recovery_timeout"])
    result["recovery_timeline"] = recovery_timeline
    print(json.dumps(result, ensure_ascii=False, indent=2 if args.pretty else None))
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
