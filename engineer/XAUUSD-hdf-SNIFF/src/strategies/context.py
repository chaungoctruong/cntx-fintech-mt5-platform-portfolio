from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from strategies.contracts import TickSnapshot


@dataclass
class StrategyState:
    started: bool = False
    ticks_seen: int = 0
    last_tick: TickSnapshot | None = None
    data: dict[str, Any] = field(default_factory=dict)


@dataclass
class StrategyContext:
    symbol: str
    cfg: Any
    state: StrategyState = field(default_factory=StrategyState)

    def mark_tick(self, tick: TickSnapshot) -> None:
        self.state.started = True
        self.state.ticks_seen += 1
        self.state.last_tick = tick
