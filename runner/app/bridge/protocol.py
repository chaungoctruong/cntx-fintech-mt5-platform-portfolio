from __future__ import annotations

"""Protocol models for the locked fallback MT5 Bridge track.

TRACK STATUS: LOCKED_FALLBACK.

The primary runtime path remains the Python worker. These schemas are not a
production-go-live approval by themselves; they exist so future approved Bridge
work can resume without reviving the old Python MT5 IPC experiments. Do not add
strategy logic here and do not introduce real-order commands without a separate
promotion phase.
"""

import time
import uuid
from dataclasses import dataclass, field
from typing import Any


COMMAND_GET_ACCOUNT = "GET_ACCOUNT"
COMMAND_GET_POSITIONS = "GET_POSITIONS"
COMMAND_GET_ORDERS = "GET_ORDERS"
COMMAND_PLACE_ORDER_DRY_RUN = "PLACE_ORDER_DRY_RUN"
COMMAND_PLACE_ORDER = "PLACE_ORDER"
COMMAND_MODIFY_ORDER = "MODIFY_ORDER"
COMMAND_CLOSE_ORDER = "CLOSE_ORDER"
COMMAND_HEARTBEAT = "HEARTBEAT"

SUPPORTED_P0_COMMANDS = {
    COMMAND_GET_ACCOUNT,
    COMMAND_HEARTBEAT,
    COMMAND_PLACE_ORDER_DRY_RUN,
}

MUTATING_COMMANDS = {
    COMMAND_PLACE_ORDER,
    COMMAND_MODIFY_ORDER,
    COMMAND_CLOSE_ORDER,
}


def now_ms() -> int:
    return int(time.time() * 1000)


def new_command_id(prefix: str = "bridge") -> str:
    return f"{prefix}_{uuid.uuid4().hex}"


def _clean_str(value: Any) -> str:
    return str(value or "").strip()


def _optional_float(value: Any) -> float | None:
    if value in (None, ""):
        return None
    return float(value)


def coerce_command_type(value: Any) -> str:
    return _clean_str(value).upper()


@dataclass(slots=True)
class BridgeCommand:
    command_type: str
    deployment_id: str
    account_login_expected: int
    command_id: str = field(default_factory=new_command_id)
    trace_id: str = ""
    account_id: str = ""
    slot_id: str = ""
    server_expected: str = ""
    dry_run: bool = True
    idempotency_key: str = ""
    symbol: str = ""
    volume: float | None = None
    side: str = ""
    timestamp_ms: int = field(default_factory=now_ms)
    timeout_ms: int = 5000
    risk_policy: dict[str, Any] = field(default_factory=dict)
    payload: dict[str, Any] = field(default_factory=dict)
    schema_version: int = 1

    def __post_init__(self) -> None:
        self.command_type = coerce_command_type(self.command_type)
        self.command_id = _clean_str(self.command_id) or new_command_id()
        self.deployment_id = _clean_str(self.deployment_id)
        self.trace_id = _clean_str(self.trace_id)
        self.account_id = _clean_str(self.account_id)
        self.slot_id = _clean_str(self.slot_id)
        self.server_expected = _clean_str(self.server_expected)
        self.idempotency_key = _clean_str(self.idempotency_key)
        self.symbol = _clean_str(self.symbol)
        self.side = _clean_str(self.side).upper()
        self.timeout_ms = max(100, int(self.timeout_ms or 5000))
        self.timestamp_ms = int(self.timestamp_ms or now_ms())
        self.account_login_expected = int(self.account_login_expected or 0)
        if self.volume is not None:
            self.volume = float(self.volume)
        if self.command_type == COMMAND_PLACE_ORDER_DRY_RUN:
            self.dry_run = True
        if not self.idempotency_key:
            self.idempotency_key = f"{self.deployment_id}:{self.command_id}"

    @property
    def expires_at_ms(self) -> int:
        return int(self.timestamp_ms) + int(self.timeout_ms)

    def validate_p0(self) -> None:
        if self.command_type not in SUPPORTED_P0_COMMANDS:
            raise ValueError(f"unsupported_p0_command:{self.command_type}")
        if self.account_login_expected <= 0:
            raise ValueError("account_login_expected_required")
        if not self.deployment_id:
            raise ValueError("deployment_id_required")
        if not self.command_id:
            raise ValueError("command_id_required")
        if self.command_type == COMMAND_PLACE_ORDER_DRY_RUN:
            if not self.dry_run:
                raise ValueError("dry_run_required_for_place_order_dry_run")
            if not self.symbol:
                raise ValueError("symbol_required")
            if self.volume is None or float(self.volume) <= 0:
                raise ValueError("positive_volume_required")

    def to_dict(self) -> dict[str, Any]:
        self.validate_p0()
        payload = dict(self.payload or {})
        if self.symbol and "symbol" not in payload:
            payload["symbol"] = self.symbol
        if self.volume is not None and "volume" not in payload:
            payload["volume"] = self.volume
        if self.side and "side" not in payload:
            payload["side"] = self.side
        return {
            "schema_version": self.schema_version,
            "command_id": self.command_id,
            "trace_id": self.trace_id,
            "deployment_id": self.deployment_id,
            "account_id": self.account_id,
            "slot_id": self.slot_id,
            "command_type": self.command_type,
            "idempotency_key": self.idempotency_key,
            "account_login_expected": self.account_login_expected,
            "server_expected": self.server_expected,
            "dry_run": bool(self.dry_run),
            "timestamp_ms": int(self.timestamp_ms),
            "expires_at_ms": self.expires_at_ms,
            "timeout_ms": int(self.timeout_ms),
            "risk_policy": dict(self.risk_policy or {}),
            "payload": payload,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> BridgeCommand:
        payload = dict(data.get("payload") or {})
        return cls(
            schema_version=int(data.get("schema_version") or 1),
            command_id=_clean_str(data.get("command_id")),
            trace_id=_clean_str(data.get("trace_id")),
            deployment_id=_clean_str(data.get("deployment_id")),
            account_id=_clean_str(data.get("account_id")),
            slot_id=_clean_str(data.get("slot_id")),
            command_type=coerce_command_type(data.get("command_type")),
            idempotency_key=_clean_str(data.get("idempotency_key")),
            account_login_expected=int(data.get("account_login_expected") or 0),
            server_expected=_clean_str(data.get("server_expected")),
            dry_run=bool(data.get("dry_run", True)),
            timestamp_ms=int(data.get("timestamp_ms") or now_ms()),
            timeout_ms=int(data.get("timeout_ms") or 5000),
            risk_policy=dict(data.get("risk_policy") or {}),
            payload=payload,
            symbol=_clean_str(payload.get("symbol") or data.get("symbol")),
            volume=_optional_float(payload.get("volume", data.get("volume"))),
            side=_clean_str(payload.get("side") or data.get("side")),
        )


@dataclass(slots=True)
class BridgeResponse:
    command_id: str
    command_type: str
    accepted: bool
    status: str = ""
    reason: str = ""
    deployment_id: str = ""
    slot_id: str = ""
    trace_id: str = ""
    account_login: int | None = None
    server: str = ""
    terminal_connected: bool = False
    bridge_ready: bool = False
    processed_at_ms: int = field(default_factory=now_ms)
    duplicate: bool = False
    payload: dict[str, Any] = field(default_factory=dict)
    raw: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> BridgeResponse:
        account_login = data.get("account_login")
        try:
            account_login = int(account_login) if account_login not in (None, "") else None
        except Exception:
            account_login = None
        return cls(
            command_id=_clean_str(data.get("command_id")),
            command_type=coerce_command_type(data.get("command_type")),
            accepted=bool(data.get("accepted", data.get("ok", False))),
            status=_clean_str(data.get("status")),
            reason=_clean_str(data.get("reason")),
            deployment_id=_clean_str(data.get("deployment_id")),
            slot_id=_clean_str(data.get("slot_id")),
            trace_id=_clean_str(data.get("trace_id")),
            account_login=account_login,
            server=_clean_str(data.get("server")),
            terminal_connected=bool(data.get("terminal_connected", False)),
            bridge_ready=bool(data.get("bridge_ready", False)),
            processed_at_ms=int(data.get("processed_at_ms") or now_ms()),
            duplicate=bool(data.get("duplicate", False)),
            payload=dict(data.get("payload") or {}),
            raw=dict(data),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": 1,
            "command_id": self.command_id,
            "trace_id": self.trace_id,
            "deployment_id": self.deployment_id,
            "slot_id": self.slot_id,
            "command_type": self.command_type,
            "accepted": bool(self.accepted),
            "status": self.status,
            "reason": self.reason,
            "processed_at_ms": int(self.processed_at_ms),
            "account_login": self.account_login,
            "server": self.server,
            "terminal_connected": bool(self.terminal_connected),
            "bridge_ready": bool(self.bridge_ready),
            "duplicate": bool(self.duplicate),
            "payload": dict(self.payload or {}),
        }


@dataclass(slots=True)
class BridgeHeartbeat:
    slot_id: str
    bridge_ready: bool
    terminal_connected: bool
    account_login: int | None = None
    server: str = ""
    bridge_id: str = ""
    bridge_version: str = ""
    protocol_version: int = 1
    last_seen_ms: int = field(default_factory=now_ms)
    raw: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> BridgeHeartbeat:
        account_login = data.get("account_login")
        try:
            account_login = int(account_login) if account_login not in (None, "") else None
        except Exception:
            account_login = None
        return cls(
            slot_id=_clean_str(data.get("slot_id")),
            bridge_ready=bool(data.get("bridge_ready", False)),
            terminal_connected=bool(data.get("terminal_connected", False)),
            account_login=account_login,
            server=_clean_str(data.get("server")),
            bridge_id=_clean_str(data.get("bridge_id")),
            bridge_version=_clean_str(data.get("bridge_version")),
            protocol_version=int(data.get("protocol_version") or 1),
            last_seen_ms=int(data.get("last_seen_ms") or data.get("timestamp_ms") or now_ms()),
            raw=dict(data),
        )
