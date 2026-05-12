"""Helpers for hot-swap precheck, login timeout, session verify."""
from __future__ import annotations

import os
import threading
from typing import Any


def norm_server(s: str) -> str:
    return (s or "").strip().lower()


def _job_int(job: dict[str, Any], *keys: str) -> int | None:
    for k in keys:
        v = job.get(k)
        if v is not None:
            try:
                return int(v)
            except (TypeError, ValueError):
                pass
    return None


def hot_swap_precheck(mt5_mod, job: dict[str, Any], target_server: str, log, slot_id: str, profile_id: str) -> tuple[bool, str]:
    try:
        ai = mt5_mod.account_info()
    except Exception:
        log.warning(
            "hot swap precheck: mt5.account_info() raised",
            exc_info=True,
            extra={
                "phase": "hot_swap_precheck",
                "reason": "account_info_error",
                "slot_id": slot_id,
                "profile_id": profile_id,
                "hint": "MT5 IPC likely degraded; expect cold fallback path",
            },
        )
        return False, "account_info_error"
    if not ai:
        log.info(
            "hot swap precheck: no account snapshot from MT5",
            extra={
                "phase": "hot_swap_precheck",
                "reason": "no_account_snapshot",
                "slot_id": slot_id,
                "profile_id": profile_id,
                "hint": "terminal not yet logged in; cold path will perform initial login",
            },
        )
        return False, "no_account_snapshot"
    current_srv = norm_server(getattr(ai, "server", "") or "")
    tgt_srv = norm_server(target_server)
    if os.getenv("HOT_SWAP_REQUIRE_SERVER_MATCH", "1").strip().lower() in ("1", "true", "yes", "on"):
        if current_srv and tgt_srv and current_srv != tgt_srv:
            log.info(
                "[HOT_SWAP_CHECK] slot=%s profile_id=%s current_server=%s target_server=%s -> cold",
                slot_id,
                profile_id,
                current_srv,
                tgt_srv,
            )
            return False, "server_mismatch"
    pm = getattr(ai, "margin_mode", None)
    pt = getattr(ai, "trade_mode", None)
    exp_m = _job_int(job, "expected_margin_mode", "target_margin_mode")
    exp_t = _job_int(job, "expected_trade_mode", "target_trade_mode")
    if exp_m is not None and pm is not None:
        try:
            if int(exp_m) != int(pm):
                log.info(
                    "[HOT_SWAP_CHECK] slot=%s profile_id=%s current_margin_mode=%s expected_margin_mode=%s -> cold",
                    slot_id,
                    profile_id,
                    pm,
                    exp_m,
                )
                return False, "current_vs_expected_margin_mode"
        except (TypeError, ValueError):
            pass
    if exp_t is not None and pt is not None:
        try:
            if int(exp_t) != int(pt):
                log.info(
                    "[HOT_SWAP_CHECK] slot=%s profile_id=%s current_trade_mode=%s expected_trade_mode=%s -> cold",
                    slot_id,
                    profile_id,
                    pt,
                    exp_t,
                )
                return False, "current_vs_expected_trade_mode"
        except (TypeError, ValueError):
            pass
    log.info(
        "[HOT_SWAP_CHECK] slot=%s profile_id=%s ok current_login=%s target_server=%s",
        slot_id,
        profile_id,
        getattr(ai, "login", None),
        tgt_srv,
    )
    return True, "ok"


def mt5_login_with_timeout(mt5_mod, login, password, server, timeout_sec: float, log, slot_id: str, profile_id: str) -> tuple[bool, str]:
    err = [None]
    timeout_ms = max(1000, int(max(1.0, float(timeout_sec or 1.0)) * 1000))

    def _run() -> None:
        try:
            try:
                logged_in = mt5_mod.login(int(login), password=password, server=server, timeout=timeout_ms)
            except TypeError:
                logged_in = mt5_mod.login(int(login), password=password, server=server)
            err[0] = "ok" if logged_in else "login_false"
        except Exception as e:
            err[0] = "exc:%s" % e

    th = threading.Thread(target=_run, daemon=True)
    th.start()
    th.join(timeout=timeout_sec)
    if th.is_alive():
        log.error(
            "[MT5_LOGIN] TIMEOUT slot=%s profile_id=%s timeout_sec=%s",
            slot_id,
            profile_id,
            timeout_sec,
        )
        return False, "login_timeout"
    if err[0] == "ok":
        return True, ""
    if err[0] == "login_false":
        return False, "login_returned_false"
    log.error("[MT5_LOGIN] failed slot=%s profile_id=%s err=%s", slot_id, profile_id, err[0])
    return False, err[0] or "login_error"


def verify_login_session(mt5_mod, login: int, server: str, log, slot_id: str, profile_id: str) -> tuple[bool, str]:
    try:
        ai = mt5_mod.account_info()
    except Exception as e:
        log.warning("[MT5_VERIFY] account_info slot=%s err=%s", slot_id, e)
        return False, "verify_no_account_info"
    if not ai:
        return False, "verify_account_info_none"
    cur = int(getattr(ai, "login", 0) or 0)
    if cur != int(login):
        log.error("[MT5_VERIFY] login mismatch slot=%s expected=%s got=%s", slot_id, login, cur)
        return False, "verify_login_mismatch"
    ai_srv = norm_server(getattr(ai, "server", "") or "")
    exp_srv = norm_server(server)
    if exp_srv and ai_srv and exp_srv not in ai_srv and ai_srv not in exp_srv:
        log.error("[MT5_VERIFY] server mismatch slot=%s expected=%s got=%s", slot_id, server, getattr(ai, "server", None))
        return False, "verify_server_mismatch"
    log.info(
        "[MT5_VERIFY] ok slot=%s profile_id=%s login=%s server=%s trade_mode=%s margin_mode=%s",
        slot_id,
        profile_id,
        cur,
        getattr(ai, "server", None),
        getattr(ai, "trade_mode", None),
        getattr(ai, "margin_mode", None),
    )
    return True, "ok"
