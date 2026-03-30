from __future__ import annotations

import logging
from typing import Any, Dict, Optional

log = logging.getLogger(__name__)

TRADE_RETCODE_DONE = 10009
TRADE_RETCODE_DONE_PARTIAL = 10010
TRADE_RETCODE_PLACED = 10008
TRADE_RETCODE_NO_CHANGES = 10025
RETCODE_MARKET_CLOSED = 10018
RETCODE_INVALID_STOPS = 10016
RETCODE_INVALID_VOLUME = 10014
RETCODE_REQUOTE = 10004


def _get_last_error(adapter: Any) -> Any:
    try:
        return adapter.last_error() if hasattr(adapter, "last_error") and callable(getattr(adapter, "last_error")) else None
    except Exception:
        return None


def _is_success_retcode(retcode: int) -> bool:
    return int(retcode) in (
        TRADE_RETCODE_DONE,
        TRADE_RETCODE_DONE_PARTIAL,
        TRADE_RETCODE_PLACED,
        TRADE_RETCODE_NO_CHANGES,
    )


def _response_snapshot(res: Any) -> str:
    if res is None:
        return "response=None"
    return (
        f"retcode={getattr(res, 'retcode', None)} "
        f"comment={getattr(res, 'comment', '')} "
        f"order={getattr(res, 'order', None)} "
        f"deal={getattr(res, 'deal', None)} "
        f"volume={getattr(res, 'volume', None)} "
        f"price={getattr(res, 'price', None)} "
        f"request_id={getattr(res, 'request_id', None)}"
    )


def safe_order_send(
    adapter: Any,
    request: Dict[str, Any],
    account_id: Optional[int] = None,
) -> Any:
    req = request or {}
    log.debug(
        "[MT5] order_send request: symbol=%s volume=%s type=%s price=%s sl=%s tp=%s",
        req.get("symbol"), req.get("volume"), req.get("type"),
        req.get("price"), req.get("sl"), req.get("tp"),
    )
    try:
        res = adapter.order_send(req)
    except Exception as e:
        log.exception("[MT5] order_send exception: %s", e)
        return None

    if res is None:
        le = _get_last_error(adapter)
        log.critical("[MT5] order_send returned None. last_error=%s req=%s", le, req)
        return None

    retcode = int(getattr(res, "retcode", -1) or -1)
    comment = getattr(res, "comment", "") or ""
    snapshot = _response_snapshot(res)

    if not _is_success_retcode(retcode):
        if retcode == RETCODE_MARKET_CLOSED:
            log.warning("[MT5] order_send Market Closed (10018). %s req=%s", snapshot, req)
        elif retcode == RETCODE_INVALID_STOPS:
            log.warning("[MT5] order_send Invalid Stops (10016). %s req=%s", snapshot, req)
        elif retcode == RETCODE_INVALID_VOLUME:
            log.warning("[MT5] order_send Invalid Volume (10014). %s req=%s", snapshot, req)
        elif retcode == RETCODE_REQUOTE:
            log.warning("[MT5] order_send Requote (10004). %s req=%s", snapshot, req)
        else:
            log.warning("[MT5] order_send failed. %s req=%s", snapshot, req)
    else:
        log.info("[MT5] order_send success. %s", snapshot)

    return res


def safe_copy_rates(
    adapter: Any,
    symbol: str,
    timeframe: int,
    from_pos: int,
    count: int,
    account_id: Optional[int] = None,
) -> Any:
    try:
        out = adapter.copy_rates_from(symbol, timeframe, from_pos, count)
    except Exception as e:
        log.exception("[MT5] copy_rates_from exception: symbol=%s timeframe=%s %s", symbol, timeframe, e)
        return None
    if out is None or (hasattr(out, "__len__") and len(out) == 0):
        le = _get_last_error(adapter)
        log.warning(
            "[MT5] copy_rates_from returned None/Empty for symbol=%s timeframe=%s from_pos=%s count=%s. last_error=%s",
            symbol, timeframe, from_pos, count, le,
        )
    return out


def safe_copy_ticks(
    adapter: Any,
    symbol: str,
    from_ms: int,
    count: int,
    flags: int,
    account_id: Optional[int] = None,
) -> Any:
    try:
        out = adapter.copy_ticks_from(symbol, from_ms, count, flags)
    except Exception as e:
        log.exception("[MT5] copy_ticks_from exception: symbol=%s %s", symbol, e)
        return None
    if out is None or (hasattr(out, "__len__") and len(out) == 0):
        le = _get_last_error(adapter)
        log.warning(
            "[MT5] copy_ticks_from returned None/Empty for symbol=%s from_ms=%s count=%s. last_error=%s",
            symbol, from_ms, count, le,
        )
    return out


class MT5ExecutionGateway:
    """Shared execution gateway: wraps an adapter and exposes safe_order_send, safe_copy_rates, safe_copy_ticks."""

    def __init__(self, adapter: Any, account_id: Optional[int] = None) -> None:
        self._adapter = adapter
        self._account_id = account_id

    def safe_order_send(self, request: Dict[str, Any]) -> Any:
        return safe_order_send(self._adapter, request, account_id=self._account_id)

    def safe_copy_rates(self, symbol: str, timeframe: int, from_pos: int, count: int) -> Any:
        return safe_copy_rates(self._adapter, symbol, timeframe, from_pos, count, account_id=self._account_id)

    def safe_copy_ticks(self, symbol: str, from_ms: int, count: int, flags: int) -> Any:
        return safe_copy_ticks(self._adapter, symbol, from_ms, count, flags, account_id=self._account_id)

    def last_error(self) -> Any:
        return _get_last_error(self._adapter)


class Mt5ModuleAdapter:
    """Wraps raw MT5 module: order_send, last_error, copy_rates_from (via copy_rates_from_pos), copy_ticks_from."""

    def __init__(self, mt5_module: Any) -> None:
        self._mt5 = mt5_module

    def order_send(self, request: Dict[str, Any]) -> Any:
        return self._mt5.order_send(request) if self._mt5 else None

    def last_error(self) -> Any:
        return getattr(self._mt5, "last_error", lambda: None)()

    def copy_rates_from(self, symbol: str, timeframe: int, from_pos: int, count: int) -> Any:
        return getattr(self._mt5, "copy_rates_from_pos", lambda *a, **k: None)(symbol, timeframe, from_pos, count)

    def copy_ticks_from(self, symbol: str, from_ms: int, count: int, flags: int) -> Any:
        return getattr(self._mt5, "copy_ticks_from", lambda *a, **k: None)(symbol, from_ms, count, flags)
