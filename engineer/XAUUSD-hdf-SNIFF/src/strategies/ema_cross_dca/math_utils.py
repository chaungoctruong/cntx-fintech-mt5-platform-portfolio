from __future__ import annotations

from typing import Any

from domain.models import Side

from .models import SymbolMeta


def normalize_price(price: float, meta: SymbolMeta) -> float:
    p = float(price)
    if meta.tick_size > 0:
        p = round(p / meta.tick_size) * meta.tick_size
    return round(p, max(0, int(meta.digits)))


def normalize_volume(volume: float, meta: SymbolMeta) -> float:
    v = max(0.0, float(volume))
    if meta.volume_min > 0 and v < meta.volume_min:
        v = meta.volume_min
    if meta.volume_max > 0 and v > meta.volume_max:
        v = meta.volume_max
    if meta.volume_step > 0:
        steps = round(v / meta.volume_step)
        v = steps * meta.volume_step
        if meta.volume_min > 0 and v < meta.volume_min:
            v = meta.volume_min
    step_text = f"{meta.volume_step:.12f}".rstrip("0") if meta.volume_step > 0 else "0.01"
    decimals = len(step_text.split(".")[1]) if "." in step_text else 2
    return round(v, min(8, decimals))


def basket_common_tp(side: Side, wap: float, total_lot: float, anchor_lot: float, tp_points: int, point: float, min_buffer_points: int, meta: SymbolMeta) -> float:
    if total_lot <= 0 or point <= 0:
        return normalize_price(wap, meta)
    scaled_points = max(float(min_buffer_points), float(tp_points) * (float(anchor_lot) / float(total_lot)))
    delta = scaled_points * float(point)
    if side == Side.BUY:
        return normalize_price(float(wap) + delta, meta)
    return normalize_price(float(wap) - delta, meta)


def position_net_profit(position: Any) -> float:
    total = 0.0
    for attr in ("profit", "swap", "commission"):
        try:
            total += float(getattr(position, attr, 0.0) or 0.0)
        except Exception:
            continue
    return total


def total_net_profit(positions: list[Any]) -> float:
    return sum(position_net_profit(p) for p in list(positions or []))


def cycle_drawdown_percent(balance: float, positions: list[Any]) -> float:
    bal = max(0.0, float(balance or 0.0))
    if bal <= 0.0:
        return 0.0
    pnl = total_net_profit(positions)
    if pnl >= 0.0:
        return 0.0
    return abs(pnl) / bal * 100.0
