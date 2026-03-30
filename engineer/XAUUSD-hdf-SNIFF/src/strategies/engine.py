from __future__ import annotations

import time
from typing import Any, Iterable

from strategies.context import StrategyContext
from strategies.contracts import StrategyAction, TickSnapshot


class StrategyEngine:
    """
    Strategy pipeline skeleton.

    Keep this class as the only place coordinating strategy stages.
    Replace stage methods when implementing a real strategy.
    """

    def __init__(self, ctx: StrategyContext) -> None:
        self.ctx = ctx

    def on_start(self) -> list[StrategyAction]:
        return [
            StrategyAction(
                type="LOG",
                message=f"[STRATEGY] started for {self.ctx.symbol}",
            )
        ]

    def on_tick(self, tick_obj: Any, positions: Iterable[Any]) -> list[StrategyAction]:
        bid = float(getattr(tick_obj, "bid", 0.0) or 0.0)
        ask = float(getattr(tick_obj, "ask", 0.0) or 0.0)
        pos_list = list(positions or [])
        snapshot = TickSnapshot(
            symbol=self.ctx.symbol,
            bid=bid,
            ask=ask,
            positions_count=len(pos_list),
            ts=time.time(),
        )
        self.ctx.mark_tick(snapshot)

        actions: list[StrategyAction] = []
        actions.extend(self._before_entry(snapshot))
        actions.extend(self._entry(snapshot))
        actions.extend(self._position_management(snapshot))
        actions.extend(self._risk_guard(snapshot))
        actions.extend(self._exit(snapshot))
        return actions

    def on_stop(self) -> list[StrategyAction]:
        return [
            StrategyAction(
                type="LOG",
                message=(
                    f"[STRATEGY] stopped for {self.ctx.symbol} "
                    f"(ticks_seen={self.ctx.state.ticks_seen})"
                ),
            )
        ]

    def _before_entry(self, snapshot: TickSnapshot) -> list[StrategyAction]:
        _ = snapshot
        return []

    def _entry(self, snapshot: TickSnapshot) -> list[StrategyAction]:
        _ = snapshot
        return []

    def _position_management(self, snapshot: TickSnapshot) -> list[StrategyAction]:
        _ = snapshot
        return []

    def _risk_guard(self, snapshot: TickSnapshot) -> list[StrategyAction]:
        _ = snapshot
        return []

    def _exit(self, snapshot: TickSnapshot) -> list[StrategyAction]:
        _ = snapshot
        return []
