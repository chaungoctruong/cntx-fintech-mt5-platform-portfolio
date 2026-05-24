from __future__ import annotations

import os
import re
from typing import Any


def _split_csv_env(name: str) -> list[str]:
    raw = os.getenv(name, "") or ""
    return [item.strip() for item in raw.split(",") if item.strip()]


def normalize_broker_key(*values: Any) -> str:
    text = " ".join(str(value or "") for value in values).strip().lower()
    compact = re.sub(r"[^a-z0-9]+", "", text)
    if "dbg" in compact or "dbgmarkets" in compact:
        return "dbg"
    if "exness" in compact:
        return "exness"
    return compact or "unknown"


def _runner_pool_from_env() -> str:
    return (os.getenv("RUNNER_POOL", "") or "").strip().lower()


def _supported_brokers_from_env() -> list[str]:
    return [normalize_broker_key(item) for item in _split_csv_env("SUPPORTED_BROKERS")]


def _supported_mt5_servers_from_env() -> list[str]:
    return _split_csv_env("SUPPORTED_MT5_SERVERS")


def runner_pool(env: Any | None = None) -> str:
    value = getattr(env, "runner_pool", None) if env is not None else None
    if value is None:
        return _runner_pool_from_env()
    return str(value or "").strip().lower()


def supported_brokers(env: Any | None = None) -> list[str]:
    value = getattr(env, "supported_brokers", None) if env is not None else None
    if value is None:
        return _supported_brokers_from_env()
    return [normalize_broker_key(item) for item in list(value or []) if str(item or "").strip()]


def supported_mt5_servers(env: Any | None = None) -> list[str]:
    value = getattr(env, "supported_mt5_servers", None) if env is not None else None
    if value is None:
        return _supported_mt5_servers_from_env()
    return [str(item or "").strip() for item in list(value or []) if str(item or "").strip()]


def broker_capabilities_payload(env: Any | None = None) -> dict[str, Any]:
    return {
        "runner_pool": runner_pool(env),
        "supported_brokers": supported_brokers(env),
        "supported_mt5_servers": supported_mt5_servers(env),
        "broker_routing_version": 1,
        "supports_pending_limit_orders": True,
        "supports_limit_orders": True,
        "supports_pending_orders": True,
        "runner_order_contract_version": 3,
        "supported_sl_tp_units": ["price_distance"],
    }


def broker_capability_tags(env: Any | None = None) -> list[str]:
    tags: list[str] = []
    pool = runner_pool(env)
    if pool:
        tags.append(f"pool:{pool}")
    for broker in supported_brokers(env):
        tags.append(f"broker:{broker}")
    tags.extend(["pending_limit_orders", "limit_orders"])
    return tags


def _as_command_dict(command: Any) -> dict[str, Any]:
    if isinstance(command, dict):
        return dict(command)
    to_payload = getattr(command, "to_payload", None)
    if callable(to_payload):
        try:
            payload = to_payload()
            if isinstance(payload, dict):
                return dict(payload)
        except Exception:
            pass
    model_dump = getattr(command, "model_dump", None)
    if callable(model_dump):
        try:
            payload = model_dump(mode="json")
            if isinstance(payload, dict):
                return dict(payload)
        except Exception:
            pass
    return {}


def _nested_dict(value: Any) -> dict[str, Any]:
    return dict(value or {}) if isinstance(value, dict) else {}


def command_broker_key(command: Any) -> str:
    data = _as_command_dict(command)
    payload = _nested_dict(data.get("payload"))
    account = _nested_dict(payload.get("account") or payload.get("account_bundle") or data.get("account"))
    broker_metadata = _nested_dict(data.get("broker_metadata"))

    broker = (
        payload.get("broker")
        or payload.get("broker_name")
        or account.get("broker")
        or account.get("broker_name")
        or broker_metadata.get("broker")
        or broker_metadata.get("broker_name")
        or data.get("broker")
        or data.get("broker_name")
        or ""
    )
    server = (
        payload.get("server")
        or payload.get("mt5_server")
        or account.get("server")
        or account.get("mt5_server")
        or broker_metadata.get("server")
        or broker_metadata.get("mt5_server")
        or data.get("server")
        or data.get("mt5_server")
        or ""
    )
    return normalize_broker_key(broker, server)


def command_server(command: Any) -> str:
    data = _as_command_dict(command)
    payload = _nested_dict(data.get("payload"))
    account = _nested_dict(payload.get("account") or payload.get("account_bundle") or data.get("account"))
    broker_metadata = _nested_dict(data.get("broker_metadata"))
    return str(
        payload.get("server")
        or payload.get("mt5_server")
        or account.get("server")
        or account.get("mt5_server")
        or broker_metadata.get("server")
        or broker_metadata.get("mt5_server")
        or data.get("server")
        or data.get("mt5_server")
        or ""
    ).strip()


def runner_supports_command_broker(command: Any, env: Any | None = None) -> bool:
    brokers = supported_brokers(env)
    servers = supported_mt5_servers(env)
    if not brokers and not servers:
        return True

    broker_key = command_broker_key(command)
    server = command_server(command)

    if servers and server and server in servers:
        return True
    if brokers and broker_key in brokers:
        return True
    return False
