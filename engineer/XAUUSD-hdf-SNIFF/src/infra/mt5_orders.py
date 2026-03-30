from __future__ import annotations

import logging
import os
import time
from typing import Any, Dict, Optional, Tuple

import MetaTrader5 as mt5

from domain.models import Action, ActionType, Side
from infra.mt5_execution_gateway import Mt5ModuleAdapter, safe_order_send

log = logging.getLogger(__name__)

_dca_mt5_adapter = None


def get_dca_adapter():
    global _dca_mt5_adapter
    if _dca_mt5_adapter is None:
        _dca_mt5_adapter = Mt5ModuleAdapter(mt5)
    return _dca_mt5_adapter


_BACKOFF_UNTIL: Dict[int, float] = {}
_BACKOFF_REASON: Dict[int, str] = {}


def _now() -> float:
    return time.time()


def _set_backoff(ticket: int, sec: float, reason: str) -> None:
    try:
        t = int(ticket)
        if t <= 0:
            return
        until = _now() + float(sec)
        prev = float(_BACKOFF_UNTIL.get(t, 0.0) or 0.0)
        if until > prev:
            _BACKOFF_UNTIL[t] = until
            _BACKOFF_REASON[t] = str(reason)
    except Exception:
        pass


def _in_backoff(ticket: int) -> Optional[str]:
    try:
        t = int(ticket)
        if t <= 0:
            return None
        until = float(_BACKOFF_UNTIL.get(t, 0.0) or 0.0)
        if until <= 0:
            return None
        if _now() < until:
            return str(_BACKOFF_REASON.get(t, "BACKOFF"))
        _BACKOFF_UNTIL.pop(t, None)
        _BACKOFF_REASON.pop(t, None)
        return None
    except Exception:
        return None


def _ensure_symbol(symbol: str) -> Tuple[bool, str, Any]:
    info = mt5.symbol_info(symbol)
    if info is None:
        return False, "no symbol_info", None
    if not bool(getattr(info, "visible", True)):
        if not mt5.symbol_select(symbol, True):
            return False, "symbol_select failed", None
        info = mt5.symbol_info(symbol)
        if info is None:
            return False, "no symbol_info after select", None
    return True, "", info


def _pos_side_from_mt5_type(t: int) -> Side:
    return Side.BUY if int(t) == 0 else Side.SELL


def _pick_filling(info: Any) -> int:
    fm = int(getattr(info, "filling_mode", 0) or 0)

    allowed = []
    if fm & getattr(mt5, "SYMBOL_FILLING_FOK", 1):
        allowed.append(getattr(mt5, "ORDER_FILLING_FOK", 0))
    if fm & getattr(mt5, "SYMBOL_FILLING_IOC", 2):
        allowed.append(getattr(mt5, "ORDER_FILLING_IOC", 1))
    if fm & getattr(mt5, "SYMBOL_FILLING_RETURN", 4):
        allowed.append(getattr(mt5, "ORDER_FILLING_RETURN", 2))

    for mode in (
        getattr(mt5, "ORDER_FILLING_RETURN", 2),
        getattr(mt5, "ORDER_FILLING_IOC", 1),
        getattr(mt5, "ORDER_FILLING_FOK", 0),
    ):
        if mode in allowed:
            return mode

    return getattr(mt5, "ORDER_FILLING_RETURN", 2)


def _normalize_volume(vol: float, info: Any) -> float:
    v = float(vol)
    if v <= 0:
        return 0.0
    vmin = float(getattr(info, "volume_min", 0.0) or 0.0)
    vmax = float(getattr(info, "volume_max", 0.0) or 0.0)
    step = float(getattr(info, "volume_step", 0.0) or 0.0)
    if vmin > 0 and v < vmin:
        v = vmin
    if vmax > 0 and v > vmax:
        v = vmax
    if step > 0:
        k = round(v / step)
        v = k * step
        if vmin > 0 and v < vmin:
            v = vmin
    decimals = 2
    if step > 0:
        step_text = f"{step:.12f}".rstrip("0")
        if "." in step_text:
            decimals = max(0, min(8, len(step_text.split(".")[1])))
    return float(round(v, decimals))


def _normalize_price(price: float, info: Any) -> float:
    digits = int(getattr(info, "digits", 0) or 0)
    tick_size = float(getattr(info, "trade_tick_size", 0.0) or 0.0)
    p = float(price)
    if tick_size > 0:
        p = round(p / tick_size) * tick_size
    if digits >= 0:
        p = round(p, digits)
    return float(p)


def _retcode_name(rc: int) -> str:
    if rc == 10009:
        return "DONE"
    if rc == 10010:
        return "DONE_PARTIAL"
    if rc == 10013:
        return "INVALID_REQUEST"
    if rc == 10016:
        return "INVALID_STOPS"
    if rc == 10018:
        return "MARKET_CLOSED"
    if rc == 10025:
        return "NO_CHANGES"
    if rc == 10030:
        return "INVALID_PRICE/REQUEST"
    if rc == 10036:
        return "POSITION_CLOSED"
    if rc == 10039:
        return "CLOSE_EXISTS"
    if rc == 10006:
        return "REJECT"
    if rc == 10004:
        return "REQUOTE"
    if rc == 10008:
        return "TOO_FREQUENT"
    return "RET"


def _is_done(res: Any) -> bool:
    try:
        rc = int(getattr(res, "retcode", 0) or 0)
        return rc in (10009, 10010, 10008, 10025)
    except Exception:
        return False


def _stops_level_points(info: Any) -> int:
    return int(getattr(info, "trade_stops_level", 0) or 0)


def _freeze_level_points(info: Any) -> int:
    return int(getattr(info, "trade_freeze_level", 0) or 0)


def _guard_sltp_by_stops(
    side: Side,
    bid: float,
    ask: float,
    sl: Optional[float],
    tp: Optional[float],
    point: float,
    stops_points: int,
) -> Tuple[Optional[float], Optional[float]]:
    if point <= 0 or stops_points <= 0:
        return sl, tp

    dist = float(stops_points) * float(point)
    b = float(bid)
    a = float(ask)

    out_sl = sl
    out_tp = tp

    if out_sl is not None and float(out_sl) > 0:
        if side == Side.BUY:
            if (b - float(out_sl)) < dist:
                out_sl = None
        else:
            if (float(out_sl) - a) < dist:
                out_sl = None

    if out_tp is not None and float(out_tp) > 0:
        if side == Side.BUY:
            if (float(out_tp) - a) < dist:
                out_tp = None
        else:
            if (b - float(out_tp)) < dist:
                out_tp = None

    return out_sl, out_tp


def _is_in_freeze_zone(
    side: Side,
    bid: float,
    ask: float,
    price: float,
    point: float,
    freeze_points: int,
) -> bool:
    if point <= 0 or freeze_points <= 0 or price <= 0:
        return False
    dist = float(freeze_points) * float(point)
    b = float(bid)
    a = float(ask)
    p = float(price)
    m = a if side == Side.BUY else b
    return abs(p - m) < dist


def _is_emergency_comment(comment: str) -> bool:
    c = str(comment or "").upper()
    return ("EMERGENCY" in c) or ("LOSS_CUT" in c) or ("KILL" in c) or ("CLOSE_ALL" in c) or ("CLOSE ALL" in c)


def _deal_price(symbol: str, side: Side, info: Any) -> Optional[float]:
    tick = mt5.symbol_info_tick(symbol)
    if tick is None:
        return None
    raw = float(tick.ask if side == Side.BUY else tick.bid)
    return _normalize_price(raw, info)


def _result_snapshot(res: Any) -> str:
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


def _trade_context_snapshot() -> str:
    parts: list[str] = []

    try:
        ti = mt5.terminal_info()
    except Exception:
        ti = None
    if ti is not None:
        parts.extend(
            [
                f"connected={getattr(ti, 'connected', None)}",
                f"trade_allowed={getattr(ti, 'trade_allowed', None)}",
                f"tradeapi_disabled={getattr(ti, 'tradeapi_disabled', None)}",
                f"dlls_allowed={getattr(ti, 'dlls_allowed', None)}",
            ]
        )

    try:
        ai = mt5.account_info()
    except Exception:
        ai = None
    if ai is not None:
        parts.extend(
            [
                f"login={getattr(ai, 'login', None)}",
                f"trade_allowed_account={getattr(ai, 'trade_allowed', None)}",
                f"balance={getattr(ai, 'balance', None)}",
                f"equity={getattr(ai, 'equity', None)}",
                f"margin_free={getattr(ai, 'margin_free', None)}",
            ]
        )

    return " ".join(parts) if parts else "terminal/account_info_unavailable"


def _symbol_snapshot(info: Any) -> str:
    if info is None:
        return "symbol_info=None"
    return (
        f"visible={getattr(info, 'visible', None)} "
        f"digits={getattr(info, 'digits', None)} "
        f"point={getattr(info, 'point', None)} "
        f"volume_min={getattr(info, 'volume_min', None)} "
        f"volume_step={getattr(info, 'volume_step', None)} "
        f"volume_max={getattr(info, 'volume_max', None)} "
        f"stops={getattr(info, 'trade_stops_level', None)} "
        f"freeze={getattr(info, 'trade_freeze_level', None)} "
        f"filling_mode={getattr(info, 'filling_mode', None)}"
    )


def _order_check_snapshot(req: Dict[str, Any]) -> str:
    order_check_fn = getattr(mt5, "order_check", None)
    if not callable(order_check_fn):
        return "order_check=unavailable"

    try:
        check = order_check_fn(req)
    except Exception as exc:
        log.warning("[MT5] order_check exception: %s req=%s", exc, req)
        return f"order_check_exception={exc!r}"

    if check is None:
        return f"order_check=None last_error={mt5.last_error()}"

    return (
        f"retcode={getattr(check, 'retcode', None)} "
        f"comment={getattr(check, 'comment', '')} "
        f"balance={getattr(check, 'balance', None)} "
        f"equity={getattr(check, 'equity', None)} "
        f"margin={getattr(check, 'margin', None)} "
        f"margin_free={getattr(check, 'margin_free', None)}"
    )


def _require_magic(magic: Optional[int], where: str) -> int:
    if magic is None:
        raise ValueError(f"{where}: missing magic")
    m = int(magic)
    if m == 0:
        raise ValueError(f"{where}: magic=0 is not allowed (auto-only)")
    return m


def open_market(
    symbol: str,
    side: Side,
    volume: float,
    magic: Optional[int],
    comment: str = "",
    deviation: int = 50,
    sl: Optional[float] = None,
    tp: Optional[float] = None,
    allow_fallback_no_sltp: bool = True,
) -> Tuple[bool, Any]:
    mg = _require_magic(magic, "open_market")

    ok, reason, info = _ensure_symbol(symbol)
    if not ok:
        log.warning("[MT5] open_market blocked before send symbol=%s reason=%s trade=%s", symbol, reason, _trade_context_snapshot())
        return False, reason

    vol = _normalize_volume(volume, info)
    if vol <= 0:
        log.warning(
            "[MT5] open_market blocked invalid volume symbol=%s raw_volume=%s normalized=%s symbol_info=%s",
            symbol,
            volume,
            vol,
            _symbol_snapshot(info),
        )
        return False, f"invalid volume={volume} (normalized={vol})"

    price = _deal_price(symbol, side, info)
    if price is None:
        log.warning("[MT5] open_market blocked no tick symbol=%s trade=%s", symbol, _trade_context_snapshot())
        return False, f"no tick | last_error={mt5.last_error()}"

    point = float(getattr(info, "point", 0.0) or 0.0)
    stops_pts = _stops_level_points(info)

    sl_req = None if sl is None or float(sl) <= 0 else float(_normalize_price(float(sl), info))
    tp_req = None if tp is None or float(tp) <= 0 else float(_normalize_price(float(tp), info))

    tick0 = mt5.symbol_info_tick(symbol)
    if tick0 is None:
        log.warning("[MT5] open_market blocked tick0 none symbol=%s trade=%s", symbol, _trade_context_snapshot())
        return False, f"no tick | last_error={mt5.last_error()}"

    sl_g, tp_g = _guard_sltp_by_stops(
        side=side,
        bid=float(tick0.bid),
        ask=float(tick0.ask),
        sl=sl_req,
        tp=tp_req,
        point=float(point),
        stops_points=int(stops_pts),
    )

    req = {
        "action": mt5.TRADE_ACTION_DEAL,
        "symbol": symbol,
        "volume": float(vol),
        "type": mt5.ORDER_TYPE_BUY if side == Side.BUY else mt5.ORDER_TYPE_SELL,
        "price": float(price),
        "deviation": int(deviation),
        "magic": int(mg),
        "comment": str(comment)[:31],
        "type_time": mt5.ORDER_TIME_GTC,
        "type_filling": _pick_filling(info),
    }

    if sl_req is not None and sl_g is not None:
        req["sl"] = float(sl_g)
    if tp_req is not None and tp_g is not None:
        req["tp"] = float(tp_g)

    check_snapshot = _order_check_snapshot(req)
    log.info(
        "[MT5] open_market preflight symbol=%s side=%s raw_volume=%s normalized_volume=%s price=%s sl=%s tp=%s "
        "symbol_info=[%s] trade=[%s] order_check=[%s]",
        symbol,
        side,
        volume,
        vol,
        req.get("price"),
        req.get("sl"),
        req.get("tp"),
        _symbol_snapshot(info),
        _trade_context_snapshot(),
        check_snapshot,
    )

    log.debug("[MT5] open_market order_send: symbol=%s volume=%s type=%s price=%s sl=%s tp=%s", req.get("symbol"), req.get("volume"), req.get("type"), req.get("price"), req.get("sl"), req.get("tp"))
    res = safe_order_send(get_dca_adapter(), req)
    if res is None:
        log.critical("[MT5] open_market order_send=None last_error=%s req=%s", mt5.last_error(), req)
        return False, f"order_send=None last_error={mt5.last_error()} req={req}"

    if _is_done(res):
        log.info("[MT5] open_market done %s", _result_snapshot(res))
        return True, res

    rc = int(getattr(res, "retcode", 0) or 0)

    if rc in (10004, 10006, 10030):
        time.sleep(0.10)
        p2 = _deal_price(symbol, side, info)
        if p2 is not None:
            req2 = dict(req)
            req2["price"] = float(p2)
            res2 = safe_order_send(get_dca_adapter(), req2)
            if res2 is not None and _is_done(res2):
                log.info("[MT5] open_market retry done %s", _result_snapshot(res2))
                return True, res2

    if allow_fallback_no_sltp and (sl_req is not None or tp_req is not None):
        req3 = dict(req)
        req3.pop("sl", None)
        req3.pop("tp", None)
        log.warning("[MT5] open_market retrying without SLTP symbol=%s prev_retcode=%s req=%s", symbol, rc, req3)
        res3 = safe_order_send(get_dca_adapter(), req3)
        if res3 is None:
            return False, f"retcode={rc}({_retcode_name(rc)}) fallback_send=None last_error={mt5.last_error()} req={req3}"
        if _is_done(res3):
            log.info("[MT5] open_market fallback done %s", _result_snapshot(res3))
            return True, res3
        rc3 = int(getattr(res3, "retcode", 0) or 0)
        return False, f"retcode={rc3}({_retcode_name(rc3)}) last_error={mt5.last_error()} req={req3} res={res3}"

    return False, f"retcode={rc}({_retcode_name(rc)}) last_error={mt5.last_error()} req={req} res={res}"


def modify_sltp(
    symbol: str,
    ticket: int,
    sl: Optional[float],
    tp: Optional[float],
    magic: Optional[int],
    comment: str = "",
) -> Tuple[bool, Any]:
    mg = _require_magic(magic, "modify_sltp")

    bo = _in_backoff(int(ticket))
    if bo is not None:
        return True, f"SKIP_BACKOFF ticket={ticket} reason={bo}"

    pos = mt5.positions_get(ticket=int(ticket))
    if not pos:
        return True, f"SKIP_NO_POSITION ticket={ticket}"

    p = pos[0]
    live_symbol = str(getattr(p, "symbol", "") or "")
    sym = live_symbol or str(symbol or "")
    if not sym:
        return False, "missing symbol"

    ok, reason, info = _ensure_symbol(sym)
    if not ok:
        return False, reason

    cur_sl = float(getattr(p, "sl", 0.0) or 0.0)
    cur_tp = float(getattr(p, "tp", 0.0) or 0.0)

    tick = mt5.symbol_info_tick(sym)
    if tick is None:
        _set_backoff(int(ticket), 0.8, "NO_TICK")
        return True, "SKIP_NO_TICK"

    side = _pos_side_from_mt5_type(int(getattr(p, "type", 0) or 0))
    point = float(getattr(info, "point", 0.0) or 0.0)
    stops_pts = _stops_level_points(info)
    freeze_pts = _freeze_level_points(info)
    ts = float(getattr(info, "trade_tick_size", 0.0) or 0.0)

    new_sl = cur_sl if sl is None else float(sl)
    new_tp = cur_tp if tp is None else float(tp)

    eps = max(6.0 * float(point), float(ts), 0.0)
    if eps > 0:
        if abs(float(new_sl) - float(cur_sl)) < eps and abs(float(new_tp) - float(cur_tp)) < eps:
            return True, "SKIP_NO_CHANGE"

    sl_req = None if new_sl <= 0 else float(_normalize_price(float(new_sl), info))
    tp_req = None if new_tp <= 0 else float(_normalize_price(float(new_tp), info))

    if sl_req is not None and _is_in_freeze_zone(side, float(tick.bid), float(tick.ask), float(sl_req), point, freeze_pts):
        _set_backoff(int(ticket), 1.2, "FREEZE_SL")
        return True, "SKIP_FROZEN_ZONE_SL"
    if tp_req is not None and _is_in_freeze_zone(side, float(tick.bid), float(tick.ask), float(tp_req), point, freeze_pts):
        _set_backoff(int(ticket), 1.2, "FREEZE_TP")
        return True, "SKIP_FROZEN_ZONE_TP"

    sl_g, tp_g = _guard_sltp_by_stops(
        side=side,
        bid=float(tick.bid),
        ask=float(tick.ask),
        sl=sl_req,
        tp=tp_req,
        point=float(point),
        stops_points=int(stops_pts),
    )

    if sl_req is not None and sl_g is None:
        _set_backoff(int(ticket), 2.0, "STOPS_SL")
        return True, "SKIP_SL_TOO_CLOSE"
    if tp_req is not None and tp_g is None:
        _set_backoff(int(ticket), 2.0, "STOPS_TP")
        return True, "SKIP_TP_TOO_CLOSE"

    req = {
        "action": mt5.TRADE_ACTION_SLTP,
        "symbol": sym,
        "position": int(ticket),
        "sl": float(sl_g) if sl_g is not None else float(cur_sl),
        "tp": float(tp_g) if tp_g is not None else float(cur_tp),
        "magic": int(mg),
        "comment": str(comment)[:31],
    }

    log.debug("[MT5] modify_sltp order_send: symbol=%s ticket=%s sl=%s tp=%s", sym, ticket, req.get("sl"), req.get("tp"))
    res = safe_order_send(get_dca_adapter(), req)
    if res is None:
        log.critical("[MT5] modify_sltp order_send=None last_error=%s req=%s", mt5.last_error(), req)
        _set_backoff(int(ticket), 1.2, "SEND_NONE")
        return False, f"order_send=None last_error={mt5.last_error()} req={req}"

    if not _is_done(res):
        rc = int(getattr(res, "retcode", 0) or 0)
        if rc == 10018:
            log.warning("[MT5] modify_sltp retcode=10018 ticket=%s last_error=%s", ticket, mt5.last_error())
        elif rc == 10016:
            _set_backoff(int(ticket), 2.5, "INVALID_STOPS")
        elif rc in (10004, 10006):
            _set_backoff(int(ticket), 1.8, _retcode_name(rc))
        elif rc == 10030:
            _set_backoff(int(ticket), 1.8, "INVALID_PRICE")
        elif rc == 10008:
            _set_backoff(int(ticket), 1.5, "TOO_FREQUENT")
        else:
            _set_backoff(int(ticket), 1.0, f"RC_{rc}")
        return False, f"retcode={rc}({_retcode_name(rc)}) last_error={mt5.last_error()} req={req} res={res}"

    return True, res


def close_position(
    ticket: int,
    symbol: Optional[str] = None,
    volume: Optional[float] = None,
    magic: Optional[int] = None,
    comment: str = "",
    deviation: int = 50,
) -> Tuple[bool, Any]:
    emergency = _is_emergency_comment(comment)

    if not emergency:
        mg = _require_magic(magic, "close_position")
        bo = _in_backoff(int(ticket))
        if bo is not None:
            return True, f"SKIP_BACKOFF ticket={ticket} reason={bo}"
    else:
        mg = int(magic or 0)

    retry_n = int(os.getenv("CLOSE_RETRY_N", "4") or 4)
    retry_sleep = float(os.getenv("CLOSE_RETRY_SLEEP", "0.08") or 0.08)
    retry_n = max(1, min(retry_n, 12))

    dev = int(deviation)
    if emergency:
        dev = max(dev, int(os.getenv("CLOSE_EMERGENCY_DEVIATION", "180") or 180))

    last_res: Any = None
    last_rc = 0

    for i in range(retry_n):
        pos = mt5.positions_get(ticket=int(ticket))
        if not pos:
            return True, "already_closed"

        p = pos[0]
        sym = str(getattr(p, "symbol", "") or symbol or "")
        if not sym:
            return False, "missing symbol"

        ok, reason, info = _ensure_symbol(sym)
        if not ok:
            return False, reason

        live_volume = float(getattr(p, "volume", 0.0) or 0.0)
        vol_src = float(volume) if (volume is not None and float(volume) > 0) else live_volume
        vol_src = min(vol_src, live_volume)
        vol = _normalize_volume(vol_src, info)
        if vol <= 0:
            return True, "already_closed"

        p_type = int(getattr(p, "type", 0) or 0)
        p_side = _pos_side_from_mt5_type(p_type)
        close_side = Side.BUY if p_side == Side.SELL else Side.SELL

        tick = mt5.symbol_info_tick(sym)
        if tick is None:
            if not emergency:
                _set_backoff(int(ticket), 0.6, "NO_TICK_CLOSE")
            return True, "SKIP_NO_TICK"

        raw_price = float(tick.ask if close_side == Side.BUY else tick.bid)
        price = _normalize_price(raw_price, info)

        req = {
            "action": mt5.TRADE_ACTION_DEAL,
            "symbol": sym,
            "position": int(ticket),
            "volume": float(vol),
            "type": mt5.ORDER_TYPE_BUY if close_side == Side.BUY else mt5.ORDER_TYPE_SELL,
            "price": float(price),
            "deviation": int(dev),
            "magic": int(mg),
            "comment": str(comment)[:31],
            "type_time": mt5.ORDER_TIME_GTC,
            "type_filling": _pick_filling(info),
        }

        log.debug("[MT5] close_position order_send: ticket=%s symbol=%s volume=%s price=%s", ticket, sym, vol, price)
        res = safe_order_send(get_dca_adapter(), req)
        if res is None:
            log.critical("[MT5] close_position order_send=None last_error=%s req=%s", mt5.last_error(), req)
            last_res = f"order_send=None last_error={mt5.last_error()} req={req}"
            last_rc = 0
        else:
            last_res = res
            if _is_done(res):
                return True, res

            last_rc = int(getattr(res, "retcode", 0) or 0)

            if last_rc == 10036:
                return True, "already_closed"
            if last_rc == 10013:
                break

        if i < (retry_n - 1):
            time.sleep(retry_sleep)

    if not emergency:
        if last_rc in (10004, 10006, 10030, 10008):
            _set_backoff(int(ticket), 1.2, _retcode_name(last_rc))
        else:
            _set_backoff(int(ticket), 0.8, f"RC_{last_rc}")

    if isinstance(last_res, str):
        return False, last_res

    return False, f"retcode={last_rc}({_retcode_name(last_rc)}) last_error={mt5.last_error()} res={last_res}"


def execute_action(a: Action) -> Tuple[bool, Any]:
    try:
        if a.type == ActionType.OPEN_MARKET:
            if a.side is None:
                return False, "OPEN_MARKET missing side"
            return open_market(
                symbol=str(a.symbol),
                side=a.side,
                volume=float(a.volume),
                magic=int(a.magic) if a.magic is not None else None,
                comment=str(a.comment or ""),
                sl=a.sl,
                tp=a.tp,
                allow_fallback_no_sltp=True,
            )

        if a.type == ActionType.MODIFY_SLTP:
            return modify_sltp(
                symbol=str(a.symbol),
                ticket=int(a.ticket),
                sl=a.sl,
                tp=a.tp,
                magic=int(a.magic) if a.magic is not None else None,
                comment=str(a.comment or ""),
            )

        if a.type == ActionType.CLOSE_POSITION:
            return close_position(
                ticket=int(a.ticket),
                symbol=str(a.symbol) if str(a.symbol) else None,
                volume=float(a.volume) if float(a.volume or 0.0) > 0 else None,
                magic=int(a.magic) if a.magic is not None else None,
                comment=str(a.comment or ""),
            )

        if a.type == ActionType.LOG:
            msg = str(a.message or "")
            if msg:
                log.info("[STRAT] %s", msg)
            return True, msg

        return False, f"unsupported action: {a.type}"

    except Exception as e:
        return False, f"execute_action exception: {e!r} last_error={mt5.last_error()}"


def _action_snapshot(a: Action) -> str:
    return (
        f"type={getattr(a, 'type', None)} symbol={getattr(a, 'symbol', '')} "
        f"side={getattr(a, 'side', None)} ticket={getattr(a, 'ticket', 0)} "
        f"volume={getattr(a, 'volume', 0.0)} sl={getattr(a, 'sl', None)} tp={getattr(a, 'tp', None)} "
        f"magic={getattr(a, 'magic', None)} "
        f"comment={getattr(a, 'comment', '')}"
    )


def _classify_failure(detail: Any) -> tuple[str, str]:
    text = str(detail or "").upper()
    if "10019" in text or "NO MONEY" in text:
        return "MARGIN", "Thieu margin/free margin: giam lot hoac nap them tien."
    if "ORDER_CHECK" in text and "10019" in text:
        return "MARGIN", "order_check bao thieu margin/free margin truoc khi send."
    if "10016" in text or "INVALID_STOPS" in text:
        return "STOPS", "SL/TP khong hop le: xem stops_level/freeze_level."
    if "10018" in text or "MARKET_CLOSED" in text:
        return "MARKET", "Thi truong dong cua/ngoai gio giao dich."
    if "10027" in text or "CLIENT DISABLES AT" in text:
        return "AUTOTRADING", "MT5 client dang tat AutoTrading."
    if "TRADEAPI_DISABLED=TRUE" in text or "TRADE_ALLOWED=FALSE" in text:
        return "AUTOTRADING", "Terminal/account dang khoa trade."
    if "10014" in text or "INVALID VOLUME" in text:
        return "VOLUME", "Lot khong hop le theo volume_min/volume_step."
    if "NO TICK" in text:
        return "NO_TICK", "Khong co tick hien tai cho symbol."
    if "SYMBOL" in text and ("NO SYMBOL_INFO" in text or "SYMBOL_SELECT FAILED" in text):
        return "SYMBOL", "Symbol chua available/visible tren MT5."
    return "UNKNOWN", "Xem detail + retcode de xu ly."


def execute_actions(
    actions=None,
    ctx=None,
    rt=None,
    tick=None,
    positions=None,
    **kwargs,
):
    results = []
    for a in list(actions or []):
        if a is None:
            continue
        try:
            if str(getattr(a, "type", None)) != str(ActionType.LOG):
                log.info("[MT5_EXEC] action_start %s", _action_snapshot(a))
            ok, res = execute_action(a)
            results.append((ok, res))
            if not ok:
                category, hint = _classify_failure(res)
                log.warning(
                    "[MT5_EXEC] action failed type=%s comment=%s detail=%s",
                    getattr(a, "type", None),
                    getattr(a, "comment", ""),
                    res,
                )
                log.warning("[MT5_EXEC] root_cause=%s hint=%s", category, hint)
            else:
                if str(getattr(a, "type", None)) != str(ActionType.LOG):
                    log.info(
                        "[MT5_EXEC] action_done type=%s result=%s",
                        getattr(a, "type", None),
                        _result_snapshot(res),
                    )
        except Exception as e:
            log.exception("[MT5_EXEC] execute_actions exception action=%r err=%s", a, e)
            results.append((False, repr(e)))
    return results
