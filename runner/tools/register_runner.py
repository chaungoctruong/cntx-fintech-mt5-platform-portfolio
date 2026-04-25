from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from runner.app.shared.config import RunnerEnv, ensure_required_env, load_env
from runner.control_plane.client import LinuxBackendClient
from runner.control_plane.registration import build_runner_registration_payload
from runner.slot_manager.state_store import SlotStateStore


def parse_args() -> argparse.Namespace:
    ap = argparse.ArgumentParser(description="Sync runner inventory to Linux control plane")
    ap.add_argument("--runner-profile", choices=["light", "normal", "heavy"], default="normal")
    ap.add_argument("--post", action="store_true", help="POST payload to /api/v2/runner/register")
    ap.add_argument("--pretty", action="store_true", help="Pretty-print JSON payload/response")
    return ap.parse_args()


def main() -> None:
    args = parse_args()
    load_env()
    ensure_required_env()
    env = RunnerEnv()
    state_store = SlotStateStore(env.storage_dir / "slot_registry", env.node_id, args.runner_profile)
    records = list(state_store.load_all(env.max_slots).values())
    payload = build_runner_registration_payload(
        env=env,
        runner_id=env.node_id,
        runner_profile=args.runner_profile,
        records=records,
    )
    if not args.post:
        print(json.dumps(payload, indent=2 if args.pretty else None))
        return
    client = LinuxBackendClient(env)
    response = client.post_runner_registration(payload)
    print(json.dumps(response, indent=2 if args.pretty else None))


if __name__ == "__main__":
    main()
