"""Plan or start resident MT5 slot workers.

Default mode is dry-run. Use --execute only during an approved Windows runner
maintenance/sandbox window after DPAPI/env credentials are loaded.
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
from runner.services.resident_slot_supervisor import ResidentSlotSupervisor


def _parse_args() -> argparse.Namespace:
    ap = argparse.ArgumentParser(description="Start resident slot workers")
    ap.add_argument("--slots-root", default="")
    ap.add_argument("--broker", required=True)
    ap.add_argument("--server", default=os.getenv("MT5_DEMO_SERVER", ""))
    ap.add_argument("--from-slot", type=int, default=1)
    ap.add_argument("--to-slot", type=int, default=1)
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--execute", action="store_true", help="Actually start processes. Omit for dry-run.")
    ap.add_argument("--pretty", action="store_true")
    return ap.parse_args()


def main() -> int:
    load_env()
    ensure_required_env()
    env = RunnerEnv()
    args = _parse_args()
    slots_root = Path(args.slots_root or env.mt5_instances_dir).resolve()
    supervisor = ResidentSlotSupervisor(
        slots_root=slots_root,
        broker=args.broker,
        server=args.server,
        python_exe=sys.executable,
    )
    missing_credentials = not (os.getenv("MT5_DEMO_LOGIN") and os.getenv("MT5_DEMO_PASSWORD") and args.server)
    if args.execute and missing_credentials:
        payload = {
            "execute": True,
            "started": False,
            "status": "SKIPPED_MISSING_DEMO_CREDENTIAL",
            "slots_root": str(slots_root),
        }
        print(json.dumps(payload, ensure_ascii=False, indent=2 if args.pretty else None))
        return 3
    plans = supervisor.start(
        from_slot=args.from_slot,
        to_slot=args.to_slot,
        once=bool(args.once),
        execute=bool(args.execute),
    )
    payload = {
        "execute": bool(args.execute),
        "slots_root": str(slots_root),
        "broker": args.broker,
        "server": args.server,
        "plans": [plan.to_dict() for plan in plans],
    }
    print(json.dumps(payload, ensure_ascii=False, indent=2 if args.pretty else None))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
