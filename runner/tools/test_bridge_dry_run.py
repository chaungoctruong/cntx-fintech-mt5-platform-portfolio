from __future__ import annotations

"""P0 dry-run harness for the locked fallback MT5 Bridge track.

TRACK STATUS: LOCKED_FALLBACK.

This tool is not a go-live shortcut. It sends only HEARTBEAT/GET_ACCOUNT and
PLACE_ORDER_DRY_RUN style checks through the file queue. It must not place real
orders, must not use Python MT5 IPC, and must not be used to promote Bridge
without the full documented promotion gates and user approval.
"""

import argparse
import json
import sys
from pathlib import Path

_repo_root = Path(__file__).resolve().parents[2]
if str(_repo_root) not in sys.path:
    sys.path.insert(0, str(_repo_root))

from runner.app.bridge.file_queue_client import FileQueueBridgeClient, default_bridge_root
from runner.app.bridge.protocol import (
    COMMAND_GET_ACCOUNT,
    COMMAND_PLACE_ORDER_DRY_RUN,
    BridgeCommand,
)


def _mask_login(value: object) -> str:
    text = str(value or "").strip()
    if len(text) <= 4:
        return "***"
    return f"{text[:2]}***{text[-2:]}"


def _heartbeat_summary(heartbeat: object) -> dict[str, object]:
    if heartbeat is None:
        return {}
    raw = getattr(heartbeat, "raw", {}) or {}
    return {
        "slot_id": raw.get("slot_id", ""),
        "bridge_ready": bool(raw.get("bridge_ready", False)),
        "terminal_connected": bool(raw.get("terminal_connected", False)),
        "account_login_masked": _mask_login(raw.get("account_login")),
        "server": raw.get("server", ""),
        "last_seen_ms": raw.get("last_seen_ms", raw.get("timestamp_ms", "")),
    }


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Dry-run MT5 Bridge Adapter P0 file-queue test")
    parser.add_argument("--slot-id", default="slot_01")
    parser.add_argument("--slot-path", required=True)
    parser.add_argument("--bridge-root", default="")
    parser.add_argument("--expected-login", required=True)
    parser.add_argument("--server", default="")
    parser.add_argument("--deployment-id", default="bridge-p0-dry-run")
    parser.add_argument("--symbol", default="XAUUSD")
    parser.add_argument("--volume", type=float, default=0.01)
    parser.add_argument("--timeout-ms", type=int, default=5000)
    parser.add_argument("--ensure-folders", action="store_true")
    parser.add_argument("--pretty", action="store_true")
    return parser.parse_args()


def main() -> int:
    args = _parse_args()
    slot_path = Path(args.slot_path).expanduser().resolve()
    bridge_root = Path(args.bridge_root).expanduser().resolve() if args.bridge_root else default_bridge_root(slot_path)
    client = FileQueueBridgeClient(bridge_root)
    if args.ensure_folders:
        client.ensure_folders()

    expected_login = int(str(args.expected_login).strip())
    result: dict[str, object] = {
        "ok": False,
        "slot_id": args.slot_id,
        "slot_path": str(slot_path),
        "bridge_root": str(bridge_root),
        "expected_login_masked": _mask_login(expected_login),
        "server": args.server,
        "steps": [],
    }

    heartbeat = client.read_heartbeat()
    result["heartbeat"] = _heartbeat_summary(heartbeat)

    try:
        account_cmd = BridgeCommand(
            command_type=COMMAND_GET_ACCOUNT,
            slot_id=args.slot_id,
            deployment_id=args.deployment_id,
            account_login_expected=expected_login,
            server_expected=args.server,
            dry_run=True,
            timeout_ms=args.timeout_ms,
        )
        account_response = client.request(account_cmd)
        account_match = account_response.account_login == expected_login
        result["steps"].append(
            {
                "command": COMMAND_GET_ACCOUNT,
                "accepted": account_response.accepted,
                "status": account_response.status,
                "reason": account_response.reason,
                "account_login_match": account_match,
                "account_login_masked": _mask_login(account_response.account_login),
                "terminal_connected": account_response.terminal_connected,
                "bridge_ready": account_response.bridge_ready,
            }
        )
        if not (account_response.accepted and account_match):
            result["blocker"] = account_response.reason or "account_login_mismatch"
            print(json.dumps(result, ensure_ascii=False, indent=2 if args.pretty else None))
            return 2

        dry_run_cmd = BridgeCommand(
            command_type=COMMAND_PLACE_ORDER_DRY_RUN,
            slot_id=args.slot_id,
            deployment_id=args.deployment_id,
            account_login_expected=expected_login,
            server_expected=args.server,
            dry_run=True,
            symbol=args.symbol,
            volume=args.volume,
            side="BUY",
            timeout_ms=args.timeout_ms,
            risk_policy={"allowed_symbols": [args.symbol], "max_lot": args.volume, "allow_live_trading": False},
        )
        dry_run_response = client.request(dry_run_cmd)
        result["steps"].append(
            {
                "command": COMMAND_PLACE_ORDER_DRY_RUN,
                "accepted": dry_run_response.accepted,
                "status": dry_run_response.status,
                "reason": dry_run_response.reason,
                "payload": dry_run_response.payload,
                "no_real_order": True,
            }
        )
        result["ok"] = bool(dry_run_response.accepted)
        if not dry_run_response.accepted:
            result["blocker"] = dry_run_response.reason or "dry_run_rejected"
            print(json.dumps(result, ensure_ascii=False, indent=2 if args.pretty else None))
            return 2
    except TimeoutError as exc:
        result["blocker"] = str(exc)
        print(json.dumps(result, ensure_ascii=False, indent=2 if args.pretty else None))
        return 2
    except Exception as exc:
        result["blocker"] = str(exc)
        print(json.dumps(result, ensure_ascii=False, indent=2 if args.pretty else None))
        return 1

    print(json.dumps(result, ensure_ascii=False, indent=2 if args.pretty else None))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
