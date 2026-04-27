from __future__ import annotations

from typing import Any

from runner.app.shared.execution_artifacts import clear_slot_execution_artifacts
from runner.app.worker._mt5_warm_hot_swap_helpers import mt5_login_with_timeout, verify_login_session
from runner.app.worker.bot_runner._deps import prepare_files
from runner.app.worker.bot_runner.mt5_core import (
    _safe_mt5_init_with_retry as initialize_mt5_with_retry,
    _spawn_mt5_subprocess as spawn_mt5_subprocess,
    _terminal_running as terminal_running,
    _wait_for_broker_connection as wait_for_broker_connection,
)
from runner.app.worker.mt5_surgeon import (
    kill_existing_terminal,
    prepare_terminal_log_verification_slot,
    sanitize_slot_for_verification,
    sanitize_slot_for_warm_prewarm,
    write_common_login_ini,
)

__all__ = [
    "clear_slot_execution_artifacts",
    "initialize_mt5_with_retry",
    "kill_existing_terminal",
    "login_with_timeout",
    "mt5_login_with_timeout",
    "prepare_files",
    "prepare_terminal_log_verification_slot",
    "sanitize_slot_for_verification",
    "sanitize_slot_for_warm_prewarm",
    "spawn_mt5_subprocess",
    "terminal_running",
    "verify_login_session",
    "wait_for_broker_connection",
    "write_common_login_ini",
]


def login_with_timeout(
    mt5_module: Any,
    login: int,
    password: str,
    server: str,
    timeout_sec: float,
    log,
    slot_id: str,
    profile_id: str,
) -> tuple[bool, str]:
    return mt5_login_with_timeout(mt5_module, login, password, server, timeout_sec, log, slot_id, profile_id)
