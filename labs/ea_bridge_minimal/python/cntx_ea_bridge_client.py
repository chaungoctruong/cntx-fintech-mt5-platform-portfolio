from __future__ import annotations

import argparse
import json
import time
from pathlib import Path
from uuid import uuid4


def bridge_root(slot_path: Path, bridge_id: str) -> Path:
    return slot_path / "MQL5" / "Files" / "CNTXBridge" / bridge_id


def write_json_atomic(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    tmp.replace(path)


def read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8-sig"))


def wait_for_heartbeat(root: Path, timeout_sec: float) -> dict:
    path = root / "heartbeat.json"
    deadline = time.time() + timeout_sec
    last_error = ""
    while time.time() < deadline:
        if path.is_file():
            try:
                return read_json(path)
            except Exception as exc:
                last_error = str(exc)
        time.sleep(0.2)
    raise TimeoutError(f"heartbeat timeout path={path} last_error={last_error}")


def send_request(root: Path, command: str, payload: dict | None, timeout_sec: float) -> dict:
    request_id = uuid4().hex
    req_path = root / "requests" / f"{request_id}.json"
    resp_path = root / "responses" / f"{request_id}.json"
    request = {
        "request_id": request_id,
        "command_type": command.upper(),
        "created_at": time.time(),
        "expires_at": time.time() + timeout_sec,
        "payload": payload or {},
    }
    write_json_atomic(req_path, request)
    deadline = time.time() + timeout_sec
    last_error = ""
    while time.time() < deadline:
        if resp_path.is_file():
            try:
                response = read_json(resp_path)
                try:
                    resp_path.unlink()
                except OSError:
                    pass
                return response
            except Exception as exc:
                last_error = str(exc)
        time.sleep(0.1)
    try:
        req_path.unlink()
    except OSError:
        pass
    raise TimeoutError(f"response timeout request_id={request_id} path={resp_path} last_error={last_error}")


def main() -> int:
    parser = argparse.ArgumentParser(description="Minimal CNTX EA Bridge lab client.")
    parser.add_argument("--slot-path", required=True, help="Path to slot root, for example engineer\\slots\\slot_10")
    parser.add_argument("--bridge-id", required=True, help="EA input InpBridgeId")
    parser.add_argument("--timeout-sec", type=float, default=10.0)
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("heartbeat")
    req = sub.add_parser("request")
    req.add_argument("--command", required=True, choices=["PING", "SYNC_STATE", "HEALTH"])
    req.add_argument("--payload-json", default="{}")
    args = parser.parse_args()

    root = bridge_root(Path(args.slot_path).resolve(), args.bridge_id)
    if args.cmd == "heartbeat":
        result = wait_for_heartbeat(root, args.timeout_sec)
    else:
        payload = json.loads(args.payload_json)
        result = send_request(root, args.command, payload, args.timeout_sec)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

