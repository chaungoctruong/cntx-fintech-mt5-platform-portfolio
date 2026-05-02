from __future__ import annotations

import json
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import uuid4

from runner.app.shared.execution_bridge_files import write_json_atomic


READ_ONLY_COMMANDS = {
    "HEARTBEAT",
    "GET_ACCOUNT",
    "GET_POSITIONS",
    "GET_ORDERS",
    "VALIDATE_ORDER",
}

LIVE_ORDER_COMMANDS = {"PLACE_ORDER", "MODIFY_ORDER", "CLOSE_ORDER"}
SECRET_KEY_PARTS = ("password", "passwd", "secret", "token", "api_key", "apikey", "private_key")


@dataclass(slots=True)
class MT5SideBridgeResponse:
    accepted: bool
    reason: str
    payload: dict[str, Any]
    raw: dict[str, Any]

    @property
    def account_login(self) -> str:
        value = self.raw.get("account_login") or self.payload.get("login") or self.payload.get("account_login")
        return str(value or "").strip()

    @property
    def server(self) -> str:
        value = self.raw.get("server") or self.payload.get("server")
        return str(value or "").strip()


def bridge_root_for_slot(slot_dir: str | Path) -> Path:
    return Path(slot_dir).resolve() / "MQL5" / "Files" / "CNTxBridge"


def _contains_secret_key(value: Any) -> bool:
    if isinstance(value, dict):
        for key, child in value.items():
            lowered = str(key or "").lower()
            if any(part in lowered for part in SECRET_KEY_PARTS):
                return True
            if _contains_secret_key(child):
                return True
    elif isinstance(value, (list, tuple, set)):
        return any(_contains_secret_key(item) for item in value)
    return False


class MT5SideBridgeClient:
    """Slot-local file queue client for the MT5-side bridge EA.

    This client intentionally does not import or call the Python MetaTrader5
    package. It talks to the EA through files under the slot's MQL5 sandbox.
    """

    def __init__(self, slot_dir: str | Path, *, timeout_sec: float = 10.0, poll_sec: float = 0.1) -> None:
        self.slot_dir = Path(slot_dir).resolve()
        self.bridge_root = bridge_root_for_slot(self.slot_dir)
        self.timeout_sec = max(1.0, float(timeout_sec or 10.0))
        self.poll_sec = max(0.05, float(poll_sec or 0.1))

    @property
    def requests_dir(self) -> Path:
        return self.bridge_root / "requests"

    @property
    def responses_dir(self) -> Path:
        return self.bridge_root / "responses"

    @property
    def heartbeat_path(self) -> Path:
        return self.bridge_root / "heartbeat.json"

    def ensure_dirs(self) -> None:
        for name in ("requests", "processing", "responses", "deadletter"):
            (self.bridge_root / name).mkdir(parents=True, exist_ok=True)

    def heartbeat_age_sec(self) -> float | None:
        if not self.heartbeat_path.is_file():
            return None
        try:
            data = json.loads(self.heartbeat_path.read_text(encoding="utf-8-sig"))
            ts = float(data.get("created_at") or data.get("updated_at") or 0.0)
        except Exception:
            return None
        if ts <= 0.0:
            return None
        return max(0.0, time.time() - ts)

    def request(
        self,
        command_type: str,
        *,
        slot_id: str,
        expected_login: str = "",
        expected_server: str = "",
        payload: dict[str, Any] | None = None,
        dry_run: bool = True,
        timeout_sec: float | None = None,
        command_id: str = "",
        idempotency_key: str = "",
    ) -> MT5SideBridgeResponse:
        command = str(command_type or "").strip().upper()
        if command in LIVE_ORDER_COMMANDS and dry_run:
            raise ValueError("live_order_command_rejected_in_dry_run")
        if command not in READ_ONLY_COMMANDS and command not in LIVE_ORDER_COMMANDS:
            raise ValueError(f"unsupported_bridge_command:{command}")
        request_payload = dict(payload or {})
        if _contains_secret_key(request_payload):
            raise ValueError("bridge_payload_contains_secret_key")
        self.ensure_dirs()
        request_id = command_id or uuid4().hex
        idem = idempotency_key or request_id
        deadline = time.time() + float(timeout_sec or self.timeout_sec)
        req_path = self.requests_dir / f"{request_id}.json"
        resp_path = self.responses_dir / f"{request_id}.json"
        bridge_payload = {
            "schema_version": 1,
            "slot_id": str(slot_id or "").strip(),
            "command_id": request_id,
            "idempotency_key": idem,
            "command_type": command,
            "created_at": time.time(),
            "expires_at": deadline,
            "dry_run": bool(dry_run),
            "account_login_expected": str(expected_login or "").strip(),
            "server_expected": str(expected_server or "").strip(),
            "payload": request_payload,
        }
        write_json_atomic(req_path, bridge_payload)
        while time.time() < deadline:
            if resp_path.is_file():
                raw = json.loads(resp_path.read_text(encoding="utf-8-sig"))
                try:
                    resp_path.unlink(missing_ok=True)
                except Exception:
                    pass
                return MT5SideBridgeResponse(
                    accepted=bool(raw.get("accepted", raw.get("ok", False))),
                    reason=str(raw.get("reason") or "").strip(),
                    payload=dict(raw.get("payload") or {}),
                    raw=dict(raw),
                )
            time.sleep(self.poll_sec)
        try:
            req_path.unlink(missing_ok=True)
        except Exception:
            pass
        raise TimeoutError(f"mt5_side_bridge_timeout slot={slot_id} command={command}")

    def check_ready(
        self,
        *,
        slot_id: str,
        expected_login: str,
        expected_server: str,
        heartbeat_max_age_sec: float = 15.0,
        timeout_sec: float | None = None,
    ) -> tuple[bool, str, dict[str, Any]]:
        age = self.heartbeat_age_sec()
        if age is None:
            return False, "bridge_heartbeat_missing", {}
        if age > max(1.0, float(heartbeat_max_age_sec or 15.0)):
            return False, "bridge_heartbeat_stale", {"heartbeat_age_sec": age}
        account = self.request(
            "GET_ACCOUNT",
            slot_id=slot_id,
            expected_login=expected_login,
            expected_server=expected_server,
            timeout_sec=timeout_sec,
        )
        if not account.accepted:
            return False, account.reason or "get_account_rejected", account.raw
        if expected_login and account.account_login != str(expected_login).strip():
            return False, "bridge_wrong_account", account.raw
        if expected_server and account.server.lower() != str(expected_server).strip().lower():
            return False, "bridge_server_mismatch", account.raw
        positions = self.request(
            "GET_POSITIONS",
            slot_id=slot_id,
            expected_login=expected_login,
            expected_server=expected_server,
            timeout_sec=timeout_sec,
        )
        if not positions.accepted:
            return False, positions.reason or "get_positions_rejected", positions.raw
        orders = self.request(
            "GET_ORDERS",
            slot_id=slot_id,
            expected_login=expected_login,
            expected_server=expected_server,
            timeout_sec=timeout_sec,
        )
        if not orders.accepted:
            return False, orders.reason or "get_orders_rejected", orders.raw
        return True, "bridge_ready", {
            "account": account.raw,
            "positions": positions.raw,
            "orders": orders.raw,
            "heartbeat_age_sec": age,
        }

