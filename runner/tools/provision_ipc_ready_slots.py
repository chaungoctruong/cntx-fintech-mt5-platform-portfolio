"""Maintenance wrapper for worker-owned IPC_READY provisioning.

This tool is Windows-runner local only. It does not call Linux backend APIs and
does not place orders.

Production START must not rely on this CLI as a gate. Runtime code should call
the Python resident/provisioning worker path and fail fast when readiness is not
proven quickly.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

_repo_root = Path(__file__).resolve().parents[2]
if str(_repo_root) not in sys.path:
    sys.path.insert(0, str(_repo_root))

from runner.app.shared.config import RunnerEnv, ensure_required_env, load_env
from runner.app.worker.runtime_provisioning_worker import (
    PRODUCT_DEFAULT_IPC_ATTEMPTS,
    PRODUCT_DEFAULT_IPC_TIMEOUT_SEC,
    provision_slot,
)


def _parse_args() -> argparse.Namespace:
    ap = argparse.ArgumentParser(description="Provision MT5 runtime slots to IPC_READY")
    ap.add_argument("--slots-root", default="")
    ap.add_argument("--broker", required=True)
    ap.add_argument("--server", default=os.getenv("MT5_DEMO_SERVER", ""))
    ap.add_argument("--from-slot", type=int, default=1)
    ap.add_argument("--to-slot", type=int, default=1)
    ap.add_argument("--timeout-sec", type=float, default=PRODUCT_DEFAULT_IPC_TIMEOUT_SEC)
    ap.add_argument("--max-attempts", type=int, default=PRODUCT_DEFAULT_IPC_ATTEMPTS)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--pretty", action="store_true")
    return ap.parse_args()


def main() -> int:
    args = _parse_args()
    load_env()
    ensure_required_env()
    env = RunnerEnv()
    slots_root = Path(args.slots_root or env.mt5_instances_dir).resolve()
    login = os.getenv("MT5_DEMO_LOGIN", "")
    password = os.getenv("MT5_DEMO_PASSWORD", "")
    server = str(args.server or "").strip()
    results = []
    for slot_number in range(max(1, args.from_slot), max(args.from_slot, args.to_slot) + 1):
        slot_id = f"slot_{slot_number:02d}"
        terminal_path = slots_root / slot_id / "terminal64.exe"
        if args.dry_run:
            results.append(
                {
                    "slot_id": slot_id,
                    "terminal_path": str(terminal_path),
                    "planned": True,
                    "ipc_ready": False,
                }
            )
            continue
        result = provision_slot(
            slot_id=slot_id,
            terminal_path=str(terminal_path),
            broker=args.broker,
            server=server,
            login=login,
            password=password,
            max_attempts=args.max_attempts,
            timeout_sec=args.timeout_sec,
            env=env,
        )
        results.append(result.to_dict())
    payload = {
        "slots_root": str(slots_root),
        "broker": args.broker,
        "server": server,
        "dry_run": bool(args.dry_run),
        "results": results,
        "ipc_ready_count": sum(1 for item in results if bool(item.get("ipc_ready"))),
    }
    print(json.dumps(payload, ensure_ascii=False, indent=2 if args.pretty else None))
    return 0 if all(bool(item.get("ipc_ready")) or args.dry_run for item in results) else 2


if __name__ == "__main__":
    raise SystemExit(main())
