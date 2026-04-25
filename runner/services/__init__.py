from __future__ import annotations

from importlib import import_module
from typing import Any

__all__ = ["RunnerManager"]


def __getattr__(name: str) -> Any:
    if name == "RunnerManager":
        return import_module("runner.services.runner_manager").RunnerManager
    raise AttributeError(name)
