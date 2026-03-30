from __future__ import annotations

from typing import Any

from strategies.ema_cross_dca.runtime import on_start as _on_start
from strategies.ema_cross_dca.runtime import on_stop as _on_stop
from strategies.ema_cross_dca.runtime import on_tick as _on_tick


def on_start(rt: Any) -> None:
    return _on_start(rt)


def on_tick(rt: Any, tick: Any, positions: list[Any]) -> list[Any]:
    return _on_tick(rt, tick, positions)


def on_stop(rt: Any) -> None:
    return _on_stop(rt)
