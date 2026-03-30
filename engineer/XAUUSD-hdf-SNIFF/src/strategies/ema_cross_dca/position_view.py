from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from domain.models import Side
from services.wap_calc import calc_wap_and_lot

from .models import BasketSnapshot


def _ticket(p: Any) -> int:
    try:
        return int(getattr(p, "ticket", 0) or 0)
    except Exception:
        return 0


def _time_value(p: Any) -> int:
    try:
        return int(getattr(p, "time", 0) or 0)
    except Exception:
        return 0


def _time_key(p: Any) -> tuple[int, int]:
    return (_time_value(p), _ticket(p))


def _symbol(p: Any) -> str:
    return str(getattr(p, "symbol", "") or "").strip()


def _magic(p: Any) -> int:
    try:
        return int(getattr(p, "magic", 0) or 0)
    except Exception:
        return 0


def position_side(p: Any) -> Side:
    try:
        return Side.BUY if int(getattr(p, "type", 0) or 0) == 0 else Side.SELL
    except Exception:
        return Side.BUY


def position_volume(p: Any) -> float:
    try:
        return float(getattr(p, "volume", 0.0) or 0.0)
    except Exception:
        return 0.0


def position_price_open(p: Any) -> float:
    try:
        return float(getattr(p, "price_open", 0.0) or 0.0)
    except Exception:
        return 0.0


def position_tp(p: Any) -> float:
    try:
        return float(getattr(p, "tp", 0.0) or 0.0)
    except Exception:
        return 0.0


@dataclass(frozen=True)
class PositionInventory:
    symbol_positions: int
    owned_positions: int
    manual_magic_zero_positions: int
    foreign_magic_positions: int


def _is_owned_position(p: Any, bot_magic_dca: int, allow_manual_magic_zero: bool = False) -> bool:
    magic = _magic(p)
    if magic == int(bot_magic_dca):
        return True
    return bool(allow_manual_magic_zero and magic == 0)


def inspect_positions(
    symbol: str,
    positions: list[Any],
    bot_magic_dca: int,
    allow_manual_magic_zero: bool = False,
) -> PositionInventory:
    symbol_positions = [p for p in list(positions or []) if _symbol(p) == symbol]
    owned_positions = [p for p in symbol_positions if _is_owned_position(p, bot_magic_dca, allow_manual_magic_zero)]
    manual_positions = [p for p in symbol_positions if _magic(p) == 0]
    foreign_positions = [
        p
        for p in symbol_positions
        if _magic(p) not in (0, int(bot_magic_dca))
    ]
    return PositionInventory(
        symbol_positions=len(symbol_positions),
        owned_positions=len(owned_positions),
        manual_magic_zero_positions=len(manual_positions),
        foreign_magic_positions=len(foreign_positions),
    )


def group_positions(
    symbol: str,
    positions: list[Any],
    bot_magic_dca: int,
    allow_manual_magic_zero: bool = False,
) -> BasketSnapshot | None:
    own_positions = [
        p
        for p in list(positions or [])
        if _symbol(p) == symbol and _is_owned_position(p, bot_magic_dca, allow_manual_magic_zero)
    ]
    own_positions.sort(key=_time_key)
    if not own_positions:
        return None

    side = position_side(own_positions[0])
    basket_positions = [p for p in own_positions if position_side(p) == side]
    basket_positions.sort(key=_time_key)
    if not basket_positions:
        return None

    wap, total_lot = calc_wap_and_lot(basket_positions)
    return BasketSnapshot(
        symbol=symbol,
        side=side,
        positions=basket_positions,
        total_lot=float(total_lot),
        wap=float(wap),
        anchor_ticket=_ticket(basket_positions[0]),
        anchor_lot=position_volume(basket_positions[0]),
        first_entry_price=position_price_open(basket_positions[0]),
        last_entry_price=position_price_open(basket_positions[-1]),
        opened_at=_time_value(basket_positions[0]),
    )
