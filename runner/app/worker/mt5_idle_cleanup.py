"""Idle-template cleanup helpers for MT5 slot lifecycle.

Idle slots are returned to a clean template state. This module never logs in a
standby account and never reads standby account credentials.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

try:
    import MetaTrader5 as mt5
except ImportError:  # pragma: no cover - optional MT5 package in CI
    mt5 = None


def _idle_template_runtime(cfg: Any) -> bool:
    return True


def stop_strategy_only(log, profile_id: str) -> None:
    log.info("[IDLE_TEMPLATE_MODE] stop_strategy_only profile_id=%s", profile_id)


def disable_algo_trading_if_enabled(terminal_path: str, log, cfg: Any) -> None:
    try:
        from worker.mt5_surgeon import set_experts_disabled_for_detach
    except ImportError:
        from runner.app.worker.mt5_surgeon import set_experts_disabled_for_detach

    set_experts_disabled_for_detach(terminal_path, runtime_log=log)
    log.info("[IDLE_TEMPLATE_MODE] experts/algo disabled path=%s", terminal_path)


def preserve_user_terminal_after_bot_stop(
    log,
    cfg: Any,
    terminal_path: str,
    slot_dir: str,
    profile_id: str,
    slot_id: str,
    *,
    reason: str = "bot_worker_stopped",
) -> bool:
    """Stop only worker-side trading hooks and keep the user's MT5 terminal alive."""
    log.info(
        "[MT5_KEEPALIVE] preserve terminal profile_id=%s slot_id=%s terminal=%s reason=%s",
        profile_id,
        slot_id,
        terminal_path,
        reason,
    )
    # User START/STOP owns only the bot worker/cmd process. Never kill or reopen terminal64.exe here.
    stop_strategy_only(log, profile_id)
    try:
        disable_algo_trading_if_enabled(terminal_path, log, cfg)
    except Exception as exc:
        log.debug("[MT5_KEEPALIVE] disable_algo err=%s", exc)

    if mt5:
        try:
            mt5.shutdown()
            log.info("[MT5_KEEPALIVE] mt5.shutdown detached worker IPC slot_id=%s", slot_id)
        except Exception as exc:
            log.debug("[MT5_KEEPALIVE] mt5.shutdown err=%s", exc)

    log.info(
        "[MT5_KEEPALIVE] terminal preserved profile_id=%s slot_id=%s slot_dir=%s",
        profile_id,
        slot_id,
        slot_dir,
    )
    return True


def idle_session_end_cleanup(
    log,
    cfg: Any,
    terminal_path: str,
    slot_dir: str,
    profile_id: str,
    slot_id: str,
    *,
    reason: str = "idle_template_cleanup",
) -> bool:
    """Shutdown MT5 API, kill the slot terminal, and sanitize back to clean warm config."""
    log.info(
        "[IDLE_TEMPLATE_MODE] cleanup start profile_id=%s slot_id=%s terminal=%s reason=%s",
        profile_id,
        slot_id,
        terminal_path,
        reason,
    )
    stop_strategy_only(log, profile_id)
    try:
        disable_algo_trading_if_enabled(terminal_path, log, cfg)
    except Exception as exc:
        log.debug("[IDLE_TEMPLATE_MODE] disable_algo err=%s", exc)

    if mt5:
        try:
            mt5.shutdown()
            log.info("[IDLE_TEMPLATE_MODE] mt5.shutdown ok slot_id=%s", slot_id)
        except Exception as exc:
            log.debug("[IDLE_TEMPLATE_MODE] mt5.shutdown err=%s", exc)

    try:
        from worker.mt5_surgeon import kill_existing_terminal
    except ImportError:
        from runner.app.worker.mt5_surgeon import kill_existing_terminal

    try:
        kill_existing_terminal(slot_dir)
        log.info("[IDLE_TEMPLATE_MODE] kill_existing_terminal done slot_dir=%s", slot_dir)
    except Exception as exc:
        log.warning("[IDLE_TEMPLATE_MODE] kill_existing_terminal err=%s", exc)

    try:
        from worker.mt5_surgeon import sanitize_slot_for_warm_prewarm
    except ImportError:
        from runner.app.worker.mt5_surgeon import sanitize_slot_for_warm_prewarm

    try:
        effective_terminal_path = str(terminal_path or "").strip()
        if not effective_terminal_path:
            effective_terminal_path = str((Path(slot_dir).resolve() / "terminal64.exe"))
        sanitize_slot_for_warm_prewarm(
            effective_terminal_path,
            server=str(getattr(cfg, "mt5_warm_server", "") or "").strip(),
            templates_root=getattr(cfg, "templates_root", None),
        )
        log.info("[IDLE_TEMPLATE_MODE] warm profile sanitized slot_dir=%s", slot_dir)
    except Exception as exc:
        log.warning("[IDLE_TEMPLATE_MODE] warm sanitize err=%s", exc)

    log.info("[IDLE_TEMPLATE_MODE] cleanup complete profile_id=%s slot_id=%s", profile_id, slot_id)
    return True


def switch_to_idle_template_account(log, cfg: Any) -> bool:
    log.info("[IDLE_TEMPLATE_MODE] standby account switch disabled")
    return False


def prepare_idle_template_for_warm_boot(log, cfg: Any) -> bool:
    log.info("[IDLE_TEMPLATE_MODE] warm boot uses clean template")
    return False


def verify_idle_template_matches_cfg(log, cfg: Any) -> bool:
    log.info("[IDLE_TEMPLATE_MODE] no standby account verification required")
    return False


def verify_current_account_is_idle_template(log, cfg: Any) -> bool:
    log.info("[IDLE_TEMPLATE_MODE] no standby account identity required")
    return False


def sanitize_after_idle_cleanup(
    slot_dir: str,
    log,
    cfg: Any,
    profile_id: str,
    slot_id: str,
) -> None:
    try:
        from worker.mt5_surgeon import prepare_files
    except ImportError:
        from runner.app.worker.mt5_surgeon import prepare_files

    prepare_files(
        slot_dir=slot_dir,
        login=None,
        password=None,
        server=str(getattr(cfg, "mt5_warm_server", "") or ""),
        templates_root=None,
        kill_first=False,
        warm_mode=True,
        runtime_log=log,
        profile_id=profile_id,
        slot_id=slot_id,
        warm_idle_template_mode=False,
    )
    log.info("[IDLE_TEMPLATE_MODE] wrote clean warm profile slot=%s", slot_id)


def transition_terminal_to_idle_standby(
    log,
    cfg: Any,
    terminal_path: str,
    slot_dir: str,
    profile_id: str,
    slot_id: str,
) -> bool:
    """Return a user slot to idle without killing the verified MT5 terminal."""
    log.info(
        "[IDLE_TEMPLATE_MODE] idle keep-terminal cleanup profile_id=%s slot_id=%s",
        profile_id,
        slot_id,
    )
    # Normal bot stop/end is zero-kill: kill the bot worker/cmd only, keep terminal64.exe open for the user account.
    return preserve_user_terminal_after_bot_stop(
        log,
        cfg,
        terminal_path,
        slot_dir,
        profile_id,
        slot_id,
        reason="idle_template_keep_terminal",
    )
