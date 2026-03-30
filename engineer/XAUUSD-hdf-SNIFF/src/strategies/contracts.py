from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

ActionType = Literal["LOG", "NOOP"]


@dataclass(frozen=True)
class StrategyAction:
    type: ActionType
    message: str = ""
    meta: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class TickSnapshot:
    symbol: str
    bid: float
    ask: float
    positions_count: int
    ts: float
