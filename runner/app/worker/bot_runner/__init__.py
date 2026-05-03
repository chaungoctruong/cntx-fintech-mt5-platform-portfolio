"""MT5 bot worker: start_bot, warm pool, strategy load. Split package; public API unchanged."""
from __future__ import annotations

import sys
from pathlib import Path

_PKG = Path(__file__).resolve().parent
APP_DIR: str = str(_PKG.parents[2])
_DEFAULT_CNTX_ROOT = str(_PKG.parents[3])

try:
    from shared.config import RunnerEnv

    _cfg = RunnerEnv()
    CNTX_ROOT: str = str(_cfg.cntx_root)
except Exception:
    CNTX_ROOT = _DEFAULT_CNTX_ROOT


def bootstrap_sys_path() -> None:
    if CNTX_ROOT not in sys.path:
        sys.path.insert(0, CNTX_ROOT)
    if APP_DIR not in sys.path:
        sys.path.insert(0, APP_DIR)


def resolve_cntx_root() -> str:
    try:
        from shared.config import RunnerEnv, find_project_root

        project_root = find_project_root().resolve()
        if project_root.is_dir():
            return str(project_root)
        cfg = RunnerEnv()
        root = getattr(cfg, "cntx_root", None)
        if root:
            p = Path(root).resolve()
            if p.is_dir():
                return str(p)
    except Exception:
        pass
    return _DEFAULT_CNTX_ROOT


def ensure_cntx_root_on_path(root: str) -> None:
    if root in sys.path:
        sys.path.remove(root)
    sys.path.insert(0, root)


def runner_root_path() -> Path:
    return _PKG.parents[3]

_resolve_cntx_root = resolve_cntx_root
_ensure_cntx_root_on_path = ensure_cntx_root_on_path
bootstrap_sys_path()

from .context import StrategyContext, _StreamToLogger
from .env_helpers import _warm_inbox_after_detach, _warm_inbox_after_ttl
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
from .slot_health import _mark_slot_unhealthy


def __getattr__(name: str):
    """Load heavy bot runtime modules only when their public API is requested.

    Resident provisioning/health workers import `mt5_core` but must not pull
    strategy dependencies such as python-dotenv.  START_BOT still gets the same
    public objects through lazy imports when it actually needs them.
    """

    if name == "run_bot":
        from .run_main import run_bot

        return run_bot
    if name == "_run_strategy":
        from .strategy import _run_strategy

        return _run_strategy
    if name in {"_warm_inbox_wants_cold_start", "run_slot_inbox_loop", "run_warm_loop"}:
        from .warm_pool import _warm_inbox_wants_cold_start, run_slot_inbox_loop, run_warm_loop

        return {
            "_warm_inbox_wants_cold_start": _warm_inbox_wants_cold_start,
            "run_slot_inbox_loop": run_slot_inbox_loop,
            "run_warm_loop": run_warm_loop,
        }[name]
    raise AttributeError(name)

__all__ = [
    "APP_DIR",
    "CNTX_ROOT",
    "StrategyContext",
    "_StreamToLogger",
    "_clear_warm_registry_file",
    "_detach_signal_watcher",
    "_emit_ready_or_prepared",
    "_ensure_cntx_root_on_path",
    "_heartbeat_extra_from_job",
    "_heartbeat_loop",
    "_hold_prepared_session",
    "_make_error_event",
    "_mark_slot_unhealthy",
    "_mt5_init_error_code",
    "_perform_soft_detach_cleanup",
    "_push_event",
    "_resolve_cntx_root",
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
    "resolve_cntx_root",
    "ensure_cntx_root_on_path",
    "runner_root_path",
    "run_bot",
    "run_slot_inbox_loop",
    "run_warm_loop",
]

