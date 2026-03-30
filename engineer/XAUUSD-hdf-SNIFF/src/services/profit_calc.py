# src/services/profit_calc.py
from __future__ import annotations

from typing import Any, List

import MetaTrader5 as mt5

from domain.models import Side


def _norm_price(symbol: str, price: float) -> float:
    info = mt5.symbol_info(symbol)
    if info is None:
        return float(price)
    digits = int(getattr(info, "digits", 0) or 0)
    tick_size = float(getattr(info, "trade_tick_size", 0.0) or 0.0)

    p = float(price)
    if tick_size > 0:
        p = round(p / tick_size) * tick_size
    p = round(p, digits)
    return float(p)


def profit_if_close_at(symbol: str, positions: List[Any], close_price: float) -> float:
    """
    Ước lượng profit USD nếu đóng toàn bộ positions tại close_price.
    Dùng mt5.order_calc_profit để chuẩn.
    """
    total = 0.0
    for p in positions:
        sym = str(getattr(p, "symbol", symbol) or symbol)
        vol = float(getattr(p, "volume", 0.0) or 0.0)
        if vol <= 0:
            continue

        open_price = float(getattr(p, "price_open", 0.0) or 0.0)
        typ = int(getattr(p, "type", 0))
        order_type = mt5.ORDER_TYPE_BUY if typ == 0 else mt5.ORDER_TYPE_SELL

        cp = _norm_price(sym, float(close_price))
        op = _norm_price(sym, float(open_price))

        prof = mt5.order_calc_profit(order_type, sym, vol, op, cp)
        if prof is None:
            continue
        total += float(prof)
    return float(total)


def solve_tp_for_target_usd(
    symbol: str,
    side: Side,
    positions: List[Any],
    wap: float,
    target_usd: float,
    point: float,
    step_points: int,
    epsilon_usd: float = 0.01,
    max_iter: int = 40,
) -> float:
    """
    Solve TP_common sao cho profit_total ≈ target_usd bằng bisection.

    BUY: profit tăng khi price tăng
    SELL: profit tăng khi price giảm
    """
    if not positions:
        return float(wap)

    if float(target_usd) <= 0:
        return float(wap)
    rng = float(step_points) * float(point) * 10.0
    if rng <= 0:
        rng = abs(float(wap)) * 0.001 + 1e-6

    wap = float(wap)

    if side == Side.BUY:
        lo = wap
        hi = wap + rng
        for _ in range(8):
            if profit_if_close_at(symbol, positions, hi) >= target_usd:
                break
            hi += rng
    else:
        hi = wap
        lo = wap - rng
        for _ in range(8):
            if profit_if_close_at(symbol, positions, lo) >= target_usd:
                break
            lo -= rng

    for _ in range(int(max_iter)):
        mid = (lo + hi) / 2.0
        pmid = profit_if_close_at(symbol, positions, mid)

        if abs(pmid - target_usd) <= float(epsilon_usd):
            return float(_norm_price(symbol, mid))

        if side == Side.BUY:
            if pmid < target_usd:
                lo = mid
            else:
                hi = mid
        else:
            if pmid < target_usd:
                hi = mid
            else:
                lo = mid

    return float(_norm_price(symbol, (lo + hi) / 2.0))
