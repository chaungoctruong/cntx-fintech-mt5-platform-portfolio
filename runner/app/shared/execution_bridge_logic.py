from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from typing import Any


_log = logging.getLogger("runner.app.shared.execution_bridge_logic")


# MT5 trade server return codes - kept as constants so retry/diagnostic logic
# does not depend on importing the MetaTrader5 module at module-import time
# (the module is only available inside per-slot worker processes).
# Source: https://www.mql5.com/en/docs/constants/errorswarnings/enum_trade_return_codes
_TRADE_RETCODE_REQUOTE = 10004
_TRADE_RETCODE_PLACED = 10008
_TRADE_RETCODE_DONE = 10009
_TRADE_RETCODE_DONE_PARTIAL = 10010
_TRADE_RETCODE_INVALID_PRICE = 10015
_TRADE_RETCODE_INVALID_STOPS = 10016
_TRADE_RETCODE_TRADE_DISABLED = 10017
_TRADE_RETCODE_MARKET_CLOSED = 10018
_TRADE_RETCODE_NO_MONEY = 10019
_TRADE_RETCODE_TIMEOUT = 10012
_TRADE_RETCODE_TRADE_CONTEXT_BUSY = 10027
_TRADE_RETCODE_INVALID_FILL = 10030
_TRADE_RETCODE_PRICE_CHANGED = 10020
_TRADE_RETCODE_PRICE_OFF = 10021
_TRADE_RETCODE_TOO_MANY_REQUESTS = 10024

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
_BULK_PENDING_CANCEL_COMMANDS: frozenset[str] = frozenset({
    "CANCEL_ALL_PENDING_BY_MAGIC",
    "CANCEL_PENDING_BY_SYMBOL_ACCOUNT",
})


def _pick_filling_mode(mt5_module, symbol: str, payload: dict[str, Any]) -> int:
    """Pick a broker-supported order filling mode.

    Reads ``symbol_info(symbol).filling_mode`` (a bitmask: 1=FOK, 2=IOC,
    4=RETURN per MT5 docs) and returns the first supported value, preferring
    IOC (most common). Falls back to IOC when symbol_info is unavailable -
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
                    "MT5 trade context busy or transient market state; safe to retry -"
                    " order was not placed yet"
                ),
            },
        )
        time.sleep(delay)
    return last_result, last_raw, attempts


def success_codes(mt5_module) -> set[int]:
    if mt5_module is None:
        return set()
    values: set[int] = {_TRADE_RETCODE_PLACED, _TRADE_RETCODE_DONE, _TRADE_RETCODE_DONE_PARTIAL}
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
    if upper == "CANCEL_ORDER" or upper in _BULK_PENDING_CANCEL_COMMANDS:
        return "ORDER_SENT" if accepted else "ORDER_REJECTED"
    if upper == "PLACE_ORDER":
        if _is_pending_limit_request(payload):
            return "ORDER_SENT"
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
    if upper == "CANCEL_ORDER":
        return "Pending order cancelled"
    if upper in _BULK_PENDING_CANCEL_COMMANDS:
        return "Pending orders cleanup processed"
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


def _normalize_text(value: Any) -> str:
    return str(value if value is not None else "").strip().lower().replace("-", "_").replace(" ", "_")


def _payload_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    return _normalize_text(value) in {"1", "true", "yes", "on", "y"}


def _first_positive_float(payload: dict[str, Any], keys: tuple[str, ...]) -> float:
    for key in keys:
        raw = payload.get(key)
        if raw is None or not str(raw).strip():
            continue
        try:
            value = float(raw)
        except Exception:
            continue
        if value > 0.0:
            return value
    return 0.0


def _first_float(payload: dict[str, Any], keys: tuple[str, ...]) -> float:
    for key in keys:
        raw = payload.get(key)
        if raw is None or not str(raw).strip():
            continue
        try:
            return float(raw)
        except Exception:
            continue
    return 0.0


def _stop_loss_price(payload: dict[str, Any]) -> float:
    return _first_positive_float(payload, ("sl_price", "stop_loss", "stop_loss_price", "sl"))


def _take_profit_price(payload: dict[str, Any]) -> float:
    return _first_positive_float(payload, ("tp_price", "take_profit", "take_profit_price", "tp"))


def _limit_price(payload: dict[str, Any]) -> float:
    # DCA limit orders must carry an explicit pending price. Do not fall back to
    # market tick, because that can turn a bad limit payload into a market
    # execution. Contract v3 allows price as an explicit limit-price alias.
    return _first_positive_float(payload, ("limit_price", "price", "entry_price"))


def _contract_version(payload: dict[str, Any]) -> int:
    try:
        return int(payload.get("runner_order_contract_version") or 0)
    except Exception:
        return 0


def _price_distance_sl_tp(payload: dict[str, Any]) -> bool:
    unit = _normalize_text(payload.get("sl_tp_unit") or payload.get("legacy_sltp_aliases_unit"))
    if unit in {"price_distance", "distance"}:
        return True
    if _contract_version(payload) >= 3 and _payload_bool(payload.get("legacy_sltp_aliases_are_distances")):
        return True
    return False


def _price_digits(mt5_module, symbol: str) -> int | None:
    info = _symbol_info(mt5_module, symbol)
    if info is None:
        return None
    try:
        digits = int(getattr(info, "digits", 0) or 0)
    except Exception:
        digits = 0
    return digits if digits > 0 else None


def _normalize_price(value: float, digits: int | None) -> float:
    if value <= 0.0:
        return 0.0
    if digits is None:
        return value
    return round(value, digits)


def _sl_tp_context(
    payload: dict[str, Any],
    *,
    side: str,
    entry_reference_price: float,
    mt5_module,
    symbol: str,
) -> dict[str, Any]:
    digits = _price_digits(mt5_module, symbol)
    distance_unit = _price_distance_sl_tp(payload)
    if distance_unit:
        sl_distance = _first_positive_float(payload, ("sl_distance", "stop_loss", "sl", "sl_price"))
        tp_distance = _first_positive_float(payload, ("tp_distance", "take_profit", "tp", "tp_price"))
        sl_abs = 0.0
        tp_abs = 0.0
        if entry_reference_price > 0.0:
            if sl_distance > 0.0:
                sl_abs = entry_reference_price - sl_distance if side == "buy" else entry_reference_price + sl_distance
            if tp_distance > 0.0:
                tp_abs = entry_reference_price + tp_distance if side == "buy" else entry_reference_price - tp_distance
        return {
            "sl_tp_unit": "price_distance",
            "sl_distance": sl_distance,
            "tp_distance": tp_distance,
            "final_sl_abs": _normalize_price(sl_abs, digits),
            "final_tp_abs": _normalize_price(tp_abs, digits),
        }
    return {
        "sl_tp_unit": _normalize_text(payload.get("sl_tp_unit") or "price_absolute") or "price_absolute",
        "sl_distance": 0.0,
        "tp_distance": 0.0,
        "final_sl_abs": _normalize_price(_stop_loss_price(payload), digits),
        "final_tp_abs": _normalize_price(_take_profit_price(payload), digits),
    }


def _retcode_name(mt5_module, retcode: int) -> str:
    known = {
        _TRADE_RETCODE_PLACED: "TRADE_RETCODE_PLACED",
        _TRADE_RETCODE_DONE: "TRADE_RETCODE_DONE",
        _TRADE_RETCODE_DONE_PARTIAL: "TRADE_RETCODE_DONE_PARTIAL",
        _TRADE_RETCODE_INVALID_PRICE: "TRADE_RETCODE_INVALID_PRICE",
        _TRADE_RETCODE_INVALID_STOPS: "TRADE_RETCODE_INVALID_STOPS",
        _TRADE_RETCODE_TRADE_DISABLED: "TRADE_RETCODE_TRADE_DISABLED",
        _TRADE_RETCODE_MARKET_CLOSED: "TRADE_RETCODE_MARKET_CLOSED",
        _TRADE_RETCODE_NO_MONEY: "TRADE_RETCODE_NO_MONEY",
        _TRADE_RETCODE_TIMEOUT: "TRADE_RETCODE_TIMEOUT",
        _TRADE_RETCODE_REQUOTE: "TRADE_RETCODE_REQUOTE",
        _TRADE_RETCODE_PRICE_CHANGED: "TRADE_RETCODE_PRICE_CHANGED",
        _TRADE_RETCODE_PRICE_OFF: "TRADE_RETCODE_PRICE_OFF",
        _TRADE_RETCODE_INVALID_FILL: "TRADE_RETCODE_INVALID_FILL",
        _TRADE_RETCODE_TOO_MANY_REQUESTS: "TRADE_RETCODE_TOO_MANY_REQUESTS",
    }
    for name in (
        "TRADE_RETCODE_PLACED",
        "TRADE_RETCODE_DONE",
        "TRADE_RETCODE_DONE_PARTIAL",
        "TRADE_RETCODE_INVALID_PRICE",
        "TRADE_RETCODE_INVALID_STOPS",
        "TRADE_RETCODE_TRADE_DISABLED",
        "TRADE_RETCODE_MARKET_CLOSED",
        "TRADE_RETCODE_NO_MONEY",
        "TRADE_RETCODE_TIMEOUT",
        "TRADE_RETCODE_REQUOTE",
        "TRADE_RETCODE_PRICE_CHANGED",
        "TRADE_RETCODE_PRICE_OFF",
        "TRADE_RETCODE_INVALID_FILL",
        "TRADE_RETCODE_TOO_MANY_REQUESTS",
    ):
        code = getattr(mt5_module, name, None)
        if isinstance(code, int) and code == retcode:
            return name
    return known.get(retcode, "")


_RETCODE_ERROR_CODES: dict[int, str] = {
    _TRADE_RETCODE_INVALID_PRICE: "invalid_price",
    _TRADE_RETCODE_INVALID_STOPS: "invalid_stop_distance",
    _TRADE_RETCODE_TRADE_DISABLED: "trade_disabled",
    _TRADE_RETCODE_MARKET_CLOSED: "market_closed",
    _TRADE_RETCODE_NO_MONEY: "not_enough_money",
    _TRADE_RETCODE_TIMEOUT: "bridge_timeout",
    _TRADE_RETCODE_REQUOTE: "requote",
    _TRADE_RETCODE_PRICE_CHANGED: "price_changed",
    _TRADE_RETCODE_PRICE_OFF: "price_off",
    _TRADE_RETCODE_TOO_MANY_REQUESTS: "too_many_requests",
    _TRADE_RETCODE_INVALID_FILL: "invalid_filling_mode",
}


def _retcode_comment_error_code(retcode: int, comment: str) -> str:
    mapped = _RETCODE_ERROR_CODES.get(int(retcode or 0), "")
    if mapped:
        return mapped
    text = str(comment or "").strip().lower()
    if "market closed" in text:
        return "market_closed"
    if "invalid stops" in text or "invalid stop" in text:
        return "invalid_stop_distance"
    if "invalid price" in text:
        return "invalid_price"
    if "price off" in text:
        return "price_off"
    if "timeout" in text:
        return "bridge_timeout"
    return ""


def _retcode_comment_from_payload(payload: dict[str, Any]) -> tuple[int, str]:
    candidates: list[dict[str, Any]] = []
    if isinstance(payload, dict):
        candidates.append(payload)
        result = payload.get("result")
        if isinstance(result, dict):
            candidates.append(result)
        nested_payload = payload.get("payload")
        if isinstance(nested_payload, dict):
            candidates.append(nested_payload)
            nested_result = nested_payload.get("result")
            if isinstance(nested_result, dict):
                candidates.append(nested_result)
    retcode = 0
    comment = ""
    for item in candidates:
        if retcode <= 0:
            try:
                retcode = int(item.get("retcode") or 0)
            except Exception:
                retcode = 0
        if not comment:
            comment = str(item.get("comment") or item.get("message") or item.get("error") or "").strip()
    return retcode, comment


def execution_error_code_from_payload(payload: dict[str, Any], *, default_reason: str = "execution_rejected") -> str:
    retcode, comment = _retcode_comment_from_payload(payload)
    mapped = _retcode_comment_error_code(retcode, comment)
    if mapped:
        return mapped
    reason = _normalize_text(default_reason)
    if not reason or reason in {"unknown", "execution_failed"}:
        return "execution_rejected"
    return reason


def _pending_order_type_text(payload: dict[str, Any]) -> str:
    return _normalize_text(payload.get("order_type") or payload.get("type"))


def _is_pending_limit_request(payload: dict[str, Any]) -> bool:
    entry_type = _normalize_text(payload.get("entry_type") or "market")
    order_type = _pending_order_type_text(payload)
    return (
        entry_type in {"limit", "pending_limit", "buy_limit", "sell_limit"}
        or _payload_bool(payload.get("pending_order"))
        or order_type in {"buy_limit", "sell_limit"}
    )


def _side_from_payload(payload: dict[str, Any], normalized_fallback: str = "") -> str:
    for raw in (
        payload.get("side"),
        payload.get("order_side"),
        payload.get("order_type"),
        payload.get("type"),
        payload.get("entry_type"),
        normalized_fallback,
    ):
        text = _normalize_text(raw)
        if text in {"buy", "buy_limit", "order_type_buy_limit"}:
            return "buy"
        if text in {"sell", "sell_limit", "order_type_sell_limit"}:
            return "sell"
    return ""


def _symbol_info(mt5_module, symbol: str):
    if not getattr(mt5_module, "symbol_info", None):
        return None
    try:
        return mt5_module.symbol_info(symbol)
    except Exception:
        return None


def _symbol_min_trade_distance(mt5_module, symbol: str) -> float:
    info = _symbol_info(mt5_module, symbol)
    if info is None:
        return 0.0
    try:
        point = float(getattr(info, "point", 0.0) or 0.0)
    except Exception:
        point = 0.0
    if point <= 0.0:
        return 0.0
    try:
        stops_level = int(getattr(info, "trade_stops_level", 0) or 0)
    except Exception:
        stops_level = 0
    try:
        freeze_level = int(getattr(info, "trade_freeze_level", 0) or 0)
    except Exception:
        freeze_level = 0
    return max(0, stops_level, freeze_level) * point


def _symbol_supports_limit_orders(mt5_module, symbol: str) -> tuple[bool, str]:
    info = _symbol_info(mt5_module, symbol)
    if info is None:
        return False, "symbol_info_unavailable"
    raw_order_mode = getattr(info, "order_mode", None)
    if raw_order_mode in (None, ""):
        return True, ""
    try:
        order_mode = int(raw_order_mode or 0)
    except Exception:
        return True, ""
    if order_mode <= 0:
        return True, ""
    limit_flag = int(getattr(mt5_module, "SYMBOL_ORDER_LIMIT", 2) or 2)
    if limit_flag > 0 and not (order_mode & limit_flag):
        return False, "pending_limit_orders_not_supported"
    return True, ""


def _validate_pending_limit_price(mt5_module, symbol: str, *, side: str, price: float) -> tuple[bool, str]:
    if mt5_module is None:
        return False, "mt5_unavailable"
    if getattr(mt5_module, "ORDER_TYPE_BUY_LIMIT", None) is None or getattr(mt5_module, "ORDER_TYPE_SELL_LIMIT", None) is None:
        return False, "pending_limit_orders_not_supported"
    ok, reason = _symbol_supports_limit_orders(mt5_module, symbol)
    if not ok:
        return False, reason
    try:
        tick = mt5_module.symbol_info_tick(symbol)
    except Exception:
        tick = None
    if tick is None:
        return False, "market_tick_unavailable"
    try:
        ask = float(getattr(tick, "ask", 0.0) or 0.0)
    except Exception:
        ask = 0.0
    try:
        bid = float(getattr(tick, "bid", 0.0) or 0.0)
    except Exception:
        bid = 0.0
    min_distance = _symbol_min_trade_distance(mt5_module, symbol)
    if side == "buy":
        if ask <= 0.0:
            return False, "market_ask_unavailable"
        if price >= ask:
            return False, "buy_limit_price_not_below_ask"
        if min_distance > 0.0 and (ask - price) < min_distance:
            return False, "buy_limit_price_inside_stop_level"
        return True, ""
    if side == "sell":
        if bid <= 0.0:
            return False, "market_bid_unavailable"
        if price <= bid:
            return False, "sell_limit_price_not_above_bid"
        if min_distance > 0.0 and (price - bid) < min_distance:
            return False, "sell_limit_price_inside_stop_level"
        return True, ""
    return False, "unsupported_pending_limit_side"


def normalize_order_type(mt5_module, raw: Any) -> tuple[int | None, str]:
    text = _normalize_text(raw)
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


def _result_retcode(raw: dict[str, Any]) -> int:
    try:
        return int(raw.get("retcode") or 0)
    except Exception:
        return 0


def _result_order_ticket(raw: dict[str, Any]) -> int:
    for key in ("order", "deal", "ticket"):
        try:
            value = int(raw.get(key) or 0)
        except Exception:
            value = 0
        if value > 0:
            return value
    return 0


def _result_deal_ticket(raw: dict[str, Any]) -> int:
    try:
        return int(raw.get("deal") or 0)
    except Exception:
        return 0


def _pending_acceptance_status(*, pending_limit: bool, retcode: int, order_ticket: int, deal_ticket: int, order_type_label: str, mt5_module=None) -> str:
    if (
        pending_limit
        and retcode in success_codes(mt5_module)
        and order_ticket > 0
        and deal_ticket <= 0
        and order_type_label in {"BUY_LIMIT", "SELL_LIMIT", "BUY_STOP", "SELL_STOP"}
    ):
        return "PENDING_ACCEPTED"
    if retcode in success_codes(mt5_module):
        return "ACCEPTED"
    return "REJECTED"


def _place_order_result_payload(
    *,
    request: dict[str, Any],
    raw: dict[str, Any],
    attempts: int,
    pending_limit: bool,
    mt5_module=None,
    order_type_label: str = "",
    limit_price: float = 0.0,
    entry_reference_price: float = 0.0,
    sl_tp: dict[str, Any] | None = None,
    error: str = "",
    error_code: str = "",
) -> dict[str, Any]:
    retcode = _result_retcode(raw)
    order_ticket = _result_order_ticket(raw)
    deal_ticket = _result_deal_ticket(raw)
    sl_tp = dict(sl_tp or {})
    payload: dict[str, Any] = {
        "request": request,
        "result": raw,
        "attempts": attempts,
        "retcode": retcode,
        "retcode_name": _retcode_name(mt5_module, retcode) if retcode else "",
        "retcode_message": str(raw.get("comment") or ""),
        "execution_status": _pending_acceptance_status(
            pending_limit=pending_limit,
            retcode=retcode,
            order_ticket=order_ticket,
            deal_ticket=deal_ticket,
            order_type_label=order_type_label,
            mt5_module=mt5_module,
        ) if retcode else "",
        "entry_reference_price": entry_reference_price,
        "sl_tp_unit": sl_tp.get("sl_tp_unit", ""),
        "sl_distance": float(sl_tp.get("sl_distance") or 0.0),
        "tp_distance": float(sl_tp.get("tp_distance") or 0.0),
        "final_sl_abs": float(sl_tp.get("final_sl_abs") or 0.0),
        "final_tp_abs": float(sl_tp.get("final_tp_abs") or 0.0),
    }
    if error:
        payload["error"] = error
    if error_code:
        payload["reason"] = error_code
        payload["error_code"] = error_code
    if order_ticket > 0:
        payload["order"] = order_ticket
    if pending_limit:
        payload.update(
            {
                "entry_type": "limit",
                "order_type": order_type_label,
                "pending_order": True,
                "limit_price": limit_price,
            }
        )
    return payload


def _place_order_reject_payload(
    reason: str,
    *,
    pending_limit: bool = False,
    order_type_label: str = "",
    limit_price: float = 0.0,
    entry_reference_price: float = 0.0,
    sl_tp: dict[str, Any] | None = None,
) -> dict[str, Any]:
    payload = _place_order_result_payload(
        request={},
        raw={},
        attempts=0,
        pending_limit=pending_limit,
        order_type_label=order_type_label,
        limit_price=limit_price,
        entry_reference_price=entry_reference_price,
        sl_tp=sl_tp,
        error=reason,
        error_code=reason,
    )
    payload["accepted"] = False
    payload["reason"] = reason
    payload["error_code"] = reason
    return payload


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


def _payload_cancel_target(payload: dict[str, Any]) -> tuple[int, str]:
    saw_value = False
    for key in ("order", "ticket", "order_ticket", "pending_order_ticket"):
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
    return 0, "invalid_order" if saw_value else "missing_order"


def _validate_position_magic(position: Any, payload: dict[str, Any]) -> tuple[bool, str]:
    expected = _payload_magic(payload)
    try:
        actual = int(getattr(position, "magic", 0) or 0)
    except Exception:
        actual = 0
    if actual > 0 and expected > 0 and actual != expected:
        return False, "position_magic_mismatch"
    return True, ""


def _validate_order_magic(order: Any, payload: dict[str, Any]) -> tuple[bool, str]:
    expected = _payload_magic(payload)
    try:
        actual = int(getattr(order, "magic", 0) or 0)
    except Exception:
        actual = 0
    if actual > 0 and expected > 0 and actual != expected:
        return False, "order_magic_mismatch"
    return True, ""


def _order_ticket_value(order: Any) -> int:
    for attr in ("ticket", "order"):
        try:
            value = int(getattr(order, attr, 0) or 0)
        except Exception:
            value = 0
        if value > 0:
            return value
    return 0


def _order_symbol_value(order: Any) -> str:
    return str(getattr(order, "symbol", "") or "").strip()


def _order_magic_value(order: Any) -> int:
    try:
        return int(getattr(order, "magic", 0) or 0)
    except Exception:
        return 0


def _bulk_cancel_scope(payload: dict[str, Any]) -> tuple[bool, str, str, int]:
    command_type = str(payload.get("command_type") or "").strip().upper()
    expected_magic = _payload_magic(payload)
    symbol = str(payload.get("symbol") or payload.get("requested_symbol") or "").strip()
    if command_type == "CANCEL_ALL_PENDING_BY_MAGIC":
        if expected_magic <= 0:
            return False, "missing_magic", symbol, expected_magic
        return True, "", symbol, expected_magic
    if command_type == "CANCEL_PENDING_BY_SYMBOL_ACCOUNT":
        if not symbol:
            return False, "missing_symbol", symbol, expected_magic
        return True, "", symbol, expected_magic
    return False, "unsupported_cancel_pending_command", symbol, expected_magic


def _bulk_cancel_order_matches(order: Any, *, command_type: str, symbol: str, expected_magic: int) -> bool:
    order_symbol = _order_symbol_value(order)
    order_magic = _order_magic_value(order)
    if command_type == "CANCEL_ALL_PENDING_BY_MAGIC":
        if order_magic != expected_magic:
            return False
        if symbol and order_symbol.upper() != symbol.upper():
            return False
        return True
    if command_type == "CANCEL_PENDING_BY_SYMBOL_ACCOUNT":
        if order_symbol.upper() != symbol.upper():
            return False
        if expected_magic > 0 and order_magic > 0 and order_magic != expected_magic:
            return False
        return True
    return False


def place_order(mt5_module, payload: dict[str, Any]) -> tuple[bool, str, dict[str, Any]]:
    ok, reason = _require_command_id(payload)
    if not ok:
        return False, reason, {}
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

    if getattr(mt5_module, "symbol_select", None):
        try:
            mt5_module.symbol_select(symbol, True)
        except Exception:
            pass

    command_id_str = str(payload.get("command_id") or payload.get("idempotency_key") or "")
    pending_limit = _is_pending_limit_request(payload)
    order_type_label = ""
    limit_price = 0.0
    entry_reference_price = 0.0
    sl_tp: dict[str, Any] = {}
    if pending_limit:
        side = _side_from_payload(payload)
        if not side:
            return False, "unsupported_pending_limit_side", _place_order_reject_payload("unsupported_pending_limit_side", pending_limit=True)
        limit_price = _limit_price(payload)
        order_type_label = "BUY_LIMIT" if side == "buy" else "SELL_LIMIT"
        entry_reference_price = limit_price
        sl_tp = _sl_tp_context(
            payload,
            side=side,
            entry_reference_price=entry_reference_price,
            mt5_module=mt5_module,
            symbol=symbol,
        )
        if limit_price <= 0.0:
            return False, "missing_limit_price", _place_order_reject_payload(
                "missing_limit_price",
                pending_limit=True,
                order_type_label=order_type_label,
                sl_tp=sl_tp,
            )
        if _payload_bool(payload.get("require_sl_tp")) and (
            float(sl_tp.get("final_sl_abs") or 0.0) <= 0.0 or float(sl_tp.get("final_tp_abs") or 0.0) <= 0.0
        ):
            return False, "missing_required_sl_tp", _place_order_reject_payload(
                "missing_required_sl_tp",
                pending_limit=True,
                order_type_label=order_type_label,
                limit_price=limit_price,
                entry_reference_price=entry_reference_price,
                sl_tp=sl_tp,
            )
        ok, reason = _validate_pending_limit_price(mt5_module, symbol, side=side, price=limit_price)
        if not ok:
            return False, reason, _place_order_reject_payload(
                reason,
                pending_limit=True,
                order_type_label=order_type_label,
                limit_price=limit_price,
                entry_reference_price=entry_reference_price,
                sl_tp=sl_tp,
            )
        pending_order_type = (
            getattr(mt5_module, "ORDER_TYPE_BUY_LIMIT", None)
            if side == "buy"
            else getattr(mt5_module, "ORDER_TYPE_SELL_LIMIT", None)
        )
        if pending_order_type is None:
            return False, "pending_limit_orders_not_supported", _place_order_reject_payload(
                "pending_limit_orders_not_supported",
                pending_limit=True,
                order_type_label=order_type_label,
                limit_price=limit_price,
                entry_reference_price=entry_reference_price,
                sl_tp=sl_tp,
            )
        request = {
            "action": getattr(mt5_module, "TRADE_ACTION_PENDING", 5),
            "symbol": symbol,
            "volume": volume,
            "type": pending_order_type,
            "price": limit_price,
            "sl": float(sl_tp.get("final_sl_abs") or 0.0),
            "tp": float(sl_tp.get("final_tp_abs") or 0.0),
            "magic": int(payload.get("magic") or 0),
            "comment": _trace_comment(payload, "cntx-runner"),
            "type_time": getattr(mt5_module, "ORDER_TIME_GTC", 0),
        }
    else:
        order_type, normalized = normalize_order_type(mt5_module, payload.get("type") or payload.get("side"))
        if order_type is None:
            return False, "unsupported_order_type", _place_order_reject_payload("unsupported_order_type")
        try:
            price = float(payload.get("price") or 0.0)
        except Exception:
            price = 0.0
        if price <= 0:
            side = "buy" if "buy" in normalized else "sell"
            price = symbol_tick_price(mt5_module, symbol, side=side)
        else:
            side = "buy" if "buy" in normalized else "sell"
        entry_reference_price = _first_positive_float(payload, ("price", "entry_price")) or price
        order_type_label = "BUY" if side == "buy" else "SELL"
        sl_tp = _sl_tp_context(
            payload,
            side=side,
            entry_reference_price=entry_reference_price,
            mt5_module=mt5_module,
            symbol=symbol,
        )
        if _payload_bool(payload.get("require_sl_tp")) and (
            float(sl_tp.get("final_sl_abs") or 0.0) <= 0.0 or float(sl_tp.get("final_tp_abs") or 0.0) <= 0.0
        ):
            return False, "missing_required_sl_tp", _place_order_reject_payload(
                "missing_required_sl_tp",
                order_type_label=order_type_label,
                entry_reference_price=entry_reference_price,
                sl_tp=sl_tp,
            )
        request = {
            "action": getattr(mt5_module, "TRADE_ACTION_DEAL", 1),
            "symbol": symbol,
            "volume": volume,
            "type": order_type,
            "price": price,
            "sl": float(sl_tp.get("final_sl_abs") or 0.0),
            "tp": float(sl_tp.get("final_tp_abs") or 0.0),
            "deviation": int(payload.get("deviation") or 20),
            "magic": int(payload.get("magic") or 0),
            "comment": _trace_comment(payload, "cntx-runner"),
            "type_time": int(payload.get("type_time") or getattr(mt5_module, "ORDER_TIME_GTC", 0)),
            "type_filling": _pick_filling_mode(mt5_module, symbol, payload),
        }

    _log.info(
        "place_order preflight",
        extra={
            "phase": "place_order_preflight",
            "command_id": command_id_str,
            "account_login": payload.get("login") or payload.get("account_login") or payload.get("mt5_login"),
            "symbol": symbol,
            "side": side,
            "entry_type": "limit" if pending_limit else "market",
            "order_type": order_type_label,
            "runner_order_contract_version": _contract_version(payload),
            "sl_tp_unit": sl_tp.get("sl_tp_unit", ""),
            "entry_reference_price": entry_reference_price,
            "limit_price": limit_price,
            "sl_distance": sl_tp.get("sl_distance", 0.0),
            "tp_distance": sl_tp.get("tp_distance", 0.0),
            "final_sl_abs": sl_tp.get("final_sl_abs", 0.0),
            "final_tp_abs": sl_tp.get("final_tp_abs", 0.0),
            "volume": volume,
            "magic": int(payload.get("magic") or 0),
            "signal_id": payload.get("signal_id"),
            "bot_code": payload.get("bot_code"),
            "strategy_code": payload.get("strategy_code") or payload.get("strategy_id"),
            "signal_role": payload.get("signal_role"),
        },
    )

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
    retcode = _result_retcode(raw)
    order_ticket = _result_order_ticket(raw)
    accepted = retcode in success_codes(mt5_module)
    error_code = "" if accepted else execution_error_code_from_payload(raw, default_reason="order_send_failed")
    error_message = "" if accepted else str(raw.get("comment") or raw.get("retcode") or error_code)
    log_method = _log.info if accepted else _log.warning
    log_method(
        "order_send completed",
        extra={
            "phase": "place_order",
            "symbol": symbol,
            "command_id": command_id_str,
            "retcode": retcode,
            "retcode_name": _retcode_name(mt5_module, retcode),
            "order": order_ticket,
            "position": raw.get("position") or raw.get("deal") or "",
            "price_open": raw.get("price") or request.get("price"),
            "price_requested": request.get("price"),
            "final_sl_abs": sl_tp.get("final_sl_abs", 0.0),
            "final_tp_abs": sl_tp.get("final_tp_abs", 0.0),
            "pending_order": bool(pending_limit),
            "order_type": order_type_label,
            "attempts": attempts,
            "accepted": accepted,
            "error": error_message,
            "error_code": error_code,
        },
    )
    if accepted and attempts > 1:
        _log.info(
            "order_send succeeded after retry",
            extra={
                "phase": "place_order",
                "symbol": symbol,
                "command_id": command_id_str,
                "attempts": attempts,
                "retcode": retcode,
            },
        )
    return accepted, str(raw.get("comment") or raw.get("retcode") or "") if accepted else error_code, _place_order_result_payload(
        request=request,
        raw=raw,
        attempts=attempts,
        pending_limit=pending_limit,
        mt5_module=mt5_module,
        order_type_label=order_type_label,
        limit_price=limit_price,
        entry_reference_price=entry_reference_price,
        sl_tp=sl_tp,
        error=error_message,
        error_code=error_code,
    )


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
    error_code = "" if accepted else execution_error_code_from_payload(raw, default_reason="close_failed")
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
    payload_out = {"request": request, "result": raw, "attempts": attempts}
    if not accepted:
        payload_out.update(
            {
                "reason": error_code,
                "error_code": error_code,
                "error": str(raw.get("comment") or raw.get("retcode") or error_code),
            }
        )
    return accepted, str(raw.get("comment") or raw.get("retcode") or "") if accepted else error_code, payload_out


def cancel_order(mt5_module, payload: dict[str, Any]) -> tuple[bool, str, dict[str, Any]]:
    ok, reason = _require_command_id(payload)
    if not ok:
        return False, reason, {}
    ok, reason = _validate_magic(payload)
    if not ok:
        return False, reason, {}
    target, reason = _payload_cancel_target(payload)
    if target <= 0:
        return False, reason, {}
    orders_get = getattr(mt5_module, "orders_get", None)
    if not callable(orders_get):
        return False, "orders_get_unavailable", {}
    orders = list(orders_get(ticket=target) or [])
    if not orders:
        return False, "order_not_found", {}
    order = orders[0]
    ok, reason = _validate_order_magic(order, payload)
    if not ok:
        return False, reason, {}
    symbol = str(getattr(order, "symbol", "") or payload.get("symbol") or "").strip()
    if not symbol:
        return False, "missing_symbol", {}
    ok, reason = _validate_symbol_policy(symbol, payload)
    if not ok:
        return False, reason, {}
    request = {
        "action": getattr(mt5_module, "TRADE_ACTION_REMOVE", 8),
        "order": target,
        "symbol": symbol,
        "magic": int(payload.get("magic") or 0),
        "comment": _trace_comment(payload, "cntx-cancel"),
    }
    command_id_str = str(payload.get("command_id") or payload.get("idempotency_key") or "")
    result, raw, attempts = _send_order_with_retry(
        mt5_module,
        request,
        symbol=symbol,
        command_id=command_id_str,
        operation="CANCEL_ORDER",
    )
    if result is None:
        last_err = str(mt5_module.last_error() if mt5_module else "cancel_failed")
        _log.error(
            "cancel_order returned None",
            extra={
                "phase": "cancel_order",
                "reason": "ipc_no_result",
                "symbol": symbol,
                "ticket": target,
                "command_id": command_id_str,
                "attempts": attempts,
                "last_error": last_err,
                "hint": "pending order may still exist in MT5; verify via orders_get on next sync",
            },
        )
        return False, last_err, {"request": request, "attempts": attempts}
    retcode = _result_retcode(raw)
    accepted = retcode in success_codes(mt5_module)
    error_code = "" if accepted else execution_error_code_from_payload(raw, default_reason="cancel_failed")
    payload_out = {
        "request": request,
        "result": raw,
        "attempts": attempts,
        "retcode": retcode,
        "retcode_name": _retcode_name(mt5_module, retcode),
        "retcode_message": str(raw.get("comment") or ""),
        "order": target,
        "ticket": target,
        "pending_order": True,
        "execution_status": "CANCELLED" if accepted else "REJECTED",
    }
    if not accepted:
        payload_out["error"] = str(raw.get("comment") or raw.get("retcode") or error_code)
        payload_out["reason"] = error_code
        payload_out["error_code"] = error_code
    return accepted, str(raw.get("comment") or raw.get("retcode") or "") if accepted else error_code, payload_out


def cancel_pending_orders(mt5_module, payload: dict[str, Any]) -> tuple[bool, str, dict[str, Any]]:
    ok, reason = _require_command_id(payload)
    if not ok:
        return False, reason, {}
    ok, reason, symbol, expected_magic = _bulk_cancel_scope(payload)
    if not ok:
        return False, reason, {}
    if symbol:
        ok, reason = _validate_symbol_policy(symbol, payload)
        if not ok:
            return False, reason, {}
    orders_get = getattr(mt5_module, "orders_get", None)
    if not callable(orders_get):
        return False, "orders_get_unavailable", {}

    command_type = str(payload.get("command_type") or "").strip().upper()
    command_id_str = str(payload.get("command_id") or payload.get("idempotency_key") or "")
    orders = list(orders_get() or [])
    results: list[dict[str, Any]] = []
    matched_count = 0
    cancelled_count = 0
    failed_count = 0
    for order in orders:
        if not _bulk_cancel_order_matches(order, command_type=command_type, symbol=symbol, expected_magic=expected_magic):
            continue
        matched_count += 1
        order_ticket = _order_ticket_value(order)
        order_symbol = _order_symbol_value(order)
        if order_ticket <= 0 or not order_symbol:
            failed_count += 1
            results.append(
                {
                    "order": order_ticket,
                    "symbol": order_symbol,
                    "accepted": False,
                    "error": "invalid_order_snapshot",
                }
            )
            continue
        ok, reason = _validate_symbol_policy(order_symbol, payload)
        if not ok:
            failed_count += 1
            results.append(
                {
                    "order": order_ticket,
                    "symbol": order_symbol,
                    "accepted": False,
                    "error": reason,
                }
            )
            continue
        request = {
            "action": getattr(mt5_module, "TRADE_ACTION_REMOVE", 8),
            "order": order_ticket,
            "symbol": order_symbol,
            "magic": expected_magic,
            "comment": _trace_comment(payload, "cntx-cancel-all"),
        }
        result, raw, attempts = _send_order_with_retry(
            mt5_module,
            request,
            symbol=order_symbol,
            command_id=command_id_str,
            operation=command_type,
        )
        retcode = _result_retcode(raw)
        accepted = result is not None and retcode in success_codes(mt5_module)
        if accepted:
            cancelled_count += 1
        else:
            failed_count += 1
        item = {
            "request": request,
            "result": raw,
            "attempts": attempts,
            "retcode": retcode,
            "retcode_name": _retcode_name(mt5_module, retcode) if retcode else "",
            "retcode_message": str(raw.get("comment") or ""),
            "order": order_ticket,
            "ticket": order_ticket,
            "symbol": order_symbol,
            "magic": _order_magic_value(order),
            "pending_order": True,
            "accepted": accepted,
            "execution_status": "CANCELLED" if accepted else "REJECTED",
        }
        if not accepted:
            error_code = execution_error_code_from_payload(raw, default_reason="cancel_failed")
            item["error"] = str(raw.get("comment") or raw.get("retcode") or error_code)
            item["reason"] = error_code
            item["error_code"] = error_code
        results.append(item)

    if matched_count <= 0:
        return True, "no_matching_pending_orders", {
            "command_type": command_type,
            "pending_order": True,
            "execution_status": "NO_MATCHING_PENDING_ORDERS",
            "matched_count": 0,
            "cancelled_count": 0,
            "failed_count": 0,
            "symbol": symbol,
            "magic": expected_magic,
            "results": [],
        }

    accepted_all = failed_count == 0
    return accepted_all, "ok" if accepted_all else "pending_cancel_partial_failed", {
        "command_type": command_type,
        "pending_order": True,
        "execution_status": "CANCELLED" if accepted_all else "PARTIAL_FAILED",
        "matched_count": matched_count,
        "cancelled_count": cancelled_count,
        "failed_count": failed_count,
        "symbol": symbol,
        "magic": expected_magic,
        "results": results,
    }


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

