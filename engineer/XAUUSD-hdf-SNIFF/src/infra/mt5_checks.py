# src/infra/mt5_checks.py
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

import MetaTrader5 as mt5


@dataclass(frozen=True)
class StopFreezeInfo:
    point: float
    digits: int
    stops_level_points: int
    freeze_level_points: int


def get_stop_freeze_info(symbol: str) -> StopFreezeInfo:
    info = mt5.symbol_info(symbol)
    if info is None:
        raise RuntimeError(f"symbol_info is None for {symbol}")

    point = float(getattr(info, "point", 0.0) or 0.0)
    digits = int(getattr(info, "digits", 0) or 0)
    stops_level = int(getattr(info, "trade_stops_level", 0) or 0)
    freeze_level = int(getattr(info, "trade_freeze_level", 0) or 0)

    return StopFreezeInfo(
        point=point,
        digits=digits,
        stops_level_points=stops_level,
        freeze_level_points=freeze_level,
    )


def _dist_points(a: float, b: float, point: float) -> float:
    if point <= 0:
        return 0.0
    return abs(float(a) - float(b)) / float(point)


def _min_dist_to_prices(level: float, prices: list[float], point: float) -> float:
    return min(_dist_points(level, px, point) for px in prices)


def can_modify_sltp(
    symbol: str,
    sl: Optional[float],
    tp: Optional[float],
    bid: float,
    ask: float,
) -> tuple[bool, str, StopFreezeInfo]:
    """
    Guard đơn giản:
    - stops_level: khoảng cách SL/TP tới giá hiện tại phải >= stops_level (points)
    - freeze_level: nếu quá gần giá thì broker có thể chặn modify

    Lưu ý: vì không biết side của position ở đây,
    ta dùng bid+ask và lấy khoảng cách nhỏ nhất để giảm chặn oan.
    """
    sf = get_stop_freeze_info(symbol)
    point = sf.point

    if point <= 0:
        return False, "invalid point<=0", sf

    prices = [float(bid), float(ask)]
    if prices[0] <= 0 or prices[1] <= 0:
        return False, "invalid bid/ask<=0", sf

    stops = float(sf.stops_level_points)
    if stops > 0:
        if sl is not None:
            if _min_dist_to_prices(float(sl), prices, point) < stops:
                return False, f"SL too close (<stops_level {stops}p)", sf
        if tp is not None:
            if _min_dist_to_prices(float(tp), prices, point) < stops:
                return False, f"TP too close (<stops_level {stops}p)", sf

    freeze = float(sf.freeze_level_points)
    if freeze > 0:
        if sl is not None:
            if _min_dist_to_prices(float(sl), prices, point) < freeze:
                return False, f"SL in freeze zone (<freeze {freeze}p)", sf
        if tp is not None:
            if _min_dist_to_prices(float(tp), prices, point) < freeze:
                return False, f"TP in freeze zone (<freeze {freeze}p)", sf

    return True, "ok", sf
