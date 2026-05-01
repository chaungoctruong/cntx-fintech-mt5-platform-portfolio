from __future__ import annotations

import threading
import sys
from types import SimpleNamespace
from typing import Any

from ._deps import mt5


class _StreamToLogger:
    """Capture print/stdout from strategy modules into slot logger."""

    _local = threading.local()

    def __init__(self, logger, level_fn: str = "info", fallback=None):
        self._logger = logger
        self._level_fn = level_fn
        self._buf = ""
        self._fallback = fallback if fallback is not None else sys.__stderr__

    @staticmethod
    def _looks_like_logging_internal(line: str) -> bool:
        text = str(line or "").strip()
        return (
            text.startswith("--- Logging error ---")
            or text.startswith("Traceback (most recent call last):")
            or text.startswith("Call stack:")
            or text.startswith("Message:")
            or text.startswith("Arguments:")
            or text.startswith("File \"")
        )

    def _write_fallback(self, s: str) -> None:
        stream = self._fallback
        if stream is None or stream is self:
            return
        try:
            stream.write(s)
            flush = getattr(stream, "flush", None)
            if callable(flush):
                flush()
        except Exception:
            pass

    def _emit_line(self, line: str) -> None:
        if not line:
            return
        # Python logging writes its own internal handler failures to sys.stderr.
        # During strategy runs stderr is redirected here, so logging those lines
        # back through the same logger recursively hides the real stack trace and
        # floods slot logs with repeated "--- Logging error ---" entries.
        if getattr(self._local, "active", False) or self._looks_like_logging_internal(line):
            self._write_fallback(line + "\n")
            return
        self._local.active = True
        try:
            getattr(self._logger, self._level_fn)("[STRATEGY] %s", line)
        except Exception as exc:
            self._write_fallback(f"[strategy-stream-log-failed] {type(exc).__name__}: {exc}\n{line}\n")
        finally:
            self._local.active = False

    def write(self, s: str) -> int:
        if not s:
            return 0
        self._buf += s
        while "\n" in self._buf:
            line, self._buf = self._buf.split("\n", 1)
            line = line.rstrip("\r")
            self._emit_line(line)
        return len(s)

    def flush(self) -> None:
        line = self._buf.strip()
        self._emit_line(line)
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
        log: Any = None,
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
        self._log = log

    @property
    def stop_event(self) -> threading.Event:
        return self._stop_event

    @property
    def job(self) -> dict:
        return dict(self._job)

    @property
    def log(self) -> Any:
        return self._log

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
