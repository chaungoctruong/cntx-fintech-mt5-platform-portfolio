from __future__ import annotations

import argparse
import json
import time
import uuid
from pathlib import Path
from typing import Any

from runner.app.shared.config import RunnerEnv, ensure_required_env, load_env


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    tmp.replace(path)


def _read_json(path: Path) -> dict[str, Any]:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _requests_dir(env: RunnerEnv) -> Path:
    path = Path(env.storage_dir).resolve() / "session2_operator_requests"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _responses_dir(env: RunnerEnv) -> Path:
    path = Path(env.storage_dir).resolve() / "session2_operator_responses"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Send an allowlisted request to the Session 2 operator bridge.")
    parser.add_argument("action", choices=["status", "parking_seed_canary", "attach_probe", "runtime_health_probe", "stop_bridge"])
    parser.add_argument("--slot-id", default="")
    parser.add_argument("--slot-ids", default="")
    parser.add_argument("--all-eligible", action="store_true")
    parser.add_argument("--no-all-eligible", action="store_true")
    parser.add_argument("--relaunch-slot", action="store_true")
    parser.add_argument("--no-relaunch-slot", action="store_true")
    parser.add_argument("--continue-on-failure", action="store_true")
    parser.add_argument("--timeout-sec", type=float, default=0.0)
    parser.add_argument("--single-call-timeout-ms", type=int, default=0)
    parser.add_argument("--wait-sec", type=float, default=0.0)
    return parser.parse_args()


def main() -> int:
    load_env()
    ensure_required_env()
    env = RunnerEnv()
    args = _parse_args()
    request_id = uuid.uuid4().hex
    payload: dict[str, Any] = {
        "request_id": request_id,
        "action": args.action,
        "created_at": time.time(),
    }
    if args.slot_id:
        payload["slot_id"] = args.slot_id
    if args.slot_ids:
        payload["slot_ids"] = [item.strip() for item in args.slot_ids.replace(";", ",").split(",") if item.strip()]
    if args.all_eligible:
        payload["all_eligible"] = True
    if args.no_all_eligible:
        payload["all_eligible"] = False
    if args.relaunch_slot:
        payload["relaunch_slot"] = True
    if args.no_relaunch_slot:
        payload["relaunch_slot"] = False
    if args.continue_on_failure:
        payload["continue_on_failure"] = True
    if args.timeout_sec > 0:
        payload["timeout_sec"] = float(args.timeout_sec)
    if args.single_call_timeout_ms > 0:
        payload["single_call_timeout_ms"] = int(args.single_call_timeout_ms)

    request_path = _requests_dir(env) / f"{request_id}.json"
    response_path = _responses_dir(env) / f"{request_id}.json"
    _write_json(request_path, payload)
    print(json.dumps({"queued": True, "request_id": request_id, "request_path": str(request_path)}, ensure_ascii=False))
    if args.wait_sec <= 0:
        return 0
    deadline = time.monotonic() + float(args.wait_sec)
    while time.monotonic() < deadline:
        if response_path.is_file():
            response = _read_json(response_path)
            print(json.dumps(response, ensure_ascii=False, indent=2, default=str))
            return 0 if bool(response.get("ok")) else 1
        time.sleep(0.5)
    print(json.dumps({"queued": True, "request_id": request_id, "response_pending": True}, ensure_ascii=False))
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
