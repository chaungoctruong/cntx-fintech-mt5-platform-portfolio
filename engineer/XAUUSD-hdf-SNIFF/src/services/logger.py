from __future__ import annotations

import os
import time
from typing import Any

LOG_ENABLED = os.getenv("LOG_ENABLED", "0").strip().lower() in ("1", "true", "yes", "on")

def _ts() -> str:
    return time.strftime("%H:%M:%S")

def _print(msg: str) -> None:
    if not LOG_ENABLED:
        return
    print(msg, flush=True)

def info(msg: str, *args: Any) -> None:
    _print(f"[{_ts()}] {msg % args if args else msg}")

def warn(msg: str, *args: Any) -> None:
    _print(f"[{_ts()}][WARN] {msg % args if args else msg}")

def err(msg: str, *args: Any) -> None:
    _print(f"[{_ts()}][ERR] {msg % args if args else msg}")
