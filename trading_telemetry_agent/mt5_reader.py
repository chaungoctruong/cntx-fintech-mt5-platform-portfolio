"""Read-only MT5 polling helpers."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from trading_telemetry_agent.config import AgentConfig
from trading_telemetry_agent.normalizer import sequence_to_dicts, to_plain_dict
from trading_telemetry_agent.state import MT5Snapshot


class MT5ReadError(RuntimeError):
    """Raised when an MT5 read call fails in a way the agent should report."""


def read_mt5_snapshot(mt5_client: Any, config: AgentConfig) -> MT5Snapshot:
    """Read MT5 state using only read-only API calls."""
    errors: list[str] = []
    since = datetime.now(timezone.utc) - timedelta(minutes=config.history_lookback_minutes)
    until = datetime.now(timezone.utc)

    account = _safe_call_dict(mt5_client, "account_info", errors=errors)
    orders = _safe_call_sequence(mt5_client, "orders_get", errors=errors)
    positions = _safe_call_sequence(mt5_client, "positions_get", errors=errors)
    history_orders = _safe_call_sequence(
        mt5_client,
        "history_orders_get",
        since,
        until,
        errors=errors,
    )
    history_deals = _safe_call_sequence(
        mt5_client,
        "history_deals_get",
        since,
        until,
        errors=errors,
    )

    ticks: dict[str, dict[str, Any]] = {}
    for symbol in config.symbols:
        ticks[symbol] = _safe_call_dict(mt5_client, "symbol_info_tick", symbol, errors=errors)

    return MT5Snapshot(
        account=account,
        ticks=ticks,
        orders=orders,
        positions=positions,
        history_orders=history_orders,
        history_deals=history_deals,
        errors=errors,
    )


def _safe_call_dict(mt5_client: Any, method_name: str, *args: Any, errors: list[str]) -> dict[str, Any]:
    method = getattr(mt5_client, method_name, None)
    if method is None:
        errors.append(f"mt5 client has no method {method_name}")
        return {}
    try:
        return to_plain_dict(method(*args))
    except Exception as exc:  # pragma: no cover - depends on live MT5 behavior
        errors.append(f"{method_name} failed: {exc}")
        return {}


def _safe_call_sequence(
    mt5_client: Any,
    method_name: str,
    *args: Any,
    errors: list[str],
) -> list[dict[str, Any]]:
    method = getattr(mt5_client, method_name, None)
    if method is None:
        errors.append(f"mt5 client has no method {method_name}")
        return []
    try:
        return sequence_to_dicts(method(*args))
    except Exception as exc:  # pragma: no cover - depends on live MT5 behavior
        errors.append(f"{method_name} failed: {exc}")
        return []
