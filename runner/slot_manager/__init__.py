from __future__ import annotations

from importlib import import_module
from typing import Any

__all__ = ["SlotManager", "SlotStateStore"]


def __getattr__(name: str) -> Any:
    if name == "SlotManager":
        return import_module("runner.slot_manager.manager").SlotManager
    if name == "SlotStateStore":
        return import_module("runner.slot_manager.state_store").SlotStateStore
    raise AttributeError(name)
