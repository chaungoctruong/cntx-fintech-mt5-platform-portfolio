"""Optional MetaTrader5 loading and observer-only initialization."""

from __future__ import annotations

from pathlib import Path
from typing import Any


def load_mt5_module(*, required: bool = False) -> Any | None:
    """Import MetaTrader5 lazily so tests and examples do not require it."""
    try:
        import MetaTrader5 as mt5  # type: ignore
    except ImportError:
        if required:
            raise
        return None
    return mt5


def initialize_existing_terminal(
    mt5_client: Any,
    *,
    terminal_path: str | Path | None = None,
    timeout_ms: int = 5000,
    portable: bool = True,
) -> bool:
    """Attach to an existing terminal for observation only.

    This helper intentionally accepts no broker password and performs no mt5.login call. It is not
    for VERIFY/START. Product VERIFY/START must remain worker-owned and credential-first.
    """
    initialize = getattr(mt5_client, "initialize", None)
    if initialize is None:
        raise ValueError("mt5_client has no initialize method")

    if terminal_path is not None:
        return bool(
            initialize(
                path=str(terminal_path),
                timeout=timeout_ms,
                portable=portable,
            )
        )
    return bool(initialize(timeout=timeout_ms))
