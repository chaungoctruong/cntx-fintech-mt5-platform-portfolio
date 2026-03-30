from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Optional, Any


class Side(str, Enum):
    BUY = "BUY"
    SELL = "SELL"

    @staticmethod
    def from_mt5_type(mt5_type: int) -> "Side":
        return Side.BUY if int(mt5_type) == 0 else Side.SELL

    def opposite(self) -> "Side":
        return Side.SELL if self == Side.BUY else Side.BUY


class ActionType(str, Enum):
    OPEN_MARKET = "OPEN_MARKET"
    MODIFY_SLTP = "MODIFY_SLTP"
    CLOSE_POSITION = "CLOSE_POSITION"
    LOG = "LOG"


@dataclass(frozen=True)
class Action:
    type: ActionType
    symbol: str = ""
    comment: str = ""
    side: Optional[Side] = None
    volume: float = 0.0

    # AUTO-ONLY: magic bắt buộc set bởi strategy/executor, không default 0
    magic: Optional[int] = None

    ticket: int = 0
    sl: Optional[float] = None
    tp: Optional[float] = None
    message: str = ""
    meta: Optional[Any] = None

    @staticmethod
    def log(message: str) -> "Action":
        return Action(type=ActionType.LOG, message=message)


@dataclass(frozen=True)
class BasketInfo:
    symbol: str
    side: Side
    anchor_ticket: int
    n_orders: int
    total_lot: float
    wap: float