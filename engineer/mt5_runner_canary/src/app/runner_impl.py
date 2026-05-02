from __future__ import annotations

import threading
import time
from typing import Any


def _stop_event(ctx: Any) -> threading.Event:
    event = getattr(ctx, "stop_event", None)
    if isinstance(event, threading.Event):
        return event
    return threading.Event()


def _cfg(ctx: Any) -> Any:
    cfg = getattr(ctx, "cfg", None)
    if cfg is None:
        class _Config:
            pass

        cfg = _Config()
        try:
            setattr(ctx, "cfg", cfg)
        except Exception:
            pass
    return cfg


def snapshot(ctx: Any) -> dict[str, object]:
    cfg = _cfg(ctx)
    return {
        "execute_orders": bool(getattr(cfg, "execute_orders", False)),
        "max_positions": int(getattr(cfg, "max_positions", 0) or 0),
        "symbol": str(getattr(ctx, "symbol", "") or ""),
    }


def run(ctx: Any) -> None:
    cfg = _cfg(ctx)
    cfg.execute_orders = False
    cfg.max_positions = 0
    cfg.no_order_mode = True

    log = getattr(ctx, "log", None)
    if log is not None:
        try:
            log.info("[CANARY] mt5_runner_canary started no_order_mode=1")
        except Exception:
            pass

    stop = _stop_event(ctx)
    while not stop.is_set():
        time.sleep(0.2)

    if log is not None:
        try:
            log.info("[CANARY] mt5_runner_canary stopped")
        except Exception:
            pass
