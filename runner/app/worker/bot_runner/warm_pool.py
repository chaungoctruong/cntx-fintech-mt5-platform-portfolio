from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any

from ._deps import mt5, prepare_files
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
    import psutil
except Exception:  # pragma: no cover - production dependency, optional in tests
    psutil = None

def _warm_inbox_wants_cold_start(job: dict[str, Any], *, first_inbox_job: bool) -> bool:
    """Product warm inbox never cold-starts user work because that kills MT5."""
    return False


def _slot_terminal_running(terminal_path: str) -> bool:
    if psutil is None:
        return False
    try:
        target = str(Path(terminal_path).resolve()).casefold()
    except Exception:
        target = str(terminal_path or "").strip().casefold()
    if not target:
        return False
    for proc in psutil.process_iter(attrs=["name", "exe"]):
        try:
            if str(proc.info.get("name") or "").casefold() != "terminal64.exe":
                continue
            exe = str(proc.info.get("exe") or "").strip()
            if exe and exe.casefold() == target:
                return True
        except Exception:
            continue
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

    log.info(
        "[WARM_POOL] customer terminal preserved as warm slot=%s reason=post_job_zero_seed_policy",
        slot_id,
    )
    return True


def run_slot_inbox_loop(
    slot_id: str,
    slot_key: str,
    slot_dir: str,
    env,
    log,
) -> None:
    """Poll warm_inbox. After each user job, preserve the customer terminal as warm state."""
    from . import run_main

    if bool(getattr(env, "clean_slot_runtime_enabled", False)):
        log.info("[WARM_POOL] inbox loop disabled in clean-slot runtime slot_id=%s", slot_id)
        return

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
                    log.warning("[WARM_POOL] cold_start ignored under product zero-kill policy slot=%s", slot_id)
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
    if bool(getattr(cfg0, "clean_slot_runtime_enabled", False)):
        log.info("[WARM_POOL] disabled in clean-slot runtime slot_id=%s", slot_id)
        return
    if getattr(cfg0, "disable_warm_standby", False):
        log.info(
            "[DISABLE_WARM_STANDBY] warm worker exiting immediately slot_id=%s disable_warm=%s idle_template_mode=%s",
            slot_id,
            getattr(cfg0, "disable_warm_standby", False),
            getattr(cfg0, "idle_template_mode", False),
        )
        return

    terminal_path = str((Path(slot_dir).resolve() / "terminal64.exe"))
    if _slot_terminal_running(terminal_path):
        log.info("[WARM_POOL] existing customer terminal preserved slot=%s terminal=%s", slot_id, terminal_path)
    elif not _rebuild_idle_warm_terminal(slot_id, slot_key, slot_dir, env, log):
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
