from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any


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
    if upper == "MODIFY_ORDER":
        return "RUNTIME_LOG"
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
    if upper == "MODIFY_ORDER":
        return "Order modification applied"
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


def place_order(mt5_module, payload: dict[str, Any]) -> tuple[bool, str, dict[str, Any]]:
    order_type, normalized = normalize_order_type(mt5_module, payload.get("type") or payload.get("side"))
    if order_type is None:
        return False, "unsupported_order_type", {}
    symbol = str(payload.get("symbol") or "").strip()
    volume = float(payload.get("volume") or 0.0)
    if not symbol or volume <= 0:
        return False, "missing_symbol_or_volume", {}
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
        "comment": str(payload.get("comment") or "spider-runner"),
        "type_time": int(payload.get("type_time") or getattr(mt5_module, "ORDER_TIME_GTC", 0)),
        "type_filling": int(payload.get("type_filling") or getattr(mt5_module, "ORDER_FILLING_IOC", 1)),
    }
    result = mt5_module.order_send(request)
    if result is None:
        return False, str(mt5_module.last_error() if mt5_module else "order_send_failed"), {"request": request}
    raw = result._asdict() if hasattr(result, "_asdict") else {"result": str(result)}
    accepted = int(raw.get("retcode") or 0) in success_codes(mt5_module)
    return accepted, str(raw.get("comment") or raw.get("retcode") or ""), {"request": request, "result": raw}


def modify_order(mt5_module, payload: dict[str, Any]) -> tuple[bool, str, dict[str, Any]]:
    target = int(payload.get("position") or payload.get("ticket") or 0)
    if target <= 0:
        return False, "missing_ticket", {}
    request = {
        "action": getattr(mt5_module, "TRADE_ACTION_SLTP", 6),
        "position": target,
        "sl": float(payload.get("sl") or 0.0),
        "tp": float(payload.get("tp") or 0.0),
        "comment": str(payload.get("comment") or "spider-runner-modify"),
    }
    result = mt5_module.order_send(request)
    if result is None:
        return False, str(mt5_module.last_error() if mt5_module else "modify_failed"), {"request": request}
    raw = result._asdict() if hasattr(result, "_asdict") else {"result": str(result)}
    accepted = int(raw.get("retcode") or 0) in success_codes(mt5_module)
    return accepted, str(raw.get("comment") or raw.get("retcode") or ""), {"request": request, "result": raw}


def close_order(mt5_module, payload: dict[str, Any]) -> tuple[bool, str, dict[str, Any]]:
    target = int(payload.get("position") or payload.get("ticket") or 0)
    if target <= 0:
        return False, "missing_position", {}
    positions = list(mt5_module.positions_get(ticket=target) or [])
    if not positions:
        return False, "position_not_found", {}
    position = positions[0]
    symbol = str(getattr(position, "symbol", "") or payload.get("symbol") or "").strip()
    volume = float(payload.get("volume") or getattr(position, "volume", 0.0) or 0.0)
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
        "comment": str(payload.get("comment") or "spider-runner-close"),
        "type_time": getattr(mt5_module, "ORDER_TIME_GTC", 0),
        "type_filling": getattr(mt5_module, "ORDER_FILLING_IOC", 1),
    }
    result = mt5_module.order_send(request)
    if result is None:
        return False, str(mt5_module.last_error() if mt5_module else "close_failed"), {"request": request}
    raw = result._asdict() if hasattr(result, "_asdict") else {"result": str(result)}
    accepted = int(raw.get("retcode") or 0) in success_codes(mt5_module)
    return accepted, str(raw.get("comment") or raw.get("retcode") or ""), {"request": request, "result": raw}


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

