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

try:
    from worker.mt5_surgeon import sanitize_slot_for_warm_prewarm
except Exception:
    from runner.app.worker.mt5_surgeon import sanitize_slot_for_warm_prewarm

def _warm_inbox_wants_cold_start(job: dict[str, Any], *, first_inbox_job: bool) -> bool:
    """Return whether a legacy warm-inbox job may use destructive cold start."""
    cmd = str(job.get("cmd_type") or "").strip().lower()
    if cmd == "start_bot":
        # Product START_BOT must attach a new bot worker to the existing slot MT5.
        # Never honor cold_start/WARM_FORCE_COLD_FIRST_USER_ATTACH here because that kills/reopens terminal64.exe.
        return False
    if str(job.get("cold_start") or "").strip().lower() in ("1", "true", "yes", "on"):
        return True
    if cmd == "prepare_account":
        return os.getenv("WARM_PREPARE_ACCOUNT_COLD_START", "1").strip().lower() in ("1", "true", "yes", "on")
    if first_inbox_job and os.getenv("WARM_FORCE_COLD_FIRST_USER_ATTACH", "1").strip().lower() in (
        "1",
        "true",
        "yes",
        "on",
    ):
        return True
    return False


def _rebuild_idle_warm_terminal(
    slot_id: str,
    slot_key: str,
    slot_dir: str,
    env,
    log,
) -> bool:
    terminal_path = str(Path(slot_dir).resolve() / "terminal64.exe")
    config_path = os.path.join(slot_dir, "config", "config.ini")
    boot_timeout_sec = float(os.getenv("MT5_BOOT_TIMEOUT_SEC", "45"))
    boot_wait_sec = min(8.0, max(5.0, float(os.getenv("MT5_INIT_BOOT_WAIT_SEC", "6"))))
    init_retry_count = int(os.getenv("MT5_INIT_RETRY_COUNT", "2"))
    templates_root = str(getattr(env, "templates_root", "") or os.getenv("TEMPLATES_ROOT", "")).strip()
    warm_server = str(getattr(env, "mt5_warm_server", "") or os.getenv("MT5_WARM_SERVER", "")).strip()
    server_hint = warm_server

    try:
        sanitize_slot_for_warm_prewarm(
            terminal_path,
            server=server_hint,
            templates_root=templates_root or None,
        )
        prepare_files(
            slot_dir,
            login=None,
            password=None,
            server=server_hint,
            templates_root=None,
            kill_first=False,
            warm_mode=True,
            warm_idle_template_mode=False,
            runtime_log=log,
            profile_id="",
            slot_id=slot_key,
        )
    except Exception as ex:
        log.warning("[WARM_POOL] rebuild sanitize/prepare failed slot=%s err=%s", slot_id, ex)
        _mark_slot_unhealthy(
            slot_id,
            "warm_rebuild_prepare_failed",
            log,
            profile_id="",
            terminal_path=terminal_path,
            extra={"error": str(ex)},
        )
        return False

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
        log.error(
            "[WARM_POOL] rebuild mt5_initialize_failed slot_id=%s terminal_path=%s slot_dir=%s config_path=%s last_error=%s",
            slot_id,
            terminal_path,
            slot_dir,
            config_path,
            err,
        )
        _mark_slot_unhealthy(
            slot_id,
            "warm_rebuild_mt5_initialize_failed",
            log,
            profile_id="",
            terminal_path=terminal_path,
            extra={"last_error": str(err)},
        )
        return False

    return True


def _post_job_warm_transition(
    slot_id: str,
    slot_key: str,
    slot_dir: str,
    env,
    log,
) -> bool:
    try:
        cfg = _runner_env_storage()
        reinit = getattr(cfg, "warm_reinit_after_job", False)
    except Exception:
        cfg = None
        reinit = os.getenv("WARM_REINIT_AFTER_JOB", "0").strip().lower() in ("1", "true", "yes", "on")

    if reinit:
        log.warning("[WARM_POOL] WARM_REINIT_AFTER_JOB ignored under zero-kill policy slot=%s", slot_id)
        _push_event(
            {
                "event": "warm_reinit_skipped_zero_kill",
                "event_type": "warm_reinit_skipped_zero_kill",
                "slot_id": slot_id,
                "node_id": os.getenv("NODE_ID", ""),
            }
        )

    log.info("[WARM_POOL] rebuild warm terminal slot=%s reason=idle_template_cleanup", slot_id)
    return _rebuild_idle_warm_terminal(slot_id, slot_key, slot_dir, env, log)


def run_slot_inbox_loop(
    slot_id: str,
    slot_key: str,
    slot_dir: str,
    env,
    log,
) -> None:
    """Poll warm_inbox. After each user job, return the slot to a stable warm state."""
    from . import run_main

    inbox_dir = env.warm_inbox_dir().resolve()
    first_inbox_job = True
    while True:
        inbox_path = inbox_dir / f"{slot_id}.json"
        if inbox_path.exists():
            try:
                log.info("[WARM_POOL] new job slot=%s", slot_id)
                with open(inbox_path, "r", encoding="utf-8") as f:
                    job = json.load(f)
                try:
                    inbox_path.unlink()
                except Exception as ex:
                    log.warning("[WARM_POOL] inbox unlink failed path=%s err=%s", inbox_path, ex)
                if _warm_inbox_wants_cold_start(job, first_inbox_job=first_inbox_job):
                    log.info(
                        "[WARM_POOL] cold_start slot=%s profile_id=%s cmd=%s",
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
                log.info("[WARM_POOL] slot job finished slot_id=%s ret=%s", slot_id, ret)
                first_inbox_job = False
                if _post_job_warm_transition(slot_id, slot_key, slot_dir, env, log):
                    _push_event({"event": "warm_ready", "slot_id": slot_id})
                else:
                    log.warning("[WARM_POOL] slot did not return to warm_ready slot=%s", slot_id)
            except Exception as ex:
                log.exception("[WARM_POOL] warm job execution failed slot_id=%s err=%s", slot_id, ex)
        time.sleep(1.0)


def run_warm_loop(slot_id: str, env, log) -> None:
    base = (getattr(env, "mt5_instances_dir", None) or "").strip()
    if not base:
        from . import runner_root_path

        base = str(runner_root_path() / "engineer" / "slots")

    slot_key = slot_id if str(slot_id).strip().startswith("slot_") else "slot_%s" % str(slot_id).zfill(2)
    sp = Path(base).resolve() / slot_key
    slot_dir = str(sp)
    templates_root = os.getenv("TEMPLATES_ROOT", "")

    log.info("[WARM_POOL] preparing slot=%s", slot_id)

    if not templates_root or not Path(templates_root).exists():
        log.error("[FATAL] warm slot %s failed: missing TEMPLATES_ROOT '%s'", slot_id, templates_root)
        return

    template_terminal = Path(templates_root) / "terminal64.exe"
    if not template_terminal.exists():
        log.error("[FATAL] warm slot %s failed: template missing terminal64.exe", slot_id)
        return

    if not (Path(templates_root) / "config" / "servers.dat").exists():
        log.error("[FATAL] missing servers.dat in template")
        return

    cfg0 = _runner_env_storage()
    if getattr(cfg0, "disable_warm_standby", False):
        log.info(
            "[DISABLE_WARM_STANDBY] warm worker exiting immediately slot_id=%s disable_warm=%s idle_template_mode=%s",
            slot_id,
            getattr(cfg0, "disable_warm_standby", False),
            getattr(cfg0, "idle_template_mode", False),
        )
        return

    if not _rebuild_idle_warm_terminal(slot_id, slot_key, slot_dir, env, log):
        return

    _push_event({"event": "warm_ready", "slot_id": slot_id})
    log.info("[WARM_POOL] slot %s warm_ready", slot_id)

    _write_warm_registry_file(env, slot_key, log)
    try:
        run_slot_inbox_loop(
            slot_id,
            slot_key,
            slot_dir,
            env,
            log,
        )
    finally:
        _clear_warm_registry_file(env, slot_key, log)
