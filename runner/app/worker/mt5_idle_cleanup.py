"""Customer-preserving cleanup helpers for MT5 slot lifecycle.

Warm slots keep the last real customer terminal session. Normal START/STOP
cleanup never restores a seed, parking, or template account.
"""

from __future__ import annotations

from typing import Any

try:
    import MetaTrader5 as mt5
except ImportError:  # pragma: no cover - optional MT5 package in CI
    mt5 = None


def _idle_template_runtime(cfg: Any) -> bool:
    # Product policy: a warm slot is the last real customer terminal session.
    # Do not restore a seed/parking account after START/STOP; the next customer
    # START_BOT must hot-swap this same MT5 terminal with the next credentials.
    return False


def stop_strategy_only(log, profile_id: str) -> None:
    log.info("[IDLE_TEMPLATE_MODE] stop_strategy_only profile_id=%s", profile_id)


def disable_algo_trading_if_enabled(terminal_path: str, log, cfg: Any) -> None:
    # Product policy: STOP_BOT/cleanup owns the worker process only. It must not
    # toggle terminal-wide AutoTrading because the next user reuses this MT5 slot.
    log.info("[IDLE_TEMPLATE_MODE] experts/algo preserved enabled path=%s", terminal_path)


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
        "[MT5_KEEPALIVE] preserve customer terminal profile_id=%s slot_id=%s terminal=%s reason=%s",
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
        "[MT5_KEEPALIVE] customer terminal preserved profile_id=%s slot_id=%s slot_dir=%s",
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
    """Preserve the current customer MT5 session as the next warm slot state."""
    return preserve_user_terminal_after_bot_stop(
        log,
        cfg,
        terminal_path,
        slot_dir,
        profile_id,
        slot_id,
        reason=locals().get("reason", "idle_template_keep_customer_terminal"),
    )


def switch_to_idle_template_account(log, cfg: Any) -> bool:
    log.info("[IDLE_TEMPLATE_MODE] standby account switch disabled")
    return False


def prepare_idle_template_for_warm_boot(log, cfg: Any) -> bool:
    log.info("[IDLE_TEMPLATE_MODE] warm boot template account disabled")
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
    log.info("[IDLE_TEMPLATE_MODE] sanitize_after_idle_cleanup skipped; customer terminal preserved slot=%s", slot_id)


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
