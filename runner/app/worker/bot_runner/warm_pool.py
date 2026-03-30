from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any

from ._deps import kill_existing_terminal, mt5, prepare_files
from .env_helpers import _runner_env_storage
from .events import _push_event
from .lifecycle import _clear_warm_registry_file, _write_warm_registry_file
from .mt5_core import _safe_mt5_init_with_retry
from .slot_health import _mark_slot_unhealthy

def _warm_inbox_wants_cold_start(job: dict[str, Any], *, first_inbox_job: bool) -> bool:
    """Kill terminal then full boot (already_initialized=False): reliability over zero-kill hot-swap."""
    if str(job.get("cold_start") or "").strip().lower() in ("1", "true", "yes", "on"):
        return True
    cmd = str(job.get("cmd_type") or "").strip().lower()
    if cmd == "prepare_account":
        return os.getenv("WARM_PREPARE_ACCOUNT_COLD_START", "1").strip().lower() in ("1", "true", "yes", "on")
    if first_inbox_job and os.getenv("WARM_FORCE_COLD_FIRST_USER_ATTACH", "1").strip().lower() in ("1", "true", "yes", "on"):
        return True
    return False

def run_slot_inbox_loop(
    slot_id: str,
    slot_key: str,
    terminal_path: str,
    slot_dir: str,
    config_path: str,
    boot_timeout_sec: float,
    boot_wait_sec: float,
    init_retry_count: int,
    env,
    log,
) -> None:
    """Poll warm_inbox (zero-kill). Per job: login user -> run; on stop/TTL end -> parking -> next user."""
    from . import run_main

    inbox_dir = env.warm_inbox_dir().resolve()
    first_inbox_job = True
    while True:
        inbox_path = inbox_dir / f"{slot_id}.json"
        if inbox_path.exists():
            try:
                log.info("[WARM_POOL] New job for slot %s", slot_id)
                with open(inbox_path, "r", encoding="utf-8") as f:
                    job = json.load(f)
                try:
                    inbox_path.unlink()
                except Exception as ex:
                    log.warning("Could not unlink inbox %s: %s", inbox_path, ex)
                job_cmd_in = str(job.get("cmd_type") or "").strip().lower()
                if _warm_inbox_wants_cold_start(job, first_inbox_job=first_inbox_job):
                    log.info(
                        "[WARM_POOL] cold_start (kill + full boot, no hot-swap) slot=%s profile_id=%s cmd=%s",
                        slot_id,
                        job.get("profile_id"),
                        str(job.get("cmd_type") or ""),
                    )
                    try:
                        kill_existing_terminal(slot_dir)
                    except Exception as ex:
                        log.warning("[WARM_POOL] cold_start kill_existing_terminal failed slot=%s err=%s", slot_id, ex)
                    time.sleep(1.0)
                    ret = run_main.run_bot(job, log, already_initialized=False)
                else:
                    ret = run_main.run_bot(job, log, already_initialized=True)
                log.info("[WARM_POOL] Slot job finished slot_id=%s ret=%s", slot_id, ret)
                first_inbox_job = False
                try:
                    cfg = _runner_env_storage()
                    reinit = getattr(cfg, "warm_reinit_after_job", False)
                except Exception:
                    reinit = os.getenv("WARM_REINIT_AFTER_JOB", "0").strip().lower() in ("1", "true", "yes", "on")
                if reinit:
                    log.warning(
                        "[WARM_POOL] WARM_REINIT_AFTER_JOB ignored under zero-kill policy slot=%s",
                        slot_id,
                    )
                    _push_event(
                        {
                            "event": "warm_reinit_skipped_zero_kill",
                            "event_type": "warm_reinit_skipped_zero_kill",
                            "slot_id": slot_id,
                            "node_id": os.getenv("NODE_ID", ""),
                        }
                    )
                try:
                    prepare_files(
                        slot_dir,
                        kill_first=False,
                        warm_mode=True,
                        runtime_log=log,
                        profile_id="",
                        slot_id=slot_key,
                    )
                except Exception as ex:
                    log.warning("[WARM_POOL] post-job warm prepare_files slot=%s err=%s", slot_id, ex)
                _push_event({"event": "warm_ready", "slot_id": slot_id})
            except Exception as e:
                log.exception("Warm job execution failed slot_id=%s error=%s", slot_id, e)
        time.sleep(1.0)


def run_warm_loop(slot_id: str, env, log) -> None:
    base = (getattr(env, "mt5_instances_dir", None) or "").strip()
    if not base:
        from ._paths import runner_root_path

        base = str(runner_root_path() / "engineer" / "slots")

    slot_key = slot_id if str(slot_id).strip().startswith("slot_") else "slot_%s" % str(slot_id).zfill(2)
    sp = Path(base).resolve() / slot_key
    terminal_path = str(sp / "terminal64.exe")
    slot_dir = str(sp)
    config_path = os.path.join(slot_dir, "config", "config.ini")

    boot_timeout_sec = float(os.getenv("MT5_BOOT_TIMEOUT_SEC", "45"))
    boot_wait_sec = min(8.0, max(5.0, float(os.getenv("MT5_INIT_BOOT_WAIT_SEC", "6"))))
    init_retry_count = int(os.getenv("MT5_INIT_RETRY_COUNT", "2"))
    templates_root = os.getenv("TEMPLATES_ROOT", "")

    log.info("[WARM_POOL] Äang chuáº©n bá»‹ Slot %s", slot_id)

    if not templates_root or not Path(templates_root).exists():
        log.error("[FATAL] Warm Slot %s tháº¥t báº¡i: KhÃ´ng tÃ¬m tháº¥y TEMPLATES_ROOT '%s'", slot_id, templates_root)
        return

    template_terminal = Path(templates_root) / "terminal64.exe"
    if not template_terminal.exists():
        log.error("[FATAL] Warm Slot %s tháº¥t báº¡i: Template khÃ´ng cÃ³ terminal64.exe", slot_id)
        return

    if not (Path(templates_root) / "config" / "servers.dat").exists():
        log.error("[FATAL] Missing servers.dat in template")
        return

    cfg0 = _runner_env_storage()
    if getattr(cfg0, "disable_warm_standby", False) or getattr(cfg0, "no_parking_mode", False):
        log.info(
            "[DISABLE_WARM_STANDBY] or [NO_PARKING_MODE] warm worker exiting immediately slot_id=%s disable_warm=%s no_parking=%s",
            slot_id,
            getattr(cfg0, "disable_warm_standby", False),
            getattr(cfg0, "no_parking_mode", False),
        )
        return

    try:
        prepare_files(
            slot_dir,
            templates_root=templates_root,
            kill_first=False,
            warm_mode=True,
            runtime_log=log,
            profile_id="",
            slot_id=slot_key,
        )
    except Exception as e:
        log.error("Lá»—i prepare_files cho %s: %s", slot_id, e)
        return

    time.sleep(1.0)

    if not os.path.isfile(terminal_path):
        log.error("Warm Slot %s tháº¥t báº¡i: khÃ´ng tháº¥y %s", slot_id, terminal_path)
        return

    if not _safe_mt5_init_with_retry(
        terminal_path=terminal_path,
        slot_dir=slot_dir,
        timeout_sec=boot_timeout_sec,
        config_path=config_path,
        log=log,
        boot_wait_sec=boot_wait_sec,
        max_retries=init_retry_count,
    ):
        err = mt5.last_error() if mt5 else None
        err_msg = (err[1] if isinstance(err, (tuple, list)) and len(err) > 1 else str(err)) if err else "unknown"
        log.error(
            "[WARM_POOL] ERROR mt5_initialize_failed slot_id=%s terminal_path=%s slot_dir=%s config_path=%s last_error=%s",
            slot_id, terminal_path, slot_dir, config_path, err,
        )
        _mark_slot_unhealthy(
            slot_id,
            "warm_boot_mt5_initialize_failed",
            log,
            profile_id="",
            terminal_path=terminal_path,
            extra={"last_error": str(err)},
        )
        return

    cfg_w = _runner_env_storage()
    try:
        from worker.mt5_parking import login_parking_for_warm_boot, verify_parking_account_matches_cfg
    except ImportError:
        from runner.app.worker.mt5_parking import login_parking_for_warm_boot, verify_parking_account_matches_cfg
    if not login_parking_for_warm_boot(log, cfg_w):
        _mark_slot_unhealthy(
            slot_id,
            "warm_parking_login_failed",
            log,
            profile_id="",
            terminal_path=terminal_path,
            extra={},
        )
        return
    if not verify_parking_account_matches_cfg(log, cfg_w):
        _mark_slot_unhealthy(
            slot_id,
            "warm_parking_verify_failed",
            log,
            profile_id="",
            terminal_path=terminal_path,
            extra={},
        )
        return

    _push_event({"event": "warm_ready", "slot_id": slot_id})
    log.info("[WARM_POOL] Slot %s warm_ready", slot_id)

    _write_warm_registry_file(env, slot_key, log)
    try:
        run_slot_inbox_loop(
            slot_id,
            slot_key,
            terminal_path,
            slot_dir,
            config_path,
            boot_timeout_sec,
            boot_wait_sec,
            init_retry_count,
            env,
            log,
        )
    finally:
        _clear_warm_registry_file(env, slot_key, log)
