# src/services/wap_calc.py
from __future__ import annotations

from typing import Any, List


def calc_total_lot(positions: List[Any]) -> float:
    total = 0.0
    for p in positions:
        v = float(getattr(p, "volume", 0.0) or 0.0)
        if v > 0:
            total += v
    return float(total)


def calc_wap(positions: List[Any]) -> float:
    """
    WAP = sum(price_open * volume) / sum(volume)
    """
    total = 0.0
    vol_sum = 0.0
    for p in positions:
        v = float(getattr(p, "volume", 0.0) or 0.0)
        if v <= 0:
            continue
        po = float(getattr(p, "price_open", 0.0) or 0.0)
        total += po * v
        vol_sum += v
    if vol_sum <= 0:
        return 0.0
    return float(total / vol_sum)


def calc_wap_and_lot(positions: List[Any]) -> tuple[float, float]:
    total = 0.0
    wsum = 0.0
    for p in positions:
        v = float(getattr(p, "volume", 0.0) or 0.0)
        if v <= 0:
            continue
        po = float(getattr(p, "price_open", 0.0) or 0.0)
        total += v
        wsum += po * v
    if total <= 0:
        return 0.0, 0.0
    return float(wsum / total), float(total)
