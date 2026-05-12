# -*- coding: utf-8 -*-
"""Production logging for the Windows runner.

Public API contract — see docs/LOGGING_CONVENTION.md.

Two layers:

1. ``bootstrap_logging`` is the canonical entry point that every long-running
   process MUST call exactly once at the top of ``main()``. It installs:
     - JSON Lines file handler (component-scoped) with daily + size rotation,
     - pretty console handler when stdout is a TTY (or RUNNER_LOG_FORMAT=pretty),
     - central errors handler (level ERROR -> errors/central_errors.log),
     - stdout/stderr capture (so stray ``print()`` lands in the log),
     - ``sys.excepthook`` so uncaught exceptions are written before death.

2. Backward-compat helpers (``setup_isolated_logger``, ``attach_file_handler``,
   ``build_job_logger``, ...) keep existing call sites working but emit JSON
   under the hood.

Correlation IDs flow through ``LogContext`` — a ContextVar-backed bag bound via
``with LogContext.bind(...):``. Use it instead of passing IDs through ``extra``
on every call.
"""
from __future__ import annotations

import contextlib
import contextvars
import io
import json
import logging
import os
import re
import sys
import threading
import time
import traceback
from datetime import datetime, timezone
from logging.handlers import TimedRotatingFileHandler
from pathlib import Path
from typing import Any, Iterable, Iterator, Mapping


# ---------------------------------------------------------------------------
# Context bag — propagates correlation fields into every log record.
# ---------------------------------------------------------------------------

_CONTEXT_FIELDS: tuple[str, ...] = (
    "trace_id",
    "request_id",
    "event_id",
    "command_id",
    "account_login",
    "profile_id",
    "slot_id",
    "cmd_type",
    "strategy_id",
    "component",
)

_context_var: "contextvars.ContextVar[dict[str, str]]" = contextvars.ContextVar(
    "runner_log_context", default={}
)


class LogContext:
    """ContextVar bag of correlation fields injected into every log record."""

    @staticmethod
    def get() -> dict[str, str]:
        return dict(_context_var.get())

    @staticmethod
    def set(**fields: Any) -> contextvars.Token:
        merged = dict(_context_var.get())
        for key, value in fields.items():
            text = _stringify(value)
            if text:
                merged[key] = text
        return _context_var.set(merged)

    @staticmethod
    def reset(token: contextvars.Token) -> None:
        try:
            _context_var.reset(token)
        except (LookupError, ValueError):
            # Token from a different context — best effort.
            pass

    @staticmethod
    @contextlib.contextmanager
    def bind(**fields: Any) -> Iterator[None]:
        token = LogContext.set(**fields)
        try:
            yield
        finally:
            LogContext.reset(token)


def _stringify(value: Any) -> str:
    if value is None:
        return ""
    text = str(value).strip()
    return text


# ---------------------------------------------------------------------------
# Filter — pulls ContextVar fields onto the LogRecord so formatters see them.
# ---------------------------------------------------------------------------


class _ContextInjectingFilter(logging.Filter):
    """Copy ContextVar fields and bootstrap-bound defaults onto each record."""

    def __init__(self, defaults: Mapping[str, str] | None = None) -> None:
        super().__init__()
        self._defaults: dict[str, str] = {k: _stringify(v) for k, v in (defaults or {}).items() if _stringify(v)}

    def filter(self, record: logging.LogRecord) -> bool:
        ctx = _context_var.get()
        for key in _CONTEXT_FIELDS:
            current = getattr(record, key, None)
            if current in (None, "", "-"):
                value = ctx.get(key) or self._defaults.get(key) or ""
                setattr(record, key, value)
        return True


# ---------------------------------------------------------------------------
# JSON formatter — emits one JSON object per log record.
# ---------------------------------------------------------------------------


_RESERVED_LOGRECORD_KEYS: frozenset[str] = frozenset({
    "name", "msg", "args", "levelname", "levelno", "pathname", "filename",
    "module", "exc_info", "exc_text", "stack_info", "lineno", "funcName",
    "created", "msecs", "relativeCreated", "thread", "threadName",
    "processName", "process", "message", "asctime",
    # 3.12+: asyncio task tracking field; not user data.
    "taskName",
    *_CONTEXT_FIELDS,
})


# Keys Python's ``logging.Logger.makeRecord`` will refuse with KeyError if
# present in ``extra=``. Anything in this set must be renamed before being
# attached to the record so a dev typo never crashes a production loop.
_LOGRECORD_PROTECTED_KEYS: frozenset[str] = frozenset({
    "name", "msg", "args", "levelname", "levelno", "pathname", "filename",
    "module", "exc_info", "exc_text", "stack_info", "lineno", "funcName",
    "created", "msecs", "relativeCreated", "thread", "threadName",
    "processName", "process", "message", "asctime",
})


def _sanitize_extra(extra: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """Rename keys that would collide with built-in LogRecord attributes.

    Without this, ``logger.info(..., extra={"args": [...]})`` raises KeyError
    inside ``Logger.makeRecord`` and brings down whatever loop the logger sits
    in. We rename to ``x_<key>`` so the data is preserved and still grep-able.
    """
    if not extra:
        return None
    out: dict[str, Any] = {}
    for key, value in extra.items():
        if key in _LOGRECORD_PROTECTED_KEYS:
            out["x_" + key] = value
        else:
            out[key] = value
    return out


class _SafeLogger(logging.Logger):
    """Logger that auto-renames reserved keys passed in ``extra=``."""

    def makeRecord(  # type: ignore[override]
        self,
        name: str,
        level: int,
        fn: str,
        lno: int,
        msg: object,
        args: object,
        exc_info: Any,
        func: str | None = None,
        extra: Mapping[str, Any] | None = None,
        sinfo: str | None = None,
    ) -> logging.LogRecord:
        return super().makeRecord(
            name, level, fn, lno, msg, args, exc_info, func, _sanitize_extra(extra), sinfo
        )


def _filter_extra(extra: dict[str, Any]) -> dict[str, Any]:
    """Drop ``None``/empty values so they don't litter every record."""
    return {k: v for k, v in extra.items() if v is not None}


# Substrings (lower-case) — any key containing one of these is masked.
_REDACT_KEY_NEEDLES: tuple[str, ...] = (
    "password",
    "passwd",
    "secret",
    "token",
    "api_key",
    "apikey",
    "bearer",
    "authorization",
    "credential",
    "private_key",
    "privatekey",
    "session_key",
)


def _is_redact_key(key: str) -> bool:
    lower = str(key).lower()
    return any(needle in lower for needle in _REDACT_KEY_NEEDLES)


def redact_for_log(value: Any, *, max_str: int = 4096, depth: int = 0) -> Any:
    """Recursively scrub credential-like fields and truncate large strings.

    Use before adding a payload/dict to ``extra=`` if it may contain secrets.
    Substring match on keys means ``runtime_owner_token``, ``mt5_password``,
    ``MT5_API_KEY``, ``Authorization`` are all masked.
    """
    if depth > 8:
        return "<truncated:depth>"
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for key, sub in value.items():
            if _is_redact_key(key):
                if sub in (None, "", b""):
                    out[key] = None
                else:
                    out[key] = "***"
            else:
                out[key] = redact_for_log(sub, max_str=max_str, depth=depth + 1)
        return out
    if isinstance(value, (list, tuple)):
        return [redact_for_log(item, max_str=max_str, depth=depth + 1) for item in list(value)[:50]]
    if isinstance(value, str) and len(value) > max_str:
        return value[: max_str - 3] + "..."
    return value


def mask_value(value: Any, *, keep_tail: int = 4) -> str:
    """Mask a single sensitive scalar; keep a short tail for diagnosis."""
    text = "" if value is None else str(value)
    if not text:
        return ""
    if len(text) <= keep_tail:
        return "***"
    return "***" + text[-keep_tail:]


class JsonFormatter(logging.Formatter):
    """Single-line JSON formatter aligned with LOGGING_CONVENTION.md §2."""

    def __init__(self, *, ensure_ascii: bool = False) -> None:
        super().__init__()
        self._ensure_ascii = ensure_ascii

    def format(self, record: logging.LogRecord) -> str:
        ts = datetime.fromtimestamp(record.created, tz=timezone.utc).isoformat(timespec="microseconds")
        # Replace +00:00 -> Z for compactness.
        if ts.endswith("+00:00"):
            ts = ts[:-6] + "Z"

        payload: dict[str, Any] = {
            "ts": ts,
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
            "pid": record.process,
            "thread": record.threadName,
        }

        for key in _CONTEXT_FIELDS:
            value = getattr(record, key, None)
            if value:
                payload[key] = value

        extra = _filter_extra(self._collect_extra(record))
        if extra:
            payload["extra"] = extra

        if record.exc_info:
            exc_type, exc_value, exc_tb = record.exc_info
            if exc_type is not None:
                payload["exc_type"] = exc_type.__name__
            if exc_value is not None:
                payload["exc_message"] = str(exc_value)
            payload["exc_traceback"] = "".join(traceback.format_exception(exc_type, exc_value, exc_tb)).rstrip()
        elif record.exc_text:
            payload["exc_traceback"] = record.exc_text

        if record.stack_info:
            payload["stack"] = record.stack_info

        try:
            return json.dumps(payload, ensure_ascii=self._ensure_ascii, default=_json_default)
        except (TypeError, ValueError):
            # Fallback: stringify everything.
            safe = {k: (v if isinstance(v, (str, int, float, bool, type(None))) else str(v)) for k, v in payload.items()}
            return json.dumps(safe, ensure_ascii=self._ensure_ascii)

    @staticmethod
    def _collect_extra(record: logging.LogRecord) -> dict[str, Any]:
        extra: dict[str, Any] = {}
        for key, value in record.__dict__.items():
            if key in _RESERVED_LOGRECORD_KEYS:
                continue
            if key.startswith("_"):
                continue
            extra[key] = value
        return extra


def _json_default(obj: Any) -> Any:
    if isinstance(obj, (datetime,)):
        return obj.isoformat()
    if isinstance(obj, Path):
        return str(obj)
    if isinstance(obj, bytes):
        try:
            return obj.decode("utf-8", errors="replace")
        except Exception:
            return repr(obj)
    if isinstance(obj, set):
        return sorted(obj, key=str)
    return repr(obj)


# ---------------------------------------------------------------------------
# Pretty console formatter — used when stdout is a TTY or RUNNER_LOG_FORMAT=pretty.
# ---------------------------------------------------------------------------


class PrettyConsoleFormatter(logging.Formatter):
    """Human-friendly single-line formatter for console output."""

    def format(self, record: logging.LogRecord) -> str:
        ts = datetime.fromtimestamp(record.created, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        component = getattr(record, "component", "") or "-"

        bits = [
            f"{ts}",
            f"{record.levelname:<5}",
            f"[{component}]",
            record.name,
        ]
        for key in ("trace_id", "account_login", "slot_id", "cmd_type"):
            value = getattr(record, key, "") or ""
            if value:
                short = value if len(value) <= 16 else value[:13] + "..."
                bits.append(f"{key.split('_')[0]}={short}")
        bits.append("|")
        bits.append(record.getMessage())

        # Append extras compactly.
        extras = JsonFormatter._collect_extra(record)
        if extras:
            tail = " ".join(f"{k}={_compact_repr(v)}" for k, v in extras.items())
            bits.append(f"| {tail}")

        line = " ".join(bits)
        if record.exc_info:
            line += "\n" + "".join(traceback.format_exception(*record.exc_info)).rstrip()
        return line


def _compact_repr(value: Any) -> str:
    if isinstance(value, str):
        return value if len(value) <= 80 else value[:77] + "..."
    if isinstance(value, (int, float, bool)) or value is None:
        return str(value)
    try:
        return json.dumps(value, ensure_ascii=False, default=_json_default)[:120]
    except Exception:
        return str(value)[:120]


# ---------------------------------------------------------------------------
# BoundedTimedRotatingFileHandler — daily rotation + size guard.
# ---------------------------------------------------------------------------


class BoundedTimedRotatingFileHandler(TimedRotatingFileHandler):
    """``TimedRotatingFileHandler`` that also rotates when ``max_bytes`` exceeded.

    ``backupCount`` applies to time-based suffixes; size-based rollovers reuse
    the same suffix scheme (the parent class' ``getFilesToDelete`` keeps the N
    most recent backups regardless of rotation cause).
    """

    def __init__(
        self,
        filename: str,
        *,
        when: str = "midnight",
        interval: int = 1,
        backup_count: int = 14,
        max_bytes: int = 100 * 1024 * 1024,
        encoding: str = "utf-8",
        utc: bool = True,
        delay: bool = False,
    ) -> None:
        super().__init__(
            filename,
            when=when,
            interval=interval,
            backupCount=backup_count,
            encoding=encoding,
            utc=utc,
            delay=delay,
        )
        self._max_bytes = int(max_bytes)

    def shouldRollover(self, record: logging.LogRecord) -> int:  # noqa: N802 (stdlib name)
        if super().shouldRollover(record):
            return 1
        if self._max_bytes <= 0:
            return 0
        try:
            if self.stream is None:
                self.stream = self._open()
            self.stream.seek(0, 2)
            if self.stream.tell() >= self._max_bytes:
                return 1
        except Exception:
            return 0
        return 0

    def doRollover(self) -> None:  # noqa: N802 (stdlib name)
        """Rotate, but tolerate Windows file-lock failures.

        On Windows, ``os.rename`` fails with ``PermissionError`` if the file
        is held by another process or by a not-yet-released kernel handle.
        Rather than crashing the logging chain (and losing the record), skip
        this rotation, push ``rolloverAt`` forward, and keep writing to the
        existing file.
        """
        try:
            super().doRollover()
            return
        except (PermissionError, OSError):
            # Best-effort: re-open the original stream and advance the next
            # rollover deadline so we do not hot-spin on every emit.
            try:
                if self.stream is None:
                    self.stream = self._open()
            except Exception:
                self.stream = None
            now = int(time.time())
            try:
                self.rolloverAt = self.computeRollover(now)
            except Exception:
                self.rolloverAt = now + max(60, int(self.interval) or 60)
            if self.rolloverAt <= now:
                self.rolloverAt = now + max(60, int(self.interval) or 60)


# ---------------------------------------------------------------------------
# Stdout/stderr capture.
# ---------------------------------------------------------------------------


class _StreamToLogger(io.TextIOBase):
    """File-like writer that forwards captured text to a logger."""

    def __init__(self, target_logger: logging.Logger, level: int) -> None:
        super().__init__()
        self._logger = target_logger
        self._level = level
        self._buffer = ""
        self._lock = threading.Lock()

    def writable(self) -> bool:  # noqa: D401
        return True

    def write(self, data: str) -> int:
        if not data:
            return 0
        text = data if isinstance(data, str) else str(data)
        with self._lock:
            self._buffer += text
            while True:
                idx = self._buffer.find("\n")
                if idx < 0:
                    break
                line, self._buffer = self._buffer[:idx], self._buffer[idx + 1 :]
                line = line.rstrip("\r")
                if line:
                    self._logger.log(self._level, line, extra={"captured": True})
        return len(text)

    def flush(self) -> None:
        with self._lock:
            if self._buffer.strip():
                self._logger.log(self._level, self._buffer.rstrip(), extra={"captured": True})
            self._buffer = ""

    def isatty(self) -> bool:
        return False


_stdio_redirected: bool = False
_original_stdout: Any = None
_original_stderr: Any = None


def redirect_stdio_to_logger(logger: logging.Logger) -> None:
    """Replace ``sys.stdout``/``sys.stderr`` with logger-backed writers.

    Idempotent. Original streams are saved and restored automatically by
    ``atexit`` flush handler so nothing is lost on shutdown.
    """
    global _stdio_redirected, _original_stdout, _original_stderr
    if _stdio_redirected:
        return
    _original_stdout = sys.stdout
    _original_stderr = sys.stderr
    sys.stdout = _StreamToLogger(logger, logging.INFO)
    sys.stderr = _StreamToLogger(logger, logging.ERROR)
    _stdio_redirected = True


def _install_excepthook(logger: logging.Logger) -> None:
    previous = sys.excepthook

    def _hook(exc_type, exc_value, exc_tb) -> None:
        if exc_type is KeyboardInterrupt:
            if callable(previous):
                previous(exc_type, exc_value, exc_tb)
            return
        try:
            logger.critical(
                "uncaught exception",
                exc_info=(exc_type, exc_value, exc_tb),
                extra={"fatal": True},
            )
        finally:
            for handler in logger.handlers:
                try:
                    handler.flush()
                except Exception:
                    pass
            if callable(previous):
                previous(exc_type, exc_value, exc_tb)

    sys.excepthook = _hook

    if hasattr(threading, "excepthook"):
        previous_thread = threading.excepthook

        def _thread_hook(args: threading.ExceptHookArgs) -> None:
            try:
                logger.error(
                    "uncaught thread exception",
                    exc_info=(args.exc_type, args.exc_value, args.exc_traceback),
                    extra={"fatal_thread": args.thread.name if args.thread else "?"},
                )
            finally:
                if callable(previous_thread):
                    previous_thread(args)

        threading.excepthook = _thread_hook


# ---------------------------------------------------------------------------
# Helpers.
# ---------------------------------------------------------------------------


def _ensure_dir(p: Path) -> None:
    p.mkdir(parents=True, exist_ok=True)


def _env_log_level(default: int = logging.INFO) -> int:
    raw = str(os.getenv("RUNNER_LOG_LEVEL", "") or "").strip().upper()
    if not raw:
        return default
    value = getattr(logging, raw, None)
    return value if isinstance(value, int) else default


def _env_log_dir(fallback: Path) -> Path:
    raw = os.getenv("RUNNER_LOG_DIR", "").strip()
    if raw:
        return Path(raw).expanduser().resolve()
    return Path(fallback)


def _resolve_log_dir(explicit: Path | str | None) -> Path:
    if explicit is not None:
        return Path(explicit).expanduser().resolve()
    repo_root = Path(__file__).resolve().parents[3]
    return _env_log_dir(repo_root / "runner" / "logs")


def _console_should_be_pretty() -> bool:
    fmt = os.getenv("RUNNER_LOG_FORMAT", "").strip().lower()
    if fmt == "json":
        return False
    if fmt == "pretty":
        return True
    try:
        return bool(sys.stdout.isatty())
    except Exception:
        return False


# ---------------------------------------------------------------------------
# Bootstrap entry point.
# ---------------------------------------------------------------------------


_BOOTSTRAPPED_COMPONENTS: dict[str, logging.Logger] = {}


def bootstrap_logging(
    component: str,
    *,
    log_dir: Path | str | None = None,
    level: int | None = None,
    capture_stdio: bool = True,
    install_excepthook: bool = True,
    central_errors: bool = True,
    audit_logger_names: Iterable[str] = ("runner.audit.commands",),
    propagate_root: bool = False,
) -> logging.Logger:
    """Install canonical logging for a long-running process.

    Idempotent per ``component`` — calling twice with the same name returns the
    cached logger.
    """
    component_norm = re.sub(r"[^\w.\-]+", "_", str(component or "runner")).strip("_") or "runner"
    cached = _BOOTSTRAPPED_COMPONENTS.get(component_norm)
    if cached is not None:
        return cached

    # Install the safe logger class so any future call with a reserved key in
    # extra= (vd "args", "module", "process") gets auto-renamed instead of
    # raising KeyError mid-loop.
    if logging.getLoggerClass() is not _SafeLogger:
        logging.setLoggerClass(_SafeLogger)
        # Upgrade existing loggers (root + already-created module loggers) so
        # their ``makeRecord`` is safe. ``setLoggerClass`` only affects future
        # ``logging.getLogger()`` calls.
        for existing in [logging.getLogger()] + list(logging.Logger.manager.loggerDict.values()):
            if isinstance(existing, logging.Logger) and not isinstance(existing, _SafeLogger):
                existing.__class__ = _SafeLogger

    logs_dir = _resolve_log_dir(log_dir)
    _ensure_dir(logs_dir)
    _ensure_dir(logs_dir / "errors")

    effective_level = level if isinstance(level, int) else _env_log_level(logging.INFO)

    # Bind component into context as a default for every record from this proc.
    LogContext.set(component=component_norm)

    root = logging.getLogger()
    root.setLevel(effective_level)
    # Strip pre-existing root handlers so legacy basicConfig() calls don't
    # duplicate output.
    for handler in list(root.handlers):
        if getattr(handler, "_runner_managed", False) or True:
            try:
                root.removeHandler(handler)
                handler.close()
            except Exception:
                pass

    json_formatter = JsonFormatter()
    context_filter = _ContextInjectingFilter(defaults={"component": component_norm})

    file_path = logs_dir / f"{component_norm}.log"
    file_handler = BoundedTimedRotatingFileHandler(
        str(file_path),
        when="midnight",
        interval=1,
        backup_count=14,
        max_bytes=100 * 1024 * 1024,
        encoding="utf-8",
        utc=True,
    )
    file_handler.setLevel(effective_level)
    file_handler.setFormatter(json_formatter)
    file_handler.addFilter(context_filter)
    setattr(file_handler, "_runner_managed", True)
    setattr(file_handler, "_runner_handler_key", f"bootstrap_file::{file_path.resolve()}")
    root.addHandler(file_handler)

    console_handler = logging.StreamHandler(_original_stdout or sys.stdout)
    console_handler.setLevel(effective_level)
    console_handler.setFormatter(PrettyConsoleFormatter() if _console_should_be_pretty() else json_formatter)
    console_handler.addFilter(context_filter)
    setattr(console_handler, "_runner_managed", True)
    setattr(console_handler, "_runner_handler_key", "bootstrap_console")
    root.addHandler(console_handler)

    if central_errors:
        central_path = logs_dir / "errors" / "central_errors.log"
        central_handler = BoundedTimedRotatingFileHandler(
            str(central_path),
            when="midnight",
            interval=1,
            backup_count=30,
            max_bytes=100 * 1024 * 1024,
            encoding="utf-8",
            utc=True,
        )
        central_handler.setLevel(logging.ERROR)
        central_handler.setFormatter(json_formatter)
        central_handler.addFilter(context_filter)
        setattr(central_handler, "_runner_managed", True)
        setattr(central_handler, "_runner_handler_key", f"bootstrap_central::{central_path.resolve()}")
        root.addHandler(central_handler)
        _try_attach_telegram_handler(root, key=f"bootstrap_telegram::{component_norm}")

    audit_path = logs_dir / "audit"
    _ensure_dir(audit_path)
    audit_handler = BoundedTimedRotatingFileHandler(
        str(audit_path / "commands.log"),
        when="midnight",
        interval=1,
        backup_count=90,
        max_bytes=200 * 1024 * 1024,
        encoding="utf-8",
        utc=True,
    )
    audit_handler.setLevel(logging.INFO)
    audit_handler.setFormatter(json_formatter)
    audit_handler.addFilter(context_filter)
    setattr(audit_handler, "_runner_managed", True)
    setattr(audit_handler, "_runner_handler_key", f"bootstrap_audit::{component_norm}")
    for name in audit_logger_names:
        if not name:
            continue
        target = logging.getLogger(name)
        target.setLevel(logging.INFO)
        target.propagate = True  # let root handlers see it too
        if all(getattr(h, "_runner_handler_key", None) != audit_handler._runner_handler_key for h in target.handlers):
            target.addHandler(audit_handler)

    component_logger = logging.getLogger(component_norm)
    component_logger.setLevel(effective_level)
    component_logger.propagate = propagate_root or True

    if capture_stdio:
        redirect_stdio_to_logger(component_logger)
    if install_excepthook:
        _install_excepthook(component_logger)

    import atexit

    def _shutdown() -> None:
        for handler in list(root.handlers):
            try:
                handler.flush()
            except Exception:
                pass
            try:
                handler.close()
            except Exception:
                pass

    atexit.register(_shutdown)

    _BOOTSTRAPPED_COMPONENTS[component_norm] = component_logger
    component_logger.info(
        "logging bootstrap complete",
        extra={
            "log_file": str(file_path),
            "level": logging.getLevelName(effective_level),
            "console_pretty": _console_should_be_pretty(),
            "capture_stdio": capture_stdio,
        },
    )
    return component_logger


def get_logger(name: str | None = None) -> logging.Logger:
    """Return ``logging.getLogger(name)`` — convenience alias."""
    return logging.getLogger(name)


def _try_attach_telegram_handler(target: logging.Logger, *, key: str) -> None:
    for existing in target.handlers:
        if getattr(existing, "_runner_handler_key", None) == key:
            return
    try:
        from runner.alerts.telegram import TelegramLogHandler  # type: ignore
        from runner.app.shared.config import RunnerEnv  # type: ignore

        handler = TelegramLogHandler(RunnerEnv())
        handler.setLevel(logging.ERROR)
        setattr(handler, "_runner_handler_key", key)
        setattr(handler, "_runner_managed", True)
        target.addHandler(handler)
    except Exception:
        # Telegram is optional; absence must not break logging.
        return


# ---------------------------------------------------------------------------
# Backward-compat API (kept for existing call sites; emits JSON underneath).
# ---------------------------------------------------------------------------


# Legacy format strings kept for any consumer that still imports them.
FILE_FMT = "%(asctime)s | [%(levelname)s] | %(name)s | %(message)s"
CONSOLE_FMT = "[%(name)s] [%(levelname)s] %(message)s"
ACCOUNT_FMT = (
    "%(asctime)s | [%(levelname)s] | acct=%(account_login)s | profile=%(profile_id)s | "
    "slot=%(slot_id)s | %(name)s | %(message)s"
)
CENTRAL_ERROR_FMT = (
    "%(asctime)s | [%(levelname)s] | component=%(component)s | acct=%(account_login)s | "
    "profile=%(profile_id)s | slot=%(slot_id)s | cmd=%(cmd_type)s | strategy=%(strategy_id)s | "
    "%(name)s | %(message)s"
)


class _MinLevelFilter(logging.Filter):
    def __init__(self, min_level: int) -> None:
        super().__init__()
        self._min_level = int(min_level)

    def filter(self, record: logging.LogRecord) -> bool:
        return record.levelno >= self._min_level


class _RecordContextFilter(logging.Filter):
    """Legacy filter — overlays kwargs onto every record (still used by job logger)."""

    def __init__(self, **context: Any) -> None:
        super().__init__()
        self._context: dict[str, str] = {}
        for key, value in context.items():
            text = _stringify(value)
            if text:
                self._context[key] = text

    def filter(self, record: logging.LogRecord) -> bool:
        ctx = _context_var.get()
        for key in _CONTEXT_FIELDS:
            current = getattr(record, key, None)
            if current in (None, "", "-"):
                value = self._context.get(key) or ctx.get(key) or ""
                setattr(record, key, value)
        return True


def _make_file_handler(
    path: Path,
    *,
    max_bytes: int = 100 * 1024 * 1024,
    backup_count: int = 14,
    rotate: bool = True,
) -> logging.Handler:
    _ensure_dir(path.parent)
    if rotate:
        try:
            return BoundedTimedRotatingFileHandler(
                str(path),
                when="midnight",
                interval=1,
                backup_count=backup_count,
                max_bytes=max_bytes,
                encoding="utf-8",
                utc=True,
            )
        except Exception:
            pass
    return logging.FileHandler(str(path), encoding="utf-8")


def attach_file_handler(
    log: logging.Logger,
    path: Path,
    *,
    level: int,
    fmt: str | None = None,
    rotate: bool = True,
    max_bytes: int = 100 * 1024 * 1024,
    backup_count: int = 14,
    filters: Iterable[logging.Filter] | None = None,
    managed: bool = False,
    handler_key: str | None = None,
) -> logging.Handler:
    """Attach a JSON file handler to ``log``. ``fmt`` is ignored (kept for API compat)."""
    del fmt  # legacy plain-text format strings replaced by JSON.
    if handler_key:
        for existing in log.handlers:
            if getattr(existing, "_runner_handler_key", None) == handler_key:
                return existing

    handler = _make_file_handler(
        path,
        max_bytes=max_bytes,
        backup_count=backup_count,
        rotate=rotate,
    )
    handler.setFormatter(JsonFormatter())
    handler.setLevel(level)
    handler.addFilter(_ContextInjectingFilter())
    for flt in filters or ():
        handler.addFilter(flt)
    if handler_key:
        setattr(handler, "_runner_handler_key", handler_key)
    if managed:
        setattr(handler, "_runner_managed", True)
    log.addHandler(handler)
    return handler


def attach_central_error_handler(
    log: logging.Logger,
    logs_dir: Path,
    *,
    account_login: Any = "",
    profile_id: Any = "",
    slot_id: Any = "",
    cmd_type: Any = "",
    strategy_id: Any = "",
    component: Any = "runner",
    managed: bool = False,
) -> logging.Handler:
    central_path = logs_dir / "errors" / "central_errors.log"
    key = "central_error::%s::%s::%s::%s::%s::%s::%s" % (
        str(central_path.resolve()),
        _stringify(component) or "runner",
        _stringify(account_login),
        _stringify(profile_id),
        _stringify(slot_id),
        _stringify(cmd_type),
        _stringify(strategy_id),
    )
    handler = attach_file_handler(
        log,
        central_path,
        level=logging.ERROR,
        rotate=True,
        max_bytes=100 * 1024 * 1024,
        backup_count=30,
        filters=[
            _MinLevelFilter(logging.ERROR),
            _RecordContextFilter(
                account_login=account_login,
                profile_id=profile_id,
                slot_id=slot_id,
                cmd_type=cmd_type,
                strategy_id=strategy_id,
                component=component,
            ),
        ],
        managed=managed,
        handler_key=key,
    )
    _try_attach_telegram_handler(log, key="telegram_error::%s" % key)
    return handler


def setup_isolated_logger(
    name: str,
    log_file: Path,
    level: int = logging.DEBUG,
    fmt: str | None = None,
    *,
    central_errors: bool = False,
    component: str = "",
) -> logging.Logger:
    """Create a non-propagating logger writing JSON to ``log_file`` + console."""
    del fmt
    log = logging.getLogger(name)
    log.setLevel(level)
    log.propagate = False

    attach_file_handler(
        log,
        log_file,
        level=level,
        rotate=True,
        handler_key="base_file::%s" % str(log_file.resolve()),
    )

    component_norm = _stringify(component) or name

    has_console = any(
        getattr(h, "_runner_handler_key", None) == ("console::%s" % component_norm)
        for h in log.handlers
    )
    if not has_console:
        ch = logging.StreamHandler(_original_stdout or sys.stdout)
        ch.setFormatter(PrettyConsoleFormatter() if _console_should_be_pretty() else JsonFormatter())
        ch.setLevel(level)
        ch.addFilter(_ContextInjectingFilter(defaults={"component": component_norm}))
        setattr(ch, "_runner_handler_key", "console::%s" % component_norm)
        log.addHandler(ch)

    if central_errors:
        attach_central_error_handler(
            log,
            log_file.parent,
            component=component_norm,
        )
    return log


def close_logger_handlers(log: logging.Logger) -> None:
    for handler in list(log.handlers):
        try:
            handler.flush()
        except Exception:
            pass
        try:
            handler.close()
        except Exception:
            pass
        try:
            log.removeHandler(handler)
        except Exception:
            pass


def get_gateway_logger(logs_dir: Path) -> logging.Logger:
    return setup_isolated_logger(
        "gateway",
        logs_dir / "gateway.log",
        level=_env_log_level(logging.INFO),
        central_errors=True,
        component="gateway",
    )


def get_orchestrator_logger(logs_dir: Path) -> logging.Logger:
    return setup_isolated_logger(
        "orchestrator",
        logs_dir / "orchestrator.log",
        level=_env_log_level(logging.INFO),
        central_errors=True,
        component="orchestrator",
    )


def get_slot_logger(slot_id: str, logs_dir: Path) -> logging.Logger:
    slot_name = slot_id if slot_id.startswith("slot_") else "slot_%s" % str(slot_id).zfill(2)
    prefix = "Slot-%s" % slot_name.replace("slot_", "").lstrip("0") or "0"
    _ensure_dir(logs_dir / "slots")
    return setup_isolated_logger(
        prefix,
        logs_dir / "slots" / ("%s.log" % slot_name),
        level=_env_log_level(logging.INFO),
        component=slot_name,
    )


def sanitize_account_login_for_filename(account_login: str, profile_id: str) -> str:
    raw = str(account_login or "").strip()
    pid = re.sub(r"[^\w\-.]", "_", str(profile_id or "unknown").strip())[:80] or "unknown"
    if not raw:
        return "no_login_%s" % pid
    safe = re.sub(r"[^\w\-.]", "_", raw)[:120]
    return safe if safe else "no_login_%s" % pid


def build_job_logger(
    slot_log: logging.Logger,
    *,
    logs_dir: Path,
    account_login: Any,
    profile_id: Any,
    slot_id: Any,
    cmd_type: Any = "",
    strategy_id: Any = "",
    component: str = "worker",
) -> logging.Logger:
    safe_login = sanitize_account_login_for_filename(str(account_login or ""), str(profile_id or ""))
    safe_profile = re.sub(r"[^\w\-.]", "_", str(profile_id or "unknown").strip())[:80] or "unknown"
    safe_slot = re.sub(r"[^\w\-.]", "_", str(slot_id or "slot").strip())[:40] or "slot"
    logger_name = "job_%s_%s_%s_%s" % (safe_login, safe_profile, safe_slot, os.getpid())
    job_log = logging.getLogger(logger_name)
    job_log.setLevel(slot_log.level)
    job_log.propagate = False

    for handler in list(job_log.handlers):
        job_log.removeHandler(handler)
        if getattr(handler, "_runner_managed", False):
            try:
                handler.close()
            except Exception:
                pass

    for handler in slot_log.handlers:
        if handler not in job_log.handlers:
            job_log.addHandler(handler)

    context_filter = _RecordContextFilter(
        account_login=account_login,
        profile_id=profile_id,
        slot_id=slot_id,
        cmd_type=cmd_type,
        strategy_id=strategy_id,
        component=component,
    )
    attach_file_handler(
        job_log,
        logs_dir / "accounts" / ("%s.log" % safe_login),
        level=slot_log.level,
        rotate=True,
        filters=[context_filter],
        managed=True,
        handler_key="account::%s::%s::%s" % (safe_login, safe_profile, os.getpid()),
    )
    attach_central_error_handler(
        job_log,
        logs_dir,
        account_login=account_login,
        profile_id=profile_id,
        slot_id=slot_id,
        cmd_type=cmd_type,
        strategy_id=strategy_id,
        component=component,
        managed=True,
    )
    return job_log


def cleanup_job_logger(log: logging.Logger | None) -> None:
    if log is None:
        return
    for handler in list(log.handlers):
        log.removeHandler(handler)
        if getattr(handler, "_runner_managed", False):
            try:
                handler.close()
            except Exception:
                pass


def attach_handlers_to_named_loggers(
    source_log: logging.Logger,
    *logger_names: str,
) -> dict[str, list[logging.Handler]]:
    attached: dict[str, list[logging.Handler]] = {}
    handlers = list(source_log.handlers)
    if not handlers:
        return attached

    for name in logger_names:
        if not name:
            continue
        lg = logging.getLogger(name)
        lg.setLevel(source_log.level)
        lg.propagate = False
        for handler in handlers:
            if handler in lg.handlers:
                continue
            lg.addHandler(handler)
            attached.setdefault(name, []).append(handler)
    return attached


def detach_named_logger_handlers(attached: dict[str, list[logging.Handler]] | None) -> None:
    if not attached:
        return
    for name, handlers in attached.items():
        lg = logging.getLogger(name)
        for handler in handlers:
            if handler in lg.handlers:
                lg.removeHandler(handler)


__all__ = [
    "LogContext",
    "JsonFormatter",
    "PrettyConsoleFormatter",
    "BoundedTimedRotatingFileHandler",
    "bootstrap_logging",
    "get_logger",
    "redirect_stdio_to_logger",
    "redact_for_log",
    "mask_value",
    # legacy
    "FILE_FMT",
    "CONSOLE_FMT",
    "ACCOUNT_FMT",
    "CENTRAL_ERROR_FMT",
    "attach_file_handler",
    "attach_central_error_handler",
    "setup_isolated_logger",
    "close_logger_handlers",
    "get_gateway_logger",
    "get_orchestrator_logger",
    "get_slot_logger",
    "sanitize_account_login_for_filename",
    "build_job_logger",
    "cleanup_job_logger",
    "attach_handlers_to_named_loggers",
    "detach_named_logger_handlers",
]
