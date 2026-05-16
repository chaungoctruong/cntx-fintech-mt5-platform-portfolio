from __future__ import annotations

import logging
import time
from typing import Any


_LOGGER = logging.getLogger(__name__)


def run(ctx: Any = None) -> dict[str, bool | str]:
    stop_event = _ctx_get(ctx, "stop_event")
    timeout_seconds = _optional_timeout_seconds(ctx)
    started_at = time.monotonic()

    if stop_event is None:
        _LOGGER.warning("gsalgovip catalog stub invoked without stop_event")
        return _stub_result("completed_without_stop_event")

    _LOGGER.info("gsalgovip catalog stub started")
    while not _stop_event_is_set(stop_event):
        if timeout_seconds is not None and time.monotonic() - started_at >= timeout_seconds:
            _LOGGER.info("gsalgovip catalog stub timeout reached")
            break
        time.sleep(0.25)

    _LOGGER.info("gsalgovip catalog stub stopped")
    return _stub_result("stopped_cleanly")


def _ctx_get(ctx: Any, key: str, default: Any = None) -> Any:
    if ctx is None:
        return default
    if isinstance(ctx, dict):
        return ctx.get(key, default)
    return getattr(ctx, key, default)


def _optional_timeout_seconds(ctx: Any) -> float | None:
    value = _ctx_get(ctx, "stub_timeout_seconds")
    if value is None:
        config = _ctx_get(ctx, "config", {})
        if isinstance(config, dict):
            value = config.get("stub_timeout_seconds")
    if value in (None, ""):
        return None
    try:
        timeout = float(value)
    except (TypeError, ValueError):
        return None
    return timeout if timeout > 0 else None


def _stop_event_is_set(stop_event: Any) -> bool:
    checker = getattr(stop_event, "is_set", None)
    return bool(checker()) if callable(checker) else False


def _stub_result(status: str) -> dict[str, bool | str]:
    return {
        "ok": True,
        "stub_only": True,
        "no_mt5": True,
        "no_order": True,
        "status": status,
    }
