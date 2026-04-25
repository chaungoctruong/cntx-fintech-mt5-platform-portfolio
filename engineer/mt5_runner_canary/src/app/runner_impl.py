from __future__ import annotations

import time
from typing import Any


def snapshot(ctx: Any) -> dict[str, Any]:
    return {
        "bot_id": "mt5_runner_canary",
        "status": "running",
        "execute_orders": False,
        "symbol": str(getattr(ctx, "symbol", "") or ""),
        "updated_at": time.time(),
    }


def run(ctx: Any) -> None:
    """Lifecycle-only canary: keep the worker alive and never place orders."""
    cfg = getattr(ctx, "cfg", None)
    if cfg is not None:
        try:
            setattr(cfg, "execute_orders", False)
            setattr(cfg, "max_positions", 0)
            setattr(cfg, "lot_size", 0.01)
        except Exception:
            pass

    stop_event = getattr(ctx, "stop_event", None)
    if stop_event is None:
        return

    while not stop_event.is_set():
        stop_event.wait(0.5)

