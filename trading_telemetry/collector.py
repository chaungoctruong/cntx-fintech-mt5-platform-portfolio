"""Mock-safe telemetry snapshot collectors.

This module intentionally does not import MetaTrader5 at module import time. Live runner code can
pass an mt5_client object later; local tests and examples remain environment-safe.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any


def _read_attr(value: Any, name: str, default: Any = None) -> Any:
    if value is None:
        return default
    if isinstance(value, dict):
        return value.get(name, default)
    return getattr(value, name, default)


def _to_mapping(value: Any) -> dict[str, Any]:
    if value is None:
        return {}
    if isinstance(value, dict):
        return dict(value)
    if hasattr(value, "_asdict"):
        return dict(value._asdict())
    if hasattr(value, "__dict__"):
        return dict(value.__dict__)
    return {"value": str(value)}


def _current_session(now: datetime | None = None) -> str:
    now = now or datetime.now(timezone.utc)
    hour = now.hour
    if 0 <= hour < 7:
        return "Asia"
    if 7 <= hour < 13:
        return "London"
    if 13 <= hour < 22:
        return "New_York"
    return "Rollover"


def collect_market_snapshot(symbol: str, timeframe: str, mt5_client: Any = None) -> dict[str, Any]:
    """Collect a best-effort market snapshot without requiring MetaTrader5 imports."""
    snapshot: dict[str, Any] = {
        "symbol": symbol,
        "timeframe": timeframe,
        "bid": None,
        "ask": None,
        "spread": None,
        "last_candle": None,
        "volatility": None,
        "session": _current_session(),
        "regime": None,
    }

    if mt5_client is None:
        return snapshot

    try:
        tick = mt5_client.symbol_info_tick(symbol)
        bid = _read_attr(tick, "bid")
        ask = _read_attr(tick, "ask")
        snapshot["bid"] = bid
        snapshot["ask"] = ask
        if bid is not None and ask is not None:
            snapshot["spread"] = ask - bid
    except Exception as exc:  # pragma: no cover - depends on live MT5 client
        snapshot["market_snapshot_error"] = str(exc)

    try:
        if hasattr(mt5_client, "copy_rates_from_pos"):
            rates = mt5_client.copy_rates_from_pos(symbol, timeframe, 0, 1)
            if rates is not None and len(rates) > 0:
                first = rates[0]
                snapshot["last_candle"] = _to_mapping(first)
    except Exception as exc:  # pragma: no cover - depends on live MT5 client
        snapshot["candle_snapshot_error"] = str(exc)

    return snapshot


def collect_account_snapshot(mt5_client: Any = None) -> dict[str, Any]:
    """Collect non-secret account data when a client is available."""
    if mt5_client is None:
        return {}

    try:
        account_info = mt5_client.account_info()
    except Exception as exc:  # pragma: no cover - depends on live MT5 client
        return {"account_snapshot_error": str(exc)}

    info = _to_mapping(account_info)
    for forbidden in ("password", "server_password", "token", "api_key"):
        info.pop(forbidden, None)
    return info


def collect_execution_snapshot(order_result: Any = None, deal: Any = None) -> dict[str, Any]:
    """Collect a best-effort execution snapshot from order/deal objects."""
    return {
        "order_result": _to_mapping(order_result),
        "deal": _to_mapping(deal),
    }
