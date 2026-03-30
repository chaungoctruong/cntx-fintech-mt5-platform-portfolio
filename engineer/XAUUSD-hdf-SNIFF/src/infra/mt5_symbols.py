# src/infra/mt5_symbols.py
from __future__ import annotations

from typing import List

import MetaTrader5 as mt5


def ensure_symbol_selected(symbol: str) -> bool:
    info = mt5.symbol_info(symbol)
    if info is None:
        return False
    if getattr(info, "visible", False):
        return True
    return bool(mt5.symbol_select(symbol, True))


def map_symbol(base: str, prefer_contains: bool = True) -> str:
    """
    Auto-map: XAUUSD -> XAUUSD.CS / XAUUSDm / ...
    - ưu tiên exact match
    - nếu không có, tìm startswith
    - nếu prefer_contains, tìm contains
    """
    base = (base or "").strip().upper()
    if not base:
        raise ValueError("base symbol empty")

    # exact
    if mt5.symbol_info(base) is not None:
        ensure_symbol_selected(base)
        return base

    all_syms = mt5.symbols_get() or []
    names: List[str] = [s.name for s in all_syms if getattr(s, "name", None)]

    # startswith
    for n in names:
        if n.upper().startswith(base):
            ensure_symbol_selected(n)
            return n

    if prefer_contains:
        for n in names:
            if base in n.upper():
                ensure_symbol_selected(n)
                return n

    raise RuntimeError(f"Cannot map symbol: {base} (not found in MT5)")
