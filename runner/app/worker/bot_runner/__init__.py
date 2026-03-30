"""MT5 bot worker: start_bot, warm pool, strategy load. Split package; public API unchanged."""
from __future__ import annotations

from ._paths import APP_DIR, SPIDER_ROOT, bootstrap_sys_path, ensure_spider_root_on_path, resolve_spider_root, runner_root_path

_resolve_spider_root = resolve_spider_root
_ensure_spider_root_on_path = ensure_spider_root_on_path
bootstrap_sys_path()

from .context import StrategyContext, _StreamToLogger
from .env_helpers import _runner_env_storage, _warm_inbox_after_detach, _warm_inbox_after_ttl
from .events import _make_error_event, _push_event
from .heartbeat import _heartbeat_extra_from_job, _heartbeat_loop
from .lifecycle import (
    _clear_warm_registry_file,
    _detach_signal_watcher,
    _emit_ready_or_prepared,
    _hold_prepared_session,
    _perform_soft_detach_cleanup,
    _slot_key_from_id,
    _write_detach_ack_file,
    _write_warm_registry_file,
)
from .mt5_core import (
    _mt5_init_error_code,
    _safe_mt5_init,
    _safe_mt5_init_with_retry,
    _shutdown_mt5,
    _spawn_mt5_subprocess,
    _wait_for_broker_connection,
)
from .run_main import run_bot
from .slot_health import _mark_slot_unhealthy
from .strategy import _run_strategy
from .warm_pool import _warm_inbox_wants_cold_start, run_slot_inbox_loop, run_warm_loop

__all__ = [
    "APP_DIR",
    "SPIDER_ROOT",
    "StrategyContext",
    "_StreamToLogger",
    "_clear_warm_registry_file",
    "_detach_signal_watcher",
    "_emit_ready_or_prepared",
    "_ensure_spider_root_on_path",
    "_heartbeat_extra_from_job",
    "_heartbeat_loop",
    "_hold_prepared_session",
    "_make_error_event",
    "_mark_slot_unhealthy",
    "_mt5_init_error_code",
    "_perform_soft_detach_cleanup",
    "_push_event",
    "_resolve_spider_root",
    "_run_strategy",
    "_safe_mt5_init",
    "_safe_mt5_init_with_retry",
    "_shutdown_mt5",
    "_slot_key_from_id",
    "_spawn_mt5_subprocess",
    "_wait_for_broker_connection",
    "_warm_inbox_after_detach",
    "_warm_inbox_after_ttl",
    "_warm_inbox_wants_cold_start",
    "_write_detach_ack_file",
    "_write_warm_registry_file",
    "bootstrap_sys_path",
    "resolve_spider_root",
    "ensure_spider_root_on_path",
    "runner_root_path",
    "run_bot",
    "run_slot_inbox_loop",
    "run_warm_loop",
]

