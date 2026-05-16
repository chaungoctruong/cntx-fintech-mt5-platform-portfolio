"""MANDATORY: Read repository-root AGENTS.md before editing architecture, worker bootstrap flow, slot logic, or execution behavior."""

from __future__ import annotations

import argparse
import json
import os
import sys
import threading
import time
from pathlib import Path

_app = Path(__file__).resolve().parents[1]
if str(_app) not in sys.path:
    sys.path.insert(0, str(_app))
_repo_root = Path(__file__).resolve().parents[3]
if str(_repo_root) not in sys.path:
    sys.path.insert(0, str(_repo_root))

try:
    from shared.config import load_env, ensure_required_env, RunnerEnv
    from shared.event_contract import normalize_slot_id as _normalize_slot_id
    from shared.logger import (
        attach_handlers_to_named_loggers,
        build_job_logger,
        cleanup_job_logger,
        detach_named_logger_handlers,
        get_slot_logger,
    )
    from shared.terminal_ipc_lock import slot_terminal_ipc_lock
    from worker.bot_runner import _make_error_event, _push_event, run_bot, run_warm_loop
except Exception:
    from runner.app.shared.config import load_env, ensure_required_env, RunnerEnv
    from runner.app.shared.event_contract import normalize_slot_id as _normalize_slot_id
    from runner.app.shared.logger import (
        attach_handlers_to_named_loggers,
        build_job_logger,
        cleanup_job_logger,
        detach_named_logger_handlers,
        get_slot_logger,
    )
    from runner.app.shared.terminal_ipc_lock import slot_terminal_ipc_lock
    from runner.app.worker.bot_runner import _make_error_event, _push_event, run_bot, run_warm_loop

try:
    from runner.runtime_launcher.snapshot_store import peek_snapshot_metadata
except Exception:
    _snapshot_store_path = Path(__file__).resolve().parents[2] / "runtime_launcher" / "snapshot_store.py"
    _snapshot_spec = None
    if _snapshot_store_path.is_file():
        import importlib.util

        _snapshot_spec = importlib.util.spec_from_file_location(
            "runner.runtime_launcher.snapshot_store",
            str(_snapshot_store_path),
        )
    if _snapshot_spec is None or _snapshot_spec.loader is None:
        raise
    _snapshot_module = importlib.util.module_from_spec(_snapshot_spec)
    _snapshot_spec.loader.exec_module(_snapshot_module)
    peek_snapshot_metadata = _snapshot_module.peek_snapshot_metadata

try:
    from worker.bot_runner.active_job_owner import (
        active_job_pid_matches_current_process,
        preserve_launcher_pid_on_foreign_update,
    )
except Exception:
    from runner.app.worker.bot_runner.active_job_owner import (
        active_job_pid_matches_current_process,
        preserve_launcher_pid_on_foreign_update,
    )


def _read_job(path: Path) -> dict:
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)
    return data if isinstance(data, dict) else {}


def _release_active_job_if_our_pid(profile_id: str, slot_id: str, env: RunnerEnv, log) -> None:
    """Remove active_jobs record only if this process owns it (pid match). Production-safe."""
    my_pid = os.getpid()
    path = env.active_jobs_dir().resolve() / f"{profile_id}.json"
    if not path.exists():
        log.info(
            "[RUNTIME] phase=ownership_release result=skip reason=no_file profile_id=%s slot_id=%s pid=%s",
            profile_id,
            slot_id,
            my_pid,
        )
        return
    try:
        data = _read_job(path)
        recorded_token = str(data.get("runtime_owner_token") or "").strip()
        my_token = str(os.getenv("RUNNER_RUNTIME_OWNER_TOKEN") or "").strip()
        if recorded_token and recorded_token != my_token:
            log.info(
                "[RUNTIME] phase=ownership_release result=skip reason=owner_token_mismatch profile_id=%s slot_id=%s my_pid=%s",
                profile_id,
                slot_id,
                my_pid,
            )
            return
        recorded_generation = str(data.get("runtime_generation") or "").strip()
        my_generation = str(os.getenv("RUNNER_RUNTIME_GENERATION") or "").strip()
        if recorded_generation and recorded_generation != my_generation:
            log.warning(
                "[RUNTIME] phase=ownership_release result=skip reason=runtime_generation_mismatch profile_id=%s slot_id=%s my_pid=%s",
                profile_id,
                slot_id,
                my_pid,
            )
            return
        rec = data.get("pid")
        if not active_job_pid_matches_current_process(data, my_pid=my_pid):
            log.warning(
                "[RUNTIME] phase=ownership_release result=skip reason=foreign_owner profile_id=%s slot_id=%s my_pid=%s recorded_pid=%s",
                profile_id,
                slot_id,
                my_pid,
                rec,
            )
            return
        runtime_state = str(data.get("runtime_state") or "").strip().lower()
        if runtime_state.startswith("fatal_"):
            log.warning(
                "[RUNTIME] phase=ownership_release result=skip reason=fatal_runtime_state profile_id=%s slot_id=%s pid=%s runtime_state=%s",
                profile_id,
                slot_id,
                my_pid,
                runtime_state,
            )
            return
    except Exception as e:
        log.debug("ownership_release read check profile_id=%s err=%s", profile_id, e)
    try:
        path.unlink(missing_ok=True)
        log.info(
            "[RUNTIME] phase=ownership_release result=success profile_id=%s slot_id=%s pid=%s",
            profile_id,
            slot_id,
            my_pid,
        )
    except Exception as e:
        log.warning(
            "[RUNTIME] phase=ownership_release result=fail profile_id=%s slot_id=%s pid=%s err=%s",
            profile_id,
            slot_id,
            my_pid,
            e,
        )



def _acquire_active_job_ownership_if_eligible(profile_id: str, slot_id: str, env: RunnerEnv, log, cmd_type: str) -> None:
    my_pid = os.getpid()
    path = env.active_jobs_dir().resolve() / f"{profile_id}.json"
    if not path.exists():
        return
    try:
        data = _read_job(path)
    except Exception as e:
        log.debug("ownership_acquire read check profile_id=%s err=%s", profile_id, e)
        return
    rec = data.get("pid")
    try:
        rec_int = int(rec) if rec is not None else 0
    except Exception:
        rec_int = 0
    recorded_token = str(data.get("runtime_owner_token") or "").strip()
    my_token = str(os.getenv("RUNNER_RUNTIME_OWNER_TOKEN") or "").strip()
    if recorded_token and recorded_token != my_token:
        log.debug(
            "[RUNTIME] phase=ownership_acquire result=skip reason=owner_token_mismatch profile_id=%s slot_id=%s pid=%s",
            profile_id,
            slot_id,
            my_pid,
        )
        return
    recorded_generation = str(data.get("runtime_generation") or "").strip()
    my_generation = str(os.getenv("RUNNER_RUNTIME_GENERATION") or "").strip()
    if recorded_generation and recorded_generation != my_generation:
        log.debug(
            "[RUNTIME] phase=ownership_acquire result=skip reason=runtime_generation_mismatch profile_id=%s slot_id=%s pid=%s",
            profile_id,
            slot_id,
            my_pid,
        )
        return
    if rec_int > 0 and not active_job_pid_matches_current_process(data, my_pid=my_pid):
        return
    foreign_owner = bool(rec_int > 0 and rec_int != my_pid)
    if my_token and not recorded_token:
        data["runtime_owner_token"] = my_token
    if my_generation and not data.get("runtime_generation"):
        data["runtime_generation"] = my_generation
    if foreign_owner:
        preserve_launcher_pid_on_foreign_update(
            data,
            my_pid=my_pid,
            recorded_pid=rec_int,
            foreign_owner=True,
        )
    else:
        data["pid"] = my_pid
        data["worker_pid"] = my_pid
        data["launcher_pid"] = my_pid
    data["slot_id"] = slot_id
    data["spawn_pending"] = False
    data["runtime_state"] = "bootstrapping"
    if cmd_type and not str(data.get("cmd_type") or "").strip():
        data["cmd_type"] = cmd_type
    data.setdefault("started_at", time.time())
    tmp = path.with_suffix(path.suffix + ".tmp")
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
        os.replace(str(tmp), str(path))
        log.debug(
            "[RUNTIME] phase=ownership_acquire result=success profile_id=%s slot_id=%s pid=%s recorded_pid=%s",
            profile_id,
            slot_id,
            my_pid,
            rec,
        )
    except Exception as e:
        log.debug("ownership_acquire write failed profile_id=%s err=%s", profile_id, e)
        try:
            tmp.unlink(missing_ok=True)
        except Exception:
            pass



def _runtime_phase(
    log,
    phase: str,
    profile_id: str,
    slot_id: str,
    cmd_type: str,
    deployment_id: str | None,
    t0: float,
    result: str = "ok",
    reason: str = "",
) -> None:
    dep = (str(deployment_id or "").strip())[:48]
    ms = int((time.monotonic() - t0) * 1000)
    if reason:
        log.info(
            "[RUNTIME] phase=%s result=%s reason=%s profile_id=%s slot_id=%s pid=%s cmd_type=%s deployment_id=%s elapsed_ms=%s",
            phase,
            result,
            reason,
            profile_id,
            slot_id,
            os.getpid(),
            cmd_type,
            dep,
            ms,
        )
    else:
        log.info(
            "[RUNTIME] phase=%s result=%s profile_id=%s slot_id=%s pid=%s cmd_type=%s deployment_id=%s elapsed_ms=%s",
            phase,
            result,
            profile_id,
            slot_id,
            os.getpid(),
            cmd_type,
            dep,
            ms,
        )


def _job_requests_attached_terminal(job: dict[str, object] | None) -> bool:
    payload = dict(job or {})
    return bool(payload.get("attach_existing_terminal") or payload.get("already_initialized"))


def main() -> None:
    load_env()
    ensure_required_env()

    env = RunnerEnv()
    target_python = str(getattr(env, "worker_python", "") or "").strip()
    if target_python:
        try:
            current_python = str(Path(sys.executable).resolve())
            resolved_target = str(Path(target_python).resolve())
        except Exception:
            current_python = str(sys.executable)
            resolved_target = target_python
        if (
            resolved_target
            and current_python.lower() != resolved_target.lower()
            and os.getenv("RUNNER_WORKER_PYTHON_REEXECED") != "1"
            and Path(resolved_target).is_file()
        ):
            child_env = os.environ.copy()
            child_env["RUNNER_WORKER_PYTHON_REEXECED"] = "1"
            os.execve(resolved_target, [resolved_target, *sys.argv], child_env)
    env.logs_dir.mkdir(parents=True, exist_ok=True)
    env.slots_logs_dir().mkdir(parents=True, exist_ok=True)

    ap = argparse.ArgumentParser()
    ap.add_argument("--warm", action="store_true", help="Warm mode: MT5 init only, wait for job in warm_inbox")
    ap.add_argument("slot_id", nargs="?", help="Slot id e.g. slot_01")
    ap.add_argument("profile_id", nargs="?", help="Profile id (cold mode)")
    args = ap.parse_args()

    slot_id = _normalize_slot_id(args.slot_id)

    if args.warm:
        if not slot_id:
            sys.stderr.write("Usage: worker.bootstrap --warm <slot_id>\n")
            sys.exit(2)

        log = get_slot_logger(slot_id, env.logs_dir)
        log.info("[Slot-%s] WARM worker starting", slot_id)

        try:
            base_mt5 = (env.mt5_instances_dir or "").strip()
            if not base_mt5:
                base_mt5 = str(Path(__file__).resolve().parents[2] / "engineer" / "slots")
            terminal_path = str((Path(base_mt5).resolve() / slot_id / "terminal64.exe").resolve())
            with slot_terminal_ipc_lock(
                env,
                slot_id,
                terminal_path=terminal_path,
                timeout_sec=float(getattr(env, "slot_terminal_lock_timeout_sec", 15.0) or 15.0),
                stale_sec=float(getattr(env, "slot_terminal_lock_stale_sec", 300.0) or 300.0),
            ) as lock_path:
                log.info("[RUNTIME] phase=slot_terminal_lock_acquired slot_id=%s lock_path=%s", slot_id, lock_path)
                run_warm_loop(slot_id, env, log)
        except Exception as e:
            log.exception("WARM worker exit: %s", e)
            sys.exit(1)
        return

    profile_id = str(args.profile_id or "").strip()
    if not slot_id or not profile_id:
        sys.stderr.write("Usage: worker.bootstrap <slot_id> <profile_id> or --warm <slot_id>\n")
        sys.exit(2)

    t0 = time.monotonic()
    slot_log = get_slot_logger(slot_id, env.logs_dir)
    log = slot_log
    job_log = None
    attached_loggers: dict[str, list[object]] = {}
    cmd_type_preview = ""
    deployment_id_preview: str | None = None
    deadline_sec = float(os.getenv("WORKER_STARTUP_DEADLINE_SEC", "0") or 0)
    startup_watchdog_cancel: threading.Event | None = None

    job_snapshot: dict = {}
    job_path = env.active_jobs_dir().resolve() / f"{profile_id}.json"
    slot_lock_context = None
    if not job_path.exists():
        sys.stderr.write("Job file not found: %s\n" % job_path)
        sys.exit(2)

    exit_code = 0
    try:
        _runtime_phase(
            log, "bootstrap_start", profile_id, slot_id, "", None, t0, result="ok"
        )
        try:
            job_snapshot = _read_job(job_path)
        except Exception as e:
            _runtime_phase(
                log, "load_job_file", profile_id, slot_id, "", None, t0, result="fail", reason=str(e)
            )
            sys.stderr.write("Failed to read job file %s: %s\n" % (job_path, e))
            sys.exit(1)

        cmd_type_preview = str(job_snapshot.get("cmd_type") or "").strip().lower()
        deployment_id_preview = job_snapshot.get("deployment_id")
        if isinstance(deployment_id_preview, str):
            deployment_id_preview = deployment_id_preview[:48]

        snapshot_preview = None
        try:
            snapshot_preview = peek_snapshot_metadata(job_snapshot)
        except Exception as e:
            slot_log.debug(
                "[SNAPSHOT] preview lookup failed profile_id=%s slot_id=%s err=%s",
                profile_id,
                slot_id,
                e,
            )
        if snapshot_preview:
            job_snapshot["_snapshot_restore"] = snapshot_preview
            slot_log.info(
                "[SNAPSHOT] restore_candidate profile_id=%s slot_id=%s deployment_id=%s strategy_id=%s saved_at=%s reason=%s",
                profile_id,
                slot_id,
                snapshot_preview.get("deployment_id") or "",
                snapshot_preview.get("strategy_id") or "",
                snapshot_preview.get("saved_at_iso") or "",
                snapshot_preview.get("reason") or "",
            )
        else:
            job_snapshot["_snapshot_restore"] = {"available": False}

        account_login_preview = str(job_snapshot.get("account_login") or job_snapshot.get("login") or "").strip()
        strategy_id_preview = str(job_snapshot.get("strategy_id") or job_snapshot.get("bot_code") or "").strip()
        try:
            job_log = build_job_logger(
                slot_log,
                logs_dir=env.logs_dir,
                account_login=account_login_preview,
                profile_id=profile_id,
                slot_id=slot_id,
                cmd_type=cmd_type_preview,
                strategy_id=strategy_id_preview,
                component="worker",
            )
            attached_loggers = attach_handlers_to_named_loggers(
                job_log,
                "worker.bot_runner.events",
                "runner.app.worker.bot_runner.events",
                "engine_loader",
                "runner.app.engine_loader",
                "Surgeon",
            )
            log = job_log
        except Exception as e:
            slot_log.warning(
                "[RUNTIME] job logger setup failed profile_id=%s slot_id=%s err=%s",
                profile_id,
                slot_id,
                e,
            )
            log = slot_log
            attached_loggers = {}

        _runtime_phase(
            log,
            "load_job_file",
            profile_id,
            slot_id,
            cmd_type_preview,
            deployment_id_preview,
            t0,
            result="ok",
        )

        job_snapshot["slot_id"] = slot_id
        if "profile_id" not in job_snapshot or not str(job_snapshot.get("profile_id") or "").strip():
            job_snapshot["profile_id"] = profile_id

        _runtime_phase(
            log,
            "validate_job_payload",
            profile_id,
            slot_id,
            cmd_type_preview,
            deployment_id_preview,
            t0,
            result="ok",
        )
        _acquire_active_job_ownership_if_eligible(profile_id, slot_id, env, log, cmd_type_preview)

        log.info(
            "[Slot-%s] Worker starting profile_id=%s cmd_type=%s pid=%s",
            slot_id,
            profile_id,
            cmd_type_preview,
            os.getpid(),
        )

        if deadline_sec > 0:
            startup_watchdog_cancel = threading.Event()

            def _startup_watchdog() -> None:
                time.sleep(deadline_sec)
                if startup_watchdog_cancel is not None and startup_watchdog_cancel.is_set():
                    return
                log.error(
                    "[RUNTIME] phase=startup_watchdog_timeout result=fail profile_id=%s slot_id=%s pid=%s deadline_sec=%s",
                    profile_id,
                    slot_id,
                    os.getpid(),
                    int(deadline_sec),
                )
                try:
                    _push_event(
                        _make_error_event(
                            job_snapshot,
                            "startup_watchdog_timeout",
                            f"broker_connected_and_lifecycle_emit not reached within {int(deadline_sec)}s",
                        )
                    )
                except Exception as e:
                    log.warning("[RUNTIME] watchdog emit error failed: %s", e)
                _release_active_job_if_our_pid(profile_id, slot_id, env, log)
                os._exit(124)

            threading.Thread(target=_startup_watchdog, daemon=True).start()

        terminal_path_for_lock = str(job_snapshot.get("terminal_path") or "").strip()
        try:
            slot_lock_context = slot_terminal_ipc_lock(
                env,
                slot_id,
                terminal_path=terminal_path_for_lock,
                timeout_sec=float(getattr(env, "slot_terminal_lock_timeout_sec", 15.0) or 15.0),
                stale_sec=float(getattr(env, "slot_terminal_lock_stale_sec", 300.0) or 300.0),
            )
            slot_lock_path = slot_lock_context.__enter__()
            log.info(
                "[RUNTIME] phase=slot_terminal_lock_acquired profile_id=%s slot_id=%s pid=%s lock_path=%s",
                profile_id,
                slot_id,
                os.getpid(),
                slot_lock_path,
            )
        except TimeoutError as exc:
            reason = str(exc) or "slot_terminal_lock_timeout"
            log.error(
                "[RUNTIME] phase=slot_terminal_lock_timeout result=fail profile_id=%s slot_id=%s pid=%s reason=%s",
                profile_id,
                slot_id,
                os.getpid(),
                reason,
            )
            _push_event(_make_error_event(job_snapshot, "slot_terminal_lock_timeout", reason))
            raise SystemExit(75)

        rb = run_bot(
            job_snapshot,
            log,
            already_initialized=_job_requests_attached_terminal(job_snapshot),
            startup_watchdog_cancel=startup_watchdog_cancel,
        )
        if rb == "worker_recycle":
            log.warning("[RUNTIME] worker recycle requested profile_id=%s slot_id=%s pid=%s", profile_id, slot_id, os.getpid())
            raise SystemExit(86)
        if rb == "warm_loop":
            try:
                from worker.bot_runner import run_slot_inbox_loop
            except ImportError:
                from runner.app.worker.bot_runner import run_slot_inbox_loop

            sk = slot_id if str(slot_id).strip().startswith("slot_") else "slot_%s" % str(slot_id).zfill(2)
            base_mt5 = (env.mt5_instances_dir or "").strip()
            if not base_mt5:
                base_mt5 = str(Path(__file__).resolve().parents[2] / "engineer" / "slots")
            sp = Path(base_mt5).resolve() / sk
            sd = str(sp)
            try:
                detach_named_logger_handlers(attached_loggers)
            except Exception:
                pass
            attached_loggers = {}
            cleanup_job_logger(job_log)
            job_log = None
            log = slot_log
            slot_log.info("[RUNTIME] soft_detach -> warm inbox loop slot_id=%s", slot_id)
            run_slot_inbox_loop(slot_id, sk, sd, env, slot_log)
        _runtime_phase(
            log,
            "worker_exit",
            profile_id,
            slot_id,
            cmd_type_preview,
            deployment_id_preview,
            t0,
            result="ok",
        )
    except SystemExit as e:
        exit_code = int(e.code) if isinstance(e.code, int) else 1
        _runtime_phase(
            log,
            "worker_exit",
            profile_id,
            slot_id,
            cmd_type_preview,
            deployment_id_preview,
            t0,
            result="system_exit",
            reason=str(exit_code),
        )
        raise
    except Exception as e:
        exit_code = 1
        log.exception("[RUNTIME] worker uncaught_exception profile_id=%s slot_id=%s pid=%s err=%s", profile_id, slot_id, os.getpid(), e)
        try:
            _push_event(_make_error_event(job_snapshot or {"profile_id": profile_id, "slot_id": slot_id, "cmd_type": cmd_type_preview}, "bootstrap_uncaught_exception", str(e)))
        except Exception:
            pass
        _runtime_phase(
            log,
            "worker_exit",
            profile_id,
            slot_id,
            cmd_type_preview,
            deployment_id_preview,
            t0,
            result="fail",
            reason="uncaught_exception",
        )
        sys.exit(1)
    finally:
        _release_active_job_if_our_pid(profile_id, slot_id, env, log)
        if slot_lock_context is not None:
            try:
                slot_lock_context.__exit__(None, None, None)
                log.info(
                    "[RUNTIME] phase=slot_terminal_lock_released profile_id=%s slot_id=%s pid=%s",
                    profile_id,
                    slot_id,
                    os.getpid(),
                )
            except Exception:
                pass
        try:
            detach_named_logger_handlers(attached_loggers)
        except Exception:
            pass
        cleanup_job_logger(job_log)
        slot_log.info("[Slot-%s] Worker finished profile_id=%s pid=%s exit=%s", slot_id, profile_id, os.getpid(), exit_code)

    if exit_code:
        sys.exit(exit_code)


if __name__ == "__main__":
    main()


