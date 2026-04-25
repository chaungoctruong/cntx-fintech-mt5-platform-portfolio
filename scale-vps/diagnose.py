from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from runner.app.shared.config import RunnerEnv, load_env
from runner.models.slot_contract import slot_inventory_entry, summarize_mt5_recovery
from runner.scale_vps_bridge import evaluate_scale_vps
from runner.slot_manager.state_store import SlotStateStore


def parse_args() -> argparse.Namespace:
    ap = argparse.ArgumentParser(description="Diagnose VPS scaling decision for the current Windows runner node")
    ap.add_argument("--account-id", default="", help="Optional account_id to test sticky-reuse decision")
    ap.add_argument("--slots", action="store_true", help="Include full slot inventory for debug output")
    ap.add_argument("--pretty", action="store_true", help="Pretty-print JSON output")
    return ap.parse_args()


def main() -> int:
    args = parse_args()
    load_env()
    env = RunnerEnv()
    runner_profile = str(os.getenv("RUNNER_PROFILE_CLASS") or "normal").strip().lower() or "normal"
    state_store = SlotStateStore(env.storage_dir / "slot_registry", env.node_id, runner_profile)
    records = state_store.iter_records()
    observed_at = time.time()
    recent_recovery_window_sec = max(60.0, float(getattr(env, "mt5_recovery_cooldown_sec", 15.0)) * 4.0)
    decision = evaluate_scale_vps(
        records=records,
        runner_id=env.node_id,
        max_slots=env.max_slots,
        soft_redirect_at=env.scale_vps_redirect_at,
        hard_limit=env.scale_vps_hard_limit,
        account_id=str(args.account_id or "").strip(),
    )
    payload = {
        "runner_id": env.node_id,
        "max_slots": env.max_slots,
        "scale_redirect_at": env.scale_vps_redirect_at,
        "scale_hard_limit": env.scale_vps_hard_limit,
        "account_id": str(args.account_id or "").strip(),
        "decision": decision,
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
    if args.slots:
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
