# -*- coding: utf-8 -*-
"""Isolated loggers and per-job log fan-out helpers."""
from __future__ import annotations

import logging
import os
import re
import sys
from pathlib import Path
from typing import Any, Iterable


def _ensure_dir(p: Path) -> None:
    p.mkdir(parents=True, exist_ok=True)


def _env_log_level(default: int = logging.INFO) -> int:
    raw = str(os.getenv("RUNNER_LOG_LEVEL", "") or "").strip().upper()
    if not raw:
        return default
    value = getattr(logging, raw, None)
    return value if isinstance(value, int) else default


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
    _DEFAULTS = {
        "account_login": "-",
        "profile_id": "-",
        "slot_id": "-",
        "cmd_type": "-",
        "strategy_id": "-",
        "component": "-",
    }

    def __init__(self, **context: Any) -> None:
        super().__init__()
        self._context = {k: self._normalize(v) for k, v in context.items()}

    @staticmethod
    def _normalize(value: Any) -> str:
        text = str(value or "").strip()
        return text if text else "-"

    def filter(self, record: logging.LogRecord) -> bool:
        for key, default in self._DEFAULTS.items():
            current = getattr(record, key, None)
            if current in (None, ""):
                setattr(record, key, default)
        for key, value in self._context.items():
            if value != "-":
                setattr(record, key, value)
        return True


def _make_file_handler(
    path: Path,
    *,
    max_bytes: int = 10485760,
    backup_count: int = 3,
    rotate: bool = True,
) -> logging.Handler:
    _ensure_dir(path.parent)
    if rotate:
        try:
            from logging.handlers import RotatingFileHandler

            return RotatingFileHandler(
                str(path),
                encoding="utf-8",
                maxBytes=max_bytes,
                backupCount=backup_count,
            )
        except Exception:
            pass
    return logging.FileHandler(str(path), encoding="utf-8")


def attach_file_handler(
    log: logging.Logger,
    path: Path,
    *,
    level: int,
    fmt: str,
    rotate: bool = True,
    max_bytes: int = 10485760,
    backup_count: int = 3,
    filters: Iterable[logging.Filter] | None = None,
    managed: bool = False,
    handler_key: str | None = None,
) -> logging.Handler:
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
    handler.setFormatter(logging.Formatter(fmt))
    handler.setLevel(level)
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
    key = "central_error::%s::%s::%s::%s::%s::%s::%s" % (
        str((logs_dir / "errors" / "central_errors.log").resolve()),
        str(component or "runner").strip(),
        str(account_login or "").strip(),
        str(profile_id or "").strip(),
        str(slot_id or "").strip(),
        str(cmd_type or "").strip(),
        str(strategy_id or "").strip(),
    )
    handler = attach_file_handler(
        log,
        logs_dir / "errors" / "central_errors.log",
        level=logging.ERROR,
        fmt=CENTRAL_ERROR_FMT,
        rotate=False,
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
    _attach_telegram_error_handler(log, handler_key="telegram_error::%s" % key)
    return handler


def _attach_telegram_error_handler(log: logging.Logger, *, handler_key: str) -> None:
    for existing in log.handlers:
        if getattr(existing, "_runner_handler_key", None) == handler_key:
            return
    try:
        from runner.alerts.telegram import TelegramLogHandler
        from runner.app.shared.config import RunnerEnv

        handler = TelegramLogHandler(RunnerEnv())
        setattr(handler, "_runner_handler_key", handler_key)
        log.addHandler(handler)
    except Exception:
        return


def setup_isolated_logger(
    name: str,
    log_file: Path,
    level: int = logging.DEBUG,
    fmt: str | None = None,
    *,
    central_errors: bool = False,
    component: str = "",
) -> logging.Logger:
    """Create logger that does not propagate; outputs to file and sys.stdout."""
    log = logging.getLogger(name)
    log.setLevel(level)
    log.propagate = False
    file_fmt = fmt or FILE_FMT

    attach_file_handler(
        log,
        log_file,
        level=level,
        fmt=file_fmt,
        rotate=True,
        handler_key="base_file::%s" % str(log_file.resolve()),
    )

    has_console = any(getattr(h, "stream", None) is sys.stdout for h in log.handlers)
    if not has_console:
        ch = logging.StreamHandler(sys.stdout)
        ch.setFormatter(logging.Formatter(CONSOLE_FMT))
        ch.setLevel(level)
        log.addHandler(ch)

    if central_errors:
        attach_central_error_handler(
            log,
            log_file.parent,
            component=component or name,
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
    )


def sanitize_account_login_for_filename(account_login: str, profile_id: str) -> str:
    """Safe basename for log file; empty login falls back to profile_id so files do not merge."""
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
        fmt=ACCOUNT_FMT,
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


def attach_handlers_to_named_loggers(source_log: logging.Logger, *logger_names: str) -> dict[str, list[logging.Handler]]:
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


