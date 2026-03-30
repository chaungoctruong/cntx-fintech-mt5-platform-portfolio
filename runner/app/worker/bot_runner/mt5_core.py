from __future__ import annotations

import os
import subprocess
import time
from pathlib import Path

from ._deps import mt5
from .slot_health import _mark_slot_unhealthy

def _safe_mt5_init(terminal_path: str, timeout_sec: float, log) -> bool:
    if not mt5:
        log.error("[MT5_INIT] MetaTrader5 Python package missing — pip install MetaTrader5 (same arch as terminal64.exe)")
        return False

    tp = str(Path(terminal_path).resolve())
    if not Path(tp).is_file():
        log.error("[MT5_INIT] terminal64.exe not found: %s", tp)
        return False

    deadline = time.monotonic() + timeout_sec
    init_poll_sec = float(os.getenv("MT5_INIT_POLL_SEC", "0.5"))

    log.info("[MT5_INIT] Waiting timeout=%ss path=%s (resolved)", timeout_sec, tp)
    time.sleep(1.0)

    while time.monotonic() < deadline:
        try:
            if mt5.initialize(path=tp, portable=True):
                return True
        except Exception as e:
            log.debug("Lá»—i init táº¡m thá»i: %s", e)
        time.sleep(init_poll_sec)

    err = mt5.last_error() if mt5 else None
    log.error("MT5 initialize timeout=%ss last_error=%s", timeout_sec, err)
    return False


def _mt5_init_error_code():
    if not mt5:
        return None
    err = mt5.last_error()
    if err is None:
        return None
    if isinstance(err, (tuple, list)) and len(err) > 0:
        return err[0]
    return getattr(err, "code", err)


def _shutdown_mt5(log=None) -> None:
    """manual_hard_recycle_only — automated runner paths do not call this."""
    try:
        if mt5:
            mt5.shutdown()
            if log:
                log.debug("mt5.shutdown() done")
    except Exception as e:
        if log:
            log.debug("mt5.shutdown() ignored: %s", e)


def _spawn_mt5_subprocess(
    terminal_path: str,
    slot_dir: str,
    config_path: str,
    log,
) -> bool:
    """Start terminal64.exe with portable + config. Returns False if spawn raised."""
    cfg = str(Path(config_path).resolve())
    tp = str(Path(terminal_path).resolve())
    if not Path(tp).is_file():
        log.error("[MT5_INIT] terminal64.exe missing: %s", tp)
        return False
    # Default: do not pass /enable_experts — forces chart EAs on startup and can freeze UI for every login.
    cmd = [tp, "/portable", f"/config:{cfg}", "/nobanner"]
    if os.getenv("MT5_SPAWN_ENABLE_EXPERTS", "0").strip().lower() in ("1", "true", "yes", "on"):
        cmd.insert(-1, "/enable_experts")
    try:
        flags = 0
        if os.name == "nt" and os.getenv("MT5_POPEN_NEW_PROCESS_GROUP", "0").strip().lower() in (
            "1",
            "true",
            "yes",
            "on",
        ):
            flags = subprocess.CREATE_NEW_PROCESS_GROUP
        subprocess.Popen(
            cmd,
            cwd=str(Path(slot_dir).resolve()),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=flags,
        )
        log.info("[MT5_INIT] subprocess spawned cmd=%s cwd=%s", " ".join(cmd), slot_dir)
        return True
    except Exception as e:
        log.exception("[MT5_INIT] subprocess Popen failed (will still try mt5.initialize): %s", e)
        return False


def _safe_mt5_init_with_retry(
    terminal_path: str,
    slot_dir: str,
    timeout_sec: float,
    config_path: str,
    log,
    boot_wait_sec: float,
    max_retries: int = 2,
    *,
    kill_terminal_on_retry: bool = False,
    spawn_terminal: bool = True,
) -> bool:
    """Zero-kill: never taskkill terminal; kill_terminal_on_retry is ignored (API compat)."""
    skip_subprocess = os.getenv("MT5_SKIP_SUBPROCESS_SPAWN", "0").strip().lower() in (
        "1",
        "true",
        "yes",
        "on",
    )
    # Default off: retry must not spawn another terminal64.exe — zero-kill never removes the first
    # spawn, so a second Popen duplicates processes on the same slot (hangs, duplicate accounts in Task Manager).
    spawn_on_retry = os.getenv("MT5_SPAWN_ON_RETRY", "0").strip().lower() in (
        "1",
        "true",
        "yes",
        "on",
    )
    if skip_subprocess:
        log.info("[MT5_INIT] MT5_SKIP_SUBPROCESS_SPAWN=1 — only mt5.initialize (no Popen)")

    for attempt in range(max_retries + 1):
        should_spawn = spawn_terminal and (
            (attempt == 0 and not skip_subprocess)
            or (attempt > 0 and spawn_on_retry and not skip_subprocess)
        )
        if should_spawn:
            _spawn_mt5_subprocess(terminal_path, slot_dir, config_path, log)
            time.sleep(boot_wait_sec)
        elif attempt > 0:
            time.sleep(min(2.0 + float(attempt), 8.0))

        if _safe_mt5_init(terminal_path, timeout_sec, log):
            return True

        code = _mt5_init_error_code()
        if attempt < max_retries:
            log.warning(
                "MT5 init retry attempt=%s/%s slot_dir=%s last_code=%s (zero-kill)",
                attempt + 1,
                max_retries + 1,
                slot_dir,
                code,
            )
            continue
        return False

    return False


def _wait_for_broker_connection(
    profile_id: str,
    slot_id: str,
    slot_dir: str,
    timeout_sec: float,
    log,
) -> bool:
    deadline = time.monotonic() + timeout_sec
    log.info("Waiting for MT5 connection to broker timeout=%ss profile_id=%s slot_id=%s", timeout_sec, profile_id, slot_id)

    while time.monotonic() < deadline:
        try:
            info = mt5.terminal_info() if mt5 else None
            if info and getattr(info, "connected", False):
                return True
        except Exception:
            pass
        time.sleep(0.5)

    _mark_slot_unhealthy(
        slot_id,
        "connection_timeout",
        log,
        profile_id=profile_id,
        terminal_path=str(Path(slot_dir) / "terminal64.exe"),
    )
    log.error("[MINIAPP_LOGIN] ERROR connection_timeout profile_id=%s slot_id=%s", profile_id, slot_id)
    return False
