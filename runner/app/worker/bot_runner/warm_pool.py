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

try:
    from worker.parking_policy import record_parking_state, slot_allows_parking
except Exception:
    from runner.app.worker.parking_policy import record_parking_state, slot_allows_parking


def _warm_inbox_wants_cold_start(job: dict[str, Any], *, first_inbox_job: bool) -> bool:
    """Kill terminal then full boot (already_initialized=False): reliability over zero-kill hot-swap."""
    if str(job.get("cold_start") or "").strip().lower() in ("1", "true", "yes", "on"):
        return True
    cmd = str(job.get("cmd_type") or "").strip().lower()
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


def _usable_parking(cfg: Any) -> bool:
    if getattr(cfg, "no_parking_mode", False):
        return False
    login = int(getattr(cfg, "parking_login", 0) or 0)
    pw = str(getattr(cfg, "parking_password", "") or "").strip()
    srv = str(getattr(cfg, "parking_server", "") or "").strip()
    return bool(
        getattr(cfg, "parking_enabled", True)
        and getattr(cfg, "parking_on_soft_detach", True)
        and login > 0
        and pw
        and srv
    )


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
    cfg = _runner_env_storage()
    parking_allowed, parking_reason = slot_allows_parking(cfg, slot_key)
    use_parking = _usable_parking(cfg) and parking_allowed
    server_hint = str(getattr(cfg, "parking_server", "") or "").strip() if use_parking else warm_server

    try:
        sanitize_slot_for_warm_prewarm(
            terminal_path,
            server=server_hint,
            templates_root=templates_root or None,
        )
        prepare_files(
            slot_dir,
            login=int(getattr(cfg, "parking_login", 0) or 0) if use_parking else None,
            password=str(getattr(cfg, "parking_password", "") or "") if use_parking else None,
            server=server_hint,
            templates_root=None,
            kill_first=False,
            warm_mode=True,
            warm_parking_mode=use_parking,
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

    if use_parking:
        try:
            from worker.mt5_parking import login_parking_for_warm_boot, verify_parking_account_matches_cfg
        except ImportError:
            from runner.app.worker.mt5_parking import login_parking_for_warm_boot, verify_parking_account_matches_cfg

        if not login_parking_for_warm_boot(log, cfg):
            _mark_slot_unhealthy(
                slot_id,
                "warm_rebuild_parking_login_failed",
                log,
                profile_id="",
                terminal_path=terminal_path,
                extra={},
            )
            return False
        if not verify_parking_account_matches_cfg(log, cfg):
            _mark_slot_unhealthy(
                slot_id,
                "warm_rebuild_parking_verify_failed",
                log,
                profile_id="",
                terminal_path=terminal_path,
                extra={},
            )
            return False
        record_parking_state(cfg, slot_key, "logged_in", reason="warm_rebuild", terminal_path=terminal_path)
    elif parking_reason:
        record_parking_state(cfg, slot_key, "not_applied", reason=parking_reason, terminal_path=terminal_path)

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

    parking_allowed = False
    parking_reason = "parking_config_unavailable"
    if cfg is not None:
        parking_allowed, parking_reason = slot_allows_parking(cfg, slot_key)

    if cfg is not None and _usable_parking(cfg) and not parking_allowed and parking_reason not in {
        "parking_credentials_missing",
        "parking_disabled",
        "no_parking_mode",
    }:
        log.info(
            "[WARM_POOL] skip parking profile slot=%s reason=%s; preserving user-owned terminal state",
            slot_id,
            parking_reason,
        )
        record_parking_state(cfg, slot_key, "blocked", reason=parking_reason)
        return True

    if cfg is not None and not _usable_parking(cfg):
        log.info("[WARM_POOL] rebuild warm terminal slot=%s reason=no_usable_parking", slot_id)
        return _rebuild_idle_warm_terminal(slot_id, slot_key, slot_dir, env, log)

    try:
        parking_server = str(getattr(cfg, "parking_server", "") or "").strip() if parking_allowed else ""
        prepare_files(
            slot_dir,
            login=int(getattr(cfg, "parking_login", 0) or 0) if parking_allowed else None,
            password=str(getattr(cfg, "parking_password", "") or "") if parking_allowed else None,
            server=parking_server,
            kill_first=False,
            warm_mode=True,
            warm_parking_mode=parking_allowed,
            runtime_log=log,
            profile_id="",
            slot_id=slot_key,
        )
        if parking_allowed:
            record_parking_state(
                cfg,
                slot_key,
                "seeded",
                reason="post_job_warm_transition",
                terminal_path=str(Path(slot_dir).resolve() / "terminal64.exe"),
            )
        return True
    except Exception as ex:
        log.warning("[WARM_POOL] post-job warm prepare_files slot=%s err=%s", slot_id, ex)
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
            "[DISABLE_WARM_STANDBY] warm worker exiting immediately slot_id=%s disable_warm=%s no_parking=%s",
            slot_id,
            getattr(cfg0, "disable_warm_standby", False),
            getattr(cfg0, "no_parking_mode", False),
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
