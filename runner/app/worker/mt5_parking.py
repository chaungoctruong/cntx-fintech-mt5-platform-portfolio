"""Parking account helpers for soft_detach (no blank logout / no-account state)."""
from __future__ import annotations

import time
from pathlib import Path
from typing import Any

try:
    import MetaTrader5 as mt5
except ImportError:
    mt5 = None

try:
    from worker.parking_policy import record_parking_state, slot_user_reservation_reason
except Exception:
    from runner.app.worker.parking_policy import record_parking_state, slot_user_reservation_reason

try:
    from runner.models.slot_contract import slot_storage_id
except Exception:
    def slot_storage_id(slot_id: Any) -> str:
        raw = str(slot_id or "").strip().lower().replace("-", "_")
        if not raw:
            return ""
        digits = ""
        if raw.startswith("slot_"):
            digits = raw[5:]
        elif raw.startswith("slot"):
            digits = raw[4:]
        elif raw.isdigit():
            digits = raw
        digits = "".join(ch for ch in digits if ch.isdigit())
        if not digits:
            return raw
        try:
            return f"slot_{int(digits):02d}"
        except Exception:
            return raw


def _no_parking_runtime(cfg: Any) -> bool:
    return bool(getattr(cfg, "no_parking_mode", False))


def _slot_is_always_on(cfg: Any, slot_id: str) -> bool:
    checker = getattr(cfg, "slot_is_always_on", None)
    if callable(checker):
        try:
            return bool(checker(slot_id))
        except Exception:
            pass
    if not bool(getattr(cfg, "always_on_slots_enabled", False)):
        return False
    target = slot_storage_id(slot_id)
    configured = {slot_storage_id(item) for item in (getattr(cfg, "always_on_slot_ids", ()) or ())}
    return bool(target and target in configured)


def no_parking_session_end_cleanup(
    log,
    cfg: Any,
    terminal_path: str,
    slot_dir: str,
    profile_id: str,
    slot_id: str,
    *,
    reason: str = "no_parking",
) -> bool:
    """Shutdown MT5 API, kill terminal processes for slot_dir (idempotent). No parking login."""
    log.info(
        "[TERMINAL_KILL_CLEANUP] start profile_id=%s slot_id=%s terminal=%s reason=%s parking_bypassed=%s",
        profile_id,
        slot_id,
        terminal_path,
        reason,
        _no_parking_runtime(cfg),
    )
    stop_strategy_only(log, profile_id)
    try:
        disable_algo_trading_if_enabled(terminal_path, log, cfg)
    except Exception as e:
        log.debug("[TERMINAL_KILL_CLEANUP] disable_algo err=%s", e)
    if mt5:
        try:
            mt5.shutdown()
            log.info("[TERMINAL_KILL_CLEANUP] mt5.shutdown ok slot_id=%s", slot_id)
        except Exception as e:
            log.debug("[TERMINAL_KILL_CLEANUP] mt5.shutdown err=%s", e)
    terminal_killed = False
    if _slot_is_always_on(cfg, slot_id):
        log.info(
            "[ALWAYS_ON_SLOT] preserve terminal process during cleanup profile_id=%s slot_id=%s slot_dir=%s",
            profile_id,
            slot_id,
            slot_dir,
        )
    else:
        try:
            from worker.mt5_surgeon import kill_existing_terminal
        except ImportError:
            from runner.app.worker.mt5_surgeon import kill_existing_terminal
        try:
            kill_existing_terminal(slot_dir)
            terminal_killed = True
            log.info("[TERMINAL_KILL_CLEANUP] kill_existing_terminal done slot_dir=%s", slot_dir)
        except Exception as e:
            log.warning("[TERMINAL_KILL_CLEANUP] kill_existing_terminal err=%s", e)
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
        log.info("[TERMINAL_KILL_CLEANUP] warm profile sanitized slot_dir=%s", slot_dir)
    except Exception as e:
        log.warning("[TERMINAL_KILL_CLEANUP] warm sanitize err=%s", e)
    log.info(
        "[TERMINAL_KILL_CLEANUP] complete profile_id=%s slot_id=%s terminal_killed=%s",
        profile_id,
        slot_id,
        1 if terminal_killed else 0,
    )
    return True


def stop_strategy_only(log, profile_id: str) -> None:
    log.info("[SOFT_DETACH] stop_strategy_only profile_id=%s (strategy thread already stopped)", profile_id)


def disable_algo_trading_if_enabled(terminal_path: str, log, cfg: Any) -> None:
    if not getattr(cfg, "parking_disable_algo", True):
        log.info("[SOFT_DETACH] skip disable algo (PARKING_DISABLE_ALGO=false)")
        return
    try:
        from worker.mt5_surgeon import set_experts_disabled_for_detach
    except ImportError:
        from runner.app.worker.mt5_surgeon import set_experts_disabled_for_detach
    set_experts_disabled_for_detach(terminal_path, runtime_log=log)
    log.info("[SOFT_DETACH] experts/algo disabled in ini path=%s", terminal_path)


def switch_to_parking_account(log, cfg: Any) -> bool:
    if _no_parking_runtime(cfg):
        log.info("[NO_PARKING_MODE] bypass switch_to_parking_account")
        return True
    if not mt5:
        log.error("[PARKING] MetaTrader5 not loaded")
        return False
    if not getattr(cfg, "parking_on_soft_detach", True):
        log.info("[PARKING] PARKING_ON_SOFT_DETACH=false — skip parking login")
        return True
    if not getattr(cfg, "parking_enabled", True):
        log.warning("[PARKING] PARKING_ENABLED=false — skip parking login")
        return True
    login = int(getattr(cfg, "parking_login", 0) or 0)
    pw = str(getattr(cfg, "parking_password", "") or "")
    srv = str(getattr(cfg, "parking_server", "") or "").strip()
    if login <= 0 or not pw or not srv:
        log.error("[PARKING] missing PARKING_LOGIN / PASSWORD / SERVER")
        return False
    ok = mt5.login(login, password=pw, server=srv)
    if not ok:
        err = mt5.last_error()
        log.error("[PARKING] mt5.login failed login=%s err=%s", login, err)
        return False
    log.info("[PARKING] mt5.login ok login=%s server=%s", login, srv)
    return True


def login_parking_for_warm_boot(log, cfg: Any) -> bool:
    """After mt5.initialize on warm worker: force login to parking (ignores PARKING_ON_SOFT_DETACH)."""
    if getattr(cfg, "disable_warm_standby", False):
        log.info("[DISABLE_WARM_STANDBY] bypass login_parking_for_warm_boot")
        return False
    if _no_parking_runtime(cfg):
        log.info("[NO_PARKING_MODE] bypass login_parking_for_warm_boot (must not warm-login)")
        return False
    if not mt5:
        log.error("[WARM_PARKING] MetaTrader5 not loaded")
        return False
    if not getattr(cfg, "parking_enabled", True):
        log.info("[WARM_PARKING] PARKING_ENABLED=false — skip parking login")
        return True
    login = int(getattr(cfg, "parking_login", 0) or 0)
    pw = str(getattr(cfg, "parking_password", "") or "")
    srv = str(getattr(cfg, "parking_server", "") or "").strip()
    if login <= 0:
        log.error("[WARM_PARKING] set PARKING_LOGIN>0 for warm pool (avoid Login=0 / empty password in config.ini)")
        return False
    if not pw or not srv:
        log.error("[WARM_PARKING] PARKING_PASSWORD and PARKING_SERVER required for warm boot")
        return False
    ok = mt5.login(login, password=pw, server=srv)
    if not ok:
        log.error("[WARM_PARKING] mt5.login failed login=%s err=%s", login, mt5.last_error())
        return False
    log.info("[WARM_PARKING] mt5.login ok login=%s server=%s", login, srv)
    return True


def verify_parking_account_matches_cfg(log, cfg: Any) -> bool:
    """Verify terminal is on parking account (for warm_ready / soft_detach)."""
    if _no_parking_runtime(cfg):
        log.info("[NO_PARKING_MODE] bypass verify_parking_account_matches_cfg")
        return True
    if not mt5:
        return False
    if not getattr(cfg, "parking_enabled", True):
        return True
    park_login = int(getattr(cfg, "parking_login", 0) or 0)
    if park_login <= 0:
        return True
    timeout = float(getattr(cfg, "parking_verify_timeout_sec", 20.0))
    park_server = str(getattr(cfg, "parking_server", "") or "").strip()
    deadline = time.monotonic() + max(5.0, timeout)
    while time.monotonic() < deadline:
        ai = mt5.account_info()
        if ai and int(ai.login) == park_login:
            srv = (getattr(ai, "server", None) or "").strip()
            if not park_server or park_server.lower() in srv.lower() or srv.lower() in park_server.lower():
                log.info("[PARKING] verify ok login=%s server=%s", ai.login, srv)
                return True
        time.sleep(0.35)
    log.error("[PARKING] verify failed expected_login=%s server=%s", park_login, park_server)
    return False


def verify_current_account_is_parking(log, cfg: Any) -> bool:
    if _no_parking_runtime(cfg):
        log.info("[NO_PARKING_MODE] bypass verify_current_account_is_parking")
        return True
    if not mt5:
        return False
    if not getattr(cfg, "parking_on_soft_detach", True):
        return True
    if not getattr(cfg, "parking_enabled", True):
        return True
    timeout = float(getattr(cfg, "parking_verify_timeout_sec", 20.0))
    park_login = int(getattr(cfg, "parking_login", 0) or 0)
    park_server = str(getattr(cfg, "parking_server", "") or "").strip()
    if park_login <= 0:
        return False
    deadline = time.monotonic() + max(5.0, timeout)
    while time.monotonic() < deadline:
        ai = mt5.account_info()
        if ai and int(ai.login) == park_login:
            srv = (getattr(ai, "server", None) or "").strip()
            if not park_server or park_server.lower() in srv.lower() or srv.lower() in park_server.lower():
                log.info("[PARKING] verified login=%s server=%s", ai.login, srv)
                return True
        time.sleep(0.35)
    log.error("[PARKING] verify timeout expected_login=%s server=%s", park_login, park_server)
    return False


def sanitize_after_parking_switch(
    slot_dir: str,
    log,
    cfg: Any,
    profile_id: str,
    slot_id: str,
) -> None:
    if _no_parking_runtime(cfg):
        log.info("[NO_PARKING_MODE] bypass sanitize_after_parking_switch slot_id=%s", slot_id)
        return
    try:
        from worker.mt5_surgeon import prepare_files
    except ImportError:
        from runner.app.worker.mt5_surgeon import prepare_files
    login = int(getattr(cfg, "parking_login", 0) or 0)
    pw = str(getattr(cfg, "parking_password", "") or "")
    srv = str(getattr(cfg, "parking_server", "") or "").strip()
    prepare_files(
        slot_dir=slot_dir,
        login=login,
        password=pw,
        server=srv,
        templates_root=None,
        kill_first=False,
        warm_mode=True,
        runtime_log=log,
        profile_id=profile_id,
        slot_id=slot_id,
        warm_parking_mode=True,
    )
    log.info("[SOFT_DETACH] sanitize_after_parking_switch wrote warm-safe parking profile slot=%s", slot_id)


def transition_terminal_to_parking_standby(
    log,
    cfg: Any,
    terminal_path: str,
    slot_dir: str,
    profile_id: str,
    slot_id: str,
) -> bool:
    """
    User session ends -> stop strategy hook -> disable EAs -> mt5.login parking -> verify -> persist ini.
    Single entry for: Telegram stop/detach, bot exit/crash, or prepare TTL expiry without detach.
    """
    if _no_parking_runtime(cfg):
        log.info(
            "[NO_PARKING_MODE] transition_terminal_to_parking_standby -> cleanup profile_id=%s slot_id=%s always_on=%s",
            profile_id,
            slot_id,
            _slot_is_always_on(cfg, slot_id),
        )
        return no_parking_session_end_cleanup(
            log, cfg, terminal_path, slot_dir, profile_id, slot_id, reason="no_parking_transition"
        )
    stop_strategy_only(log, profile_id)
    disable_algo_trading_if_enabled(terminal_path, log, cfg)
    reservation_reason = slot_user_reservation_reason(cfg, slot_id)
    if reservation_reason:
        log.info(
            "[PARKING_STANDBY] skip parking login slot_id=%s reason=%s; preserving user slot ownership",
            slot_id,
            reservation_reason,
        )
        record_parking_state(cfg, slot_id, "blocked", reason=reservation_reason, terminal_path=terminal_path)
        return True
    use_parking = (
        getattr(cfg, "parking_on_soft_detach", True)
        and getattr(cfg, "parking_enabled", True)
        and int(getattr(cfg, "parking_login", 0) or 0) > 0
        and bool(str(getattr(cfg, "parking_password", "") or "").strip())
        and bool(str(getattr(cfg, "parking_server", "") or "").strip())
    )
    if not use_parking:
        log.info(
            "[PARKING_STANDBY] unavailable -> fallback cleanup profile_id=%s slot_id=%s parking_enabled=%s parking_login=%s always_on=%s",
            profile_id,
            slot_id,
            getattr(cfg, "parking_enabled", True),
            int(getattr(cfg, "parking_login", 0) or 0),
            _slot_is_always_on(cfg, slot_id),
        )
        return no_parking_session_end_cleanup(
            log,
            cfg,
            terminal_path,
            slot_dir,
            profile_id,
            slot_id,
            reason="parking_unavailable",
        )
    if not switch_to_parking_account(log, cfg):
        return False
    if not verify_current_account_is_parking(log, cfg):
        return False
    record_parking_state(cfg, slot_id, "logged_in", reason="parking_standby", terminal_path=terminal_path)
    try:
        sanitize_after_parking_switch(slot_dir, log, cfg, profile_id, slot_id)
    except Exception as e:
        log.exception("[PARKING_STANDBY] sanitize_after_parking_switch err=%s", e)
        return False
    return True
