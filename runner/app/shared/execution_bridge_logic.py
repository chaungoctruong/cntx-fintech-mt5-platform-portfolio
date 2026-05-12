from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from typing import Any


_log = logging.getLogger("runner.app.shared.execution_bridge_logic")


# MT5 trade server return codes — kept as constants so retry/diagnostic logic
# does not depend on importing the MetaTrader5 module at module-import time
# (the module is only available inside per-slot worker processes).
# Source: https://www.mql5.com/en/docs/constants/errorswarnings/enum_trade_return_codes
_TRADE_RETCODE_REQUOTE = 10004
_TRADE_RETCODE_TRADE_CONTEXT_BUSY = 10027
_TRADE_RETCODE_INVALID_FILL = 10030
_TRADE_RETCODE_TIMEOUT = 10008
_TRADE_RETCODE_PRICE_CHANGED = 10020
_TRADE_RETCODE_PRICE_OFF = 10021

# Retry-safe codes: the order was not placed at all, so a re-send cannot
# create a duplicate position.
_RETRYABLE_RETCODES: frozenset[int] = frozenset({
    _TRADE_RETCODE_TRADE_CONTEXT_BUSY,
    _TRADE_RETCODE_TIMEOUT,
    _TRADE_RETCODE_REQUOTE,
    _TRADE_RETCODE_PRICE_CHANGED,
    _TRADE_RETCODE_PRICE_OFF,
})

_RETRY_BACKOFF_SEC: tuple[float, ...] = (0.5, 1.0, 2.0)


def _pick_filling_mode(mt5_module, symbol: str, payload: dict[str, Any]) -> int:
    """Pick a broker-supported order filling mode.

    Reads ``symbol_info(symbol).filling_mode`` (a bitmask: 1=FOK, 2=IOC,
    4=RETURN per MT5 docs) and returns the first supported value, preferring
    IOC (most common). Falls back to IOC when symbol_info is unavailable —
    mirrors prior hardcoded behaviour. Explicit ``payload['type_filling']``
    always wins.
    """
    explicit = payload.get("type_filling")
    if explicit not in (None, ""):
        try:
            return int(explicit)
        except Exception:
            pass

    fok = int(getattr(mt5_module, "ORDER_FILLING_FOK", 0) or 0)
    ioc = int(getattr(mt5_module, "ORDER_FILLING_IOC", 1) or 1)
    ret = int(getattr(mt5_module, "ORDER_FILLING_RETURN", 2) or 2)

    if not getattr(mt5_module, "symbol_info", None):
        return ioc
    try:
        info = mt5_module.symbol_info(symbol)
    except Exception:
        info = None
    mask = int(getattr(info, "filling_mode", 0) or 0) if info is not None else 0
    if mask <= 0:
        return ioc
    # Bitmask: bit0=FOK(1), bit1=IOC(2), bit2=RETURN(4). Prefer IOC.
    if mask & 2:
        return ioc
    if mask & 1:
        return fok
    if mask & 4:
        return ret
    return ioc


def _send_order_with_retry(
    mt5_module,
    request: dict[str, Any],
    *,
    symbol: str,
    command_id: str,
    operation: str,
) -> tuple[Any, dict[str, Any], int]:
    """Send an order, retrying once per backoff slot on transient retcodes.

    Returns ``(result, raw_dict, attempts)``. ``result`` may be ``None`` if
    every attempt failed at the IPC layer; ``raw_dict`` is the last attempt's
    decoded result (empty when ``result is None``).
    """
    last_result = None
    last_raw: dict[str, Any] = {}
    attempts = 0
    for attempt in range(len(_RETRY_BACKOFF_SEC) + 1):
        attempts = attempt + 1
        last_result = mt5_module.order_send(request)
        if last_result is None:
            return None, {}, attempts
        last_raw = last_result._asdict() if hasattr(last_result, "_asdict") else {"result": str(last_result)}
        retcode = int(last_raw.get("retcode") or 0)
        if retcode not in _RETRYABLE_RETCODES:
            return last_result, last_raw, attempts
        if attempt >= len(_RETRY_BACKOFF_SEC):
            break
        delay = _RETRY_BACKOFF_SEC[attempt]
        _log.warning(
            "order_send retryable retcode; backing off",
            extra={
                "phase": "order_send_retry",
                "operation": operation,
                "symbol": symbol,
                "command_id": command_id,
                "retcode": retcode,
                "comment": str(last_raw.get("comment") or ""),
                "attempt": attempts,
                "max_attempts": len(_RETRY_BACKOFF_SEC) + 1,
                "delay_sec": delay,
                "hint": (
                    "MT5 trade context busy or transient market state; safe to retry —"
                    " order was not placed yet"
                ),
            },
        )
        time.sleep(delay)
    return last_result, last_raw, attempts


def success_codes(mt5_module) -> set[int]:
    if mt5_module is None:
        return set()
    values: set[int] = set()
    for name in ("TRADE_RETCODE_DONE", "TRADE_RETCODE_PLACED", "TRADE_RETCODE_DONE_PARTIAL"):
        code = getattr(mt5_module, name, None)
        if isinstance(code, int):
            values.add(code)
    return values


def event_type_for_execution(command_type: str, payload: dict[str, Any], accepted: bool) -> str:
    if not accepted:
        return "ORDER_REJECTED"
    upper = str(command_type or "").strip().upper()
    if upper == "CLOSE_ORDER":
        return "ORDER_FILLED"
    if upper == "PLACE_ORDER":
        order_kind = str(payload.get("type") or payload.get("side") or "").strip().lower()
        if order_kind in {"buy", "sell"}:
            return "ORDER_FILLED"
        return "ORDER_SENT"
    return "RUNTIME_LOG"


def message_for_execution(command_type: str, accepted: bool, reason: str, *, accepted_prefix: str) -> str:
    upper = str(command_type or "").strip().upper()
    if not accepted:
        return f"{upper} rejected: {reason or 'execution_failed'}".strip()
    if upper == "PLACE_ORDER":
        return f"Order execution accepted by {accepted_prefix}"
    if upper == "CLOSE_ORDER":
        return "Position close executed"
    return f"{upper} processed"


def build_unavailable_snapshot(account_id: str, reason: str) -> dict[str, Any]:
    return {
        "terminal_running": False,
        "account_id": str(account_id or "").strip(),
        "positions": [],
        "orders": [],
        "bridge_available": False,
        "slot_adapter_ready": False,
        "reason": str(reason or "").strip(),
    }


def sync_state_payload(mt5_module, account_id: str, *, bridge_available: bool = True, slot_adapter_ready: bool = True) -> dict[str, Any]:
    positions = [item._asdict() for item in (mt5_module.positions_get() or [])]
    orders = [item._asdict() for item in (mt5_module.orders_get() or [])]
    account = mt5_module.account_info()
    terminal = mt5_module.terminal_info()
    return {
        "terminal_running": True,
        "account_id": str(account_id or "").strip(),
        "account_info": account._asdict() if account else {},
        "terminal_info": terminal._asdict() if terminal else {},
        "positions": positions,
        "orders": orders,
        "bridge_available": bool(bridge_available),
        "slot_adapter_ready": bool(slot_adapter_ready),
    }


def symbol_tick_price(mt5_module, symbol: str, *, side: str) -> float:
    tick = mt5_module.symbol_info_tick(symbol) if mt5_module else None
    if not tick:
        return 0.0
    if side == "buy":
        return float(getattr(tick, "ask", 0.0) or 0.0)
    return float(getattr(tick, "bid", 0.0) or 0.0)


def normalize_order_type(mt5_module, raw: Any) -> tuple[int | None, str]:
    text = str(raw or "").strip().lower()
    if mt5_module is None:
        return None, text
    mapping = {
        "buy": getattr(mt5_module, "ORDER_TYPE_BUY", None),
        "sell": getattr(mt5_module, "ORDER_TYPE_SELL", None),
        "buy_limit": getattr(mt5_module, "ORDER_TYPE_BUY_LIMIT", None),
        "sell_limit": getattr(mt5_module, "ORDER_TYPE_SELL_LIMIT", None),
        "buy_stop": getattr(mt5_module, "ORDER_TYPE_BUY_STOP", None),
        "sell_stop": getattr(mt5_module, "ORDER_TYPE_SELL_STOP", None),
    }
    return mapping.get(text), text


def _trace_comment(payload: dict[str, Any], default: str) -> str:
    raw = str(payload.get("comment") or default).strip() or default
    command_id = str(payload.get("command_id") or payload.get("idempotency_key") or "").strip()
    deployment_id = str(payload.get("deployment_id") or "").strip()
    suffix = ""
    if command_id or deployment_id:
        suffix = "|%s|%s" % (command_id[:8], deployment_id[:8])
    return (raw + suffix)[:31]


def _require_command_id(payload: dict[str, Any]) -> tuple[bool, str]:
    if str(payload.get("command_id") or payload.get("idempotency_key") or "").strip():
        return True, ""
    return False, "missing_command_id"


def _validate_symbol_policy(symbol: str, payload: dict[str, Any]) -> tuple[bool, str]:
    allowed = payload.get("allowed_symbols")
    if allowed is None:
        allowed = payload.get("symbols_allowed")
    if allowed is None:
        return True, ""
    if isinstance(allowed, str):
        raw_items = allowed.replace(";", ",").split(",")
    else:
        raw_items = list(allowed or [])
    symbols = {str(item or "").strip().upper() for item in raw_items if str(item or "").strip()}
    if symbols and symbol.upper() not in symbols:
        return False, "symbol_not_allowed"
    return True, ""


def _validate_volume_policy(volume: float, payload: dict[str, Any]) -> tuple[bool, str]:
    try:
        max_volume = float(payload.get("max_volume") or payload.get("max_lot") or 0.0)
    except Exception:
        max_volume = 0.0
    if max_volume > 0.0 and volume > max_volume:
        return False, "volume_limit_exceeded"
    return True, ""


def _validate_magic(payload: dict[str, Any]) -> tuple[bool, str]:
    try:
        magic = int(payload.get("magic") or 0)
    except Exception:
        magic = 0
    if magic <= 0:
        return False, "missing_magic"
    return True, ""


def _payload_magic(payload: dict[str, Any]) -> int:
    try:
        return int(payload.get("magic") or 0)
    except Exception:
        return 0


def _payload_close_target(payload: dict[str, Any]) -> tuple[int, str]:
    saw_value = False
    for key in ("ticket", "position", "position_id"):
        raw = payload.get(key)
        if raw is None or not str(raw).strip():
            continue
        saw_value = True
        try:
            target = int(str(raw).strip())
        except Exception:
            continue
        if target > 0:
            return target, ""
    return 0, "invalid_position" if saw_value else "missing_position"


def _validate_position_magic(position: Any, payload: dict[str, Any]) -> tuple[bool, str]:
    expected = _payload_magic(payload)
    try:
        actual = int(getattr(position, "magic", 0) or 0)
    except Exception:
        actual = 0
    if actual > 0 and expected > 0 and actual != expected:
        return False, "position_magic_mismatch"
    return True, ""


def place_order(mt5_module, payload: dict[str, Any]) -> tuple[bool, str, dict[str, Any]]:
    ok, reason = _require_command_id(payload)
    if not ok:
        return False, reason, {}
    order_type, normalized = normalize_order_type(mt5_module, payload.get("type") or payload.get("side"))
    if order_type is None:
        return False, "unsupported_order_type", {}
    symbol = str(payload.get("symbol") or "").strip()
    try:
        volume = float(payload.get("volume") or 0.0)
    except Exception:
        volume = 0.0
    if not symbol or volume <= 0:
        return False, "missing_symbol_or_volume", {}
    ok, reason = _validate_symbol_policy(symbol, payload)
    if not ok:
        return False, reason, {}
    ok, reason = _validate_volume_policy(volume, payload)
    if not ok:
        return False, reason, {}
    ok, reason = _validate_magic(payload)
    if not ok:
        return False, reason, {}
    if str(payload.get("require_sl_tp") or "").strip().lower() in {"1", "true", "yes", "on"}:
        if float(payload.get("sl") or 0.0) <= 0.0 or float(payload.get("tp") or 0.0) <= 0.0:
            return False, "missing_required_sl_tp", {}
    if getattr(mt5_module, "symbol_select", None):
        try:
            mt5_module.symbol_select(symbol, True)
        except Exception:
            pass
    price = float(payload.get("price") or 0.0)
    if price <= 0:
        side = "buy" if "buy" in normalized else "sell"
        price = symbol_tick_price(mt5_module, symbol, side=side)
    request = {
        "action": getattr(mt5_module, "TRADE_ACTION_DEAL", 1),
        "symbol": symbol,
        "volume": volume,
        "type": order_type,
        "price": price,
        "sl": float(payload.get("sl") or 0.0),
        "tp": float(payload.get("tp") or 0.0),
        "deviation": int(payload.get("deviation") or 20),
        "magic": int(payload.get("magic") or 0),
        "comment": _trace_comment(payload, "cntx-runner"),
        "type_time": int(payload.get("type_time") or getattr(mt5_module, "ORDER_TIME_GTC", 0)),
        "type_filling": _pick_filling_mode(mt5_module, symbol, payload),
    }
    command_id_str = str(payload.get("command_id") or payload.get("idempotency_key") or "")
    result, raw, attempts = _send_order_with_retry(
        mt5_module,
        request,
        symbol=symbol,
        command_id=command_id_str,
        operation="PLACE_ORDER",
    )
    if result is None:
        last_err = str(mt5_module.last_error() if mt5_module else "order_send_failed")
        _log.error(
            "order_send returned None",
            extra={
                "phase": "place_order",
                "reason": "ipc_no_result",
                "symbol": symbol,
                "command_id": command_id_str,
                "attempts": attempts,
                "last_error": last_err,
                "hint": "MT5 IPC dropped the request; check terminal liveness + restart slot if recurring",
            },
        )
        return False, last_err, {"request": request, "attempts": attempts}
    accepted = int(raw.get("retcode") or 0) in success_codes(mt5_module)
    if accepted and attempts > 1:
        _log.info(
            "order_send succeeded after retry",
            extra={
                "phase": "place_order",
                "symbol": symbol,
                "command_id": command_id_str,
                "attempts": attempts,
                "retcode": int(raw.get("retcode") or 0),
            },
        )
    return accepted, str(raw.get("comment") or raw.get("retcode") or ""), {"request": request, "result": raw, "attempts": attempts}


def close_order(mt5_module, payload: dict[str, Any]) -> tuple[bool, str, dict[str, Any]]:
    ok, reason = _require_command_id(payload)
    if not ok:
        return False, reason, {}
    ok, reason = _validate_magic(payload)
    if not ok:
        return False, reason, {}
    target, reason = _payload_close_target(payload)
    if target <= 0:
        return False, reason, {}
    positions = list(mt5_module.positions_get(ticket=target) or [])
    if not positions:
        return False, "position_not_found", {}
    position = positions[0]
    symbol = str(getattr(position, "symbol", "") or payload.get("symbol") or "").strip()
    volume = float(payload.get("volume") or getattr(position, "volume", 0.0) or 0.0)
    if not symbol or volume <= 0.0:
        return False, "missing_symbol_or_volume", {}
    ok, reason = _validate_symbol_policy(symbol, payload)
    if not ok:
        return False, reason, {}
    ok, reason = _validate_volume_policy(volume, payload)
    if not ok:
        return False, reason, {}
    ok, reason = _validate_position_magic(position, payload)
    if not ok:
        return False, reason, {}
    pos_type = int(getattr(position, "type", 0))
    close_type = getattr(mt5_module, "ORDER_TYPE_SELL", 1) if pos_type == getattr(mt5_module, "ORDER_TYPE_BUY", 0) else getattr(mt5_module, "ORDER_TYPE_BUY", 0)
    side = "sell" if close_type == getattr(mt5_module, "ORDER_TYPE_SELL", 1) else "buy"
    price = symbol_tick_price(mt5_module, symbol, side=side)
    request = {
        "action": getattr(mt5_module, "TRADE_ACTION_DEAL", 1),
        "position": target,
        "symbol": symbol,
        "volume": volume,
        "type": close_type,
        "price": price,
        "deviation": int(payload.get("deviation") or 20),
        "magic": int(payload.get("magic") or 0),
        "comment": _trace_comment(payload, "cntx-close"),
        "type_time": getattr(mt5_module, "ORDER_TIME_GTC", 0),
        "type_filling": _pick_filling_mode(mt5_module, symbol, payload),
    }
    command_id_str = str(payload.get("command_id") or payload.get("idempotency_key") or "")
    result, raw, attempts = _send_order_with_retry(
        mt5_module,
        request,
        symbol=symbol,
        command_id=command_id_str,
        operation="CLOSE_ORDER",
    )
    if result is None:
        last_err = str(mt5_module.last_error() if mt5_module else "close_failed")
        _log.error(
            "close_order returned None",
            extra={
                "phase": "close_order",
                "reason": "ipc_no_result",
                "symbol": symbol,
                "ticket": target,
                "command_id": command_id_str,
                "attempts": attempts,
                "last_error": last_err,
                "hint": "position may still be open in MT5; verify via positions_get on next sync",
            },
        )
        return False, last_err, {"request": request, "attempts": attempts}
    accepted = int(raw.get("retcode") or 0) in success_codes(mt5_module)
    if accepted and attempts > 1:
        _log.info(
            "close_order succeeded after retry",
            extra={
                "phase": "close_order",
                "symbol": symbol,
                "ticket": target,
                "command_id": command_id_str,
                "attempts": attempts,
            },
        )
    return accepted, str(raw.get("comment") or raw.get("retcode") or ""), {"request": request, "result": raw, "attempts": attempts}


@dataclass(slots=True)
class ExecutionState:
    slot_id: str
    account_id: str
    mode: str
    accepted_prefix: str
    execution_seq: int = 0
    last_execution: dict[str, Any] = field(default_factory=dict)

    def record(self, request: dict[str, Any], *, accepted: bool, reason: str, result_payload: dict[str, Any]) -> None:
        self.execution_seq += 1
        command_type = str(request.get("command_type") or "").strip().upper()
        request_payload = dict(request.get("payload") or {})
        self.last_execution = {
            "execution_seq": self.execution_seq,
            "request_id": str(request.get("request_id") or "").strip(),
            "trace_id": str(request.get("trace_id") or "").strip(),
            "command_id": str(request.get("command_id") or "").strip(),
            "command_type": command_type,
            "event_type": event_type_for_execution(command_type, request_payload, accepted),
            "accepted": bool(accepted),
            "reason": str(reason or "").strip(),
            "message": message_for_execution(command_type, accepted, reason, accepted_prefix=self.accepted_prefix),
            "created_at": request.get("created_at"),
            "processed_at": time.time(),
            "payload": dict(result_payload or {}),
        }

    def snapshot_payload(self, payload: dict[str, Any]) -> dict[str, Any]:
        merged = {
            "slot_id": self.slot_id,
            "account_id": self.account_id,
            "mode": self.mode,
            "updated_at": time.time(),
            **dict(payload or {}),
        }
        if self.last_execution:
            merged["last_execution"] = dict(self.last_execution)
        return merged

