from __future__ import annotations

import threading
from types import SimpleNamespace
from typing import Any

from ._deps import mt5


class _StreamToLogger:
    """Capture print/stdout from strategy modules into slot logger."""

    def __init__(self, logger, level_fn: str = "info"):
        self._logger = logger
        self._level_fn = level_fn
        self._buf = ""

    def write(self, s: str) -> int:
        if not s:
            return 0
        self._buf += s
        while "\n" in self._buf:
            line, self._buf = self._buf.split("\n", 1)
            line = line.rstrip("\r")
            if line:
                getattr(self._logger, self._level_fn)("[STRATEGY] %s", line)
        return len(s)

    def flush(self) -> None:
        line = self._buf.strip()
        if line:
            getattr(self._logger, self._level_fn)("[STRATEGY] %s", line)
        self._buf = ""


class StrategyContext:
    """Compatibility context for strategy run(rt)."""

    def __init__(
        self,
        job: dict,
        stop_event: threading.Event,
        symbol: str,
        cfg: SimpleNamespace,
        mt5_gateway: Any = None,
        mt5_cfg: Any = None,
        mt5_client: Any = None,
    ):
        self._job = dict(job) if job else {}
        self._stop_event = stop_event if stop_event is not None else threading.Event()
        self._symbol = symbol
        self._cfg = cfg
        self._config = cfg
        self._mt5_gateway = mt5_gateway
        self._mt5_cfg = mt5_cfg
        self._mt5_client = mt5_client
        self._mt5 = mt5_client if mt5_client is not None else mt5

    @property
    def stop_event(self) -> threading.Event:
        return self._stop_event

    @property
    def symbol(self) -> str:
        return self._symbol

    @property
    def cfg(self) -> SimpleNamespace:
        return self._cfg

    @property
    def config(self) -> SimpleNamespace:
        return self._config

    @property
    def mt5_gateway(self) -> Any:
        return self._mt5_gateway

    @property
    def mt5_cfg(self) -> Any:
        return self._mt5_cfg

    @property
    def mt5_client(self) -> Any:
        return self._mt5_client

    @property
    def mt5(self) -> Any:
        return self._mt5

    def __getitem__(self, key: str) -> Any:
        return self._job[key]

    def get(self, key: str, default: Any = None) -> Any:
        return self._job.get(key, default)

    def __getattr__(self, name: str) -> Any:
        if name.startswith("_"):
            raise AttributeError(name)
        if name in self._job:
            return self._job[name]
        raise AttributeError("%r object has no attribute %r" % (type(self).__name__, name))
