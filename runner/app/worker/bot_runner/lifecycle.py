from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path
from typing import Any, Callable

from ._deps import mt5
from .env_helpers import _runner_env_storage
from .events import _push_event
from .heartbeat import _heartbeat_extra_from_job, _heartbeat_loop
from .slot_health import _mark_slot_unhealthy


def _truthy(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return False
    return str(value).strip().lower() in {"1", "true", "yes", "on", "y"}


def _emit_ready_or_prepared(
    job: dict[str, Any],
    profile_id: str,
    slot_id: str,
    terminal_path: str,
    prepare_only: bool,
    log: Any | None = None,
) -> None:
    event_name = "account_prepared" if prepare_only else "bot_ready"
    if log is not None:
        log.info(
            "[RUNTIME] phase=emit_%s_begin cmd_id=%s profile_id=%s slot_id=%s pid=%s",
            event_name,
            job.get("cmd_id"),
            profile_id,
            slot_id,
            os.getpid(),
        )
    command_payload = job.get("payload") if isinstance(job.get("payload"), dict) else {}
    login_reservation_id = (
        job.get("login_reservation_id")
        or job.get("reservation_id")
        or command_payload.get("login_reservation_id")
        or command_payload.get("reservation_id")
        or command_payload.get("binding_id")
        or ""
    )
    try:
        from shared.terminal_process import terminal_pids_for_path
    except Exception:
        try:
            from runner.app.shared.terminal_process import terminal_pids_for_path
        except Exception:
            terminal_pids_for_path = None
    terminal_pid = 0
    if terminal_pids_for_path is not None and terminal_path:
        try:
            pids = terminal_pids_for_path(terminal_path)
            terminal_pid = int(pids[0]) if pids else 0
        except Exception:
            terminal_pid = 0
    payload = {
        "event": event_name,
        "event_type": event_name,
        "cmd_id": job.get("cmd_id"),
        "command_id": job.get("cmd_id"),
        "cmd_type": "prepare_account" if prepare_only else str(job.get("cmd_type") or "start_bot"),
        "requested_cmd_type": job.get("requested_cmd_type") or job.get("_incoming_cmd_type") or job.get("cmd_type"),
        "created_at": job.get("created_at"),
        "profile_id": profile_id,
        "account_id": job.get("account_id") or profile_id,
        "deployment_id": job.get("deployment_id"),
        "node_id": job.get("node_id") or os.getenv("NODE_ID", ""),
        "runner_id": job.get("runner_id") or job.get("node_id") or os.getenv("NODE_ID", ""),
        "telegram_id": job.get("telegram_id"),
        "slot_id": slot_id,
        "terminal_path": terminal_path,
        "terminal_pid": terminal_pid,
        "account_login": job.get("account_login") or job.get("login"),
        "account_server": job.get("account_server") or job.get("server"),
        "login_reservation_id": login_reservation_id,
        "reservation_id": login_reservation_id,
        "binding_id": job.get("binding_id") or command_payload.get("binding_id") or "",
        "login_slot_ttl_sec": job.get("login_slot_ttl_sec") or command_payload.get("login_slot_ttl_sec") or "",
        "status": "prepared" if prepare_only else "ready",
    }
    try:
        _push_event(payload)
    except Exception:
        if log is not None:
            log.exception(
                "%s event publish failed",
                event_name,
                extra={
                    "phase": "emit_lifecycle_event",
                    "reason": "event_publish_failed",
                    "event_name": event_name,
                    "cmd_id": job.get("cmd_id"),
                    "profile_id": profile_id,
                    "slot_id": slot_id,
                    "terminal_path": terminal_path,
                    "hint": "backend HTTP unreachable or schema rejected; bot may run but UI will not show ready status",
                },
            )
        raise
    if log is not None:
        log.info(
            "[RUNTIME] phase=emit_%s_dispatched cmd_id=%s profile_id=%s slot_id=%s pid=%s",
            event_name,
            job.get("cmd_id"),
            profile_id,
            slot_id,
            os.getpid(),
        )


def _read_json_file(path: Path) -> dict[str, Any]:
    with open(path, "r", encoding="utf-8") as fp:
        data = json.load(fp)
    return data if isinstance(data, dict) else {}


def _read_detach_signal(profile_id: str) -> dict[str, Any]:
    env = _runner_env_storage()
    sig = env.detach_signals_dir().resolve() / ("%s.json" % profile_id)
    if not sig.is_file():
        return {}
    try:
        return _read_json_file(sig)
    except Exception:
        return {}


def _write_detach_ack_file(
    profile_id: str,
    slot_id: str,
    ok: bool,
    reason: str = "",
    *,
    terminal_killed: bool = False,
    slot_release_mode: str = "",
    command_meta: dict[str, Any] | None = None,
    message: str = "",
) -> None:
    env = _runner_env_storage()
    ack = env.detach_ack_dir().resolve() / ("%s.json" % profile_id)
    tmp = ack.with_suffix(".json.tmp")
    mode = slot_release_mode.strip().lower() or ("free" if terminal_killed else "warm")
    meta = dict(command_meta or {})
    payload = {
        "profile_id": profile_id,
        "slot_id": slot_id,
        "pid": os.getpid(),
        "ts": time.time(),
        "node_id": os.getenv("NODE_ID", ""),
        "ok": ok,
        "reason": reason,
        "message": message,
        "terminal_killed": bool(terminal_killed),
        "slot_release_mode": mode,
        "cmd_id": meta.get("cmd_id"),
        "cmd_type": meta.get("cmd_type"),
        "requested_cmd_type": meta.get("requested_cmd_type") or meta.get("_incoming_cmd_type") or meta.get("cmd_type"),
        "deployment_id": meta.get("deployment_id"),
        "telegram_id": meta.get("telegram_id"),
        "created_at": meta.get("created_at"),
        "terminal_path": meta.get("terminal_path"),
    }
    with open(tmp, "w", encoding="utf-8") as fp:
        json.dump(payload, fp, ensure_ascii=False)
    os.replace(str(tmp), str(ack))


def _perform_soft_detach_cleanup(
    job: dict[str, Any],
    log,
    terminal_path: str,
    slot_dir: str,
    profile_id: str,
    slot_id: str,
) -> bool:
    cfg = _runner_env_storage()
    slot_is_always_on = False
    slot_checker = getattr(cfg, "slot_is_always_on", None)
    if callable(slot_checker):
        try:
            slot_is_always_on = bool(slot_checker(slot_id))
        except Exception:
            slot_is_always_on = False
    signal_meta = _read_detach_signal(profile_id)
    command_meta = dict(job or {})
    command_meta.update({k: v for k, v in signal_meta.items() if v not in (None, "")})
    requested_cmd_type = str(
        command_meta.get("requested_cmd_type")
        or command_meta.get("_incoming_cmd_type")
        or command_meta.get("cmd_type")
        or "soft_detach"
    ).strip().lower()
    signal_kill_on_stop = _truthy(command_meta.get("kill_terminal_on_stop"))
    signal_kill_on_detach = _truthy(command_meta.get("kill_terminal_on_detach"))
    kill_on_stop = bool(getattr(cfg, "kill_terminal_on_stop", False)) or signal_kill_on_stop
    kill_on_detach = bool(getattr(cfg, "kill_terminal_on_detach", False)) or signal_kill_on_detach
    if requested_cmd_type == "stop_bot":
        log.info(
            "[STOP_BOT] detach_cleanup_policy profile_id=%s slot_id=%s kill_on_stop=%s kill_on_detach=%s slot_is_always_on=%s signal_kill_on_stop=%s",
            profile_id,
            slot_id,
            kill_on_stop,
            kill_on_detach,
            slot_is_always_on,
            signal_kill_on_stop,
        )

    keep_mt5_for_stop_bot = (
        requested_cmd_type == "stop_bot"
        and not kill_on_stop
        and not kill_on_detach
    )
    kill_mt5_for_stop_bot = (
        requested_cmd_type == "stop_bot"
        and kill_on_stop
        and not slot_is_always_on
    )
    use_kill = (
        requested_cmd_type == "disconnect_account"
        or kill_on_detach
    )

    def _cleanup_signal_file() -> None:
        try:
            env = _runner_env_storage()
            sig = env.detach_signals_dir().resolve() / ("%s.json" % profile_id)
            sig.unlink(missing_ok=True)
        except Exception:
            pass

    def _fail_detach(reason: str, message: str = "") -> bool:
        _mark_slot_unhealthy(
            slot_id,
            "detach_cleanup_failed",
            log,
            profile_id=profile_id,
            terminal_path=terminal_path,
            extra={"reason": reason},
        )
        try:
            _write_detach_ack_file(
                profile_id,
                slot_id,
                ok=False,
                reason=reason,
                command_meta=command_meta,
                message=message,
            )
        finally:
            _cleanup_signal_file()
        return False

    if keep_mt5_for_stop_bot:
        try:
            from worker.mt5_idle_cleanup import disable_algo_trading_if_enabled
        except ImportError:
            from runner.app.worker.mt5_idle_cleanup import disable_algo_trading_if_enabled
        try:
            disable_algo_trading_if_enabled(terminal_path, log, cfg)
        except Exception as e:
            log.debug("[STOP_BOT] keep-terminal disable_algo skipped profile_id=%s err=%s", profile_id, e)
        if mt5:
            try:
                mt5.shutdown()
                log.info("[STOP_BOT] mt5.shutdown detached worker IPC slot_id=%s", slot_id)
            except Exception as e:
                log.debug("[STOP_BOT] mt5.shutdown err=%s", e)
        try:
            _write_detach_ack_file(
                profile_id,
                slot_id,
                ok=True,
                reason="",
                terminal_killed=False,
                slot_release_mode="terminal_only",
                command_meta=command_meta,
                message="bot_worker_stopped_mt5_kept",
            )
        finally:
            _cleanup_signal_file()
        return True

    if kill_mt5_for_stop_bot:
        try:
            from shared.execution_artifacts import clear_slot_execution_artifacts
            from shared.terminal_process import assert_no_terminal_for_path, kill_exact_terminal_path
        except Exception:
            from runner.app.shared.execution_artifacts import clear_slot_execution_artifacts
            from runner.app.shared.terminal_process import assert_no_terminal_for_path, kill_exact_terminal_path

        started = time.time()
        if mt5:
            try:
                mt5.shutdown()
                log.info("[STOP_BOT] mt5.shutdown detached worker IPC slot_id=%s", slot_id)
            except Exception as e:
                log.debug("[STOP_BOT] mt5.shutdown err=%s", e)
        log.info(
            "[SLOT_TERMINAL_KILL_BEGIN] runner_id=%s slot_id=%s account_id=%s deployment_id=%s command_id=%s trace_id=%s terminal_path=%s reason=stop_bot",
            os.getenv("RUNNER_ID", os.getenv("NODE_ID", "")),
            slot_id,
            command_meta.get("account_id") or command_meta.get("profile_id") or profile_id,
            command_meta.get("deployment_id"),
            command_meta.get("cmd_id"),
            command_meta.get("trace_id"),
            terminal_path,
        )
        killed_pids = kill_exact_terminal_path(terminal_path)
        terminal_gone = assert_no_terminal_for_path(terminal_path)
        try:
            clear_slot_execution_artifacts(cfg, slot_id)
            log.info(
                "[SLOT_ARTIFACT_CLEANUP_DONE] runner_id=%s slot_id=%s account_id=%s deployment_id=%s command_id=%s trace_id=%s terminal_path=%s reason=stop_bot",
                os.getenv("RUNNER_ID", os.getenv("NODE_ID", "")),
                slot_id,
                command_meta.get("account_id") or command_meta.get("profile_id") or profile_id,
                command_meta.get("deployment_id"),
                command_meta.get("cmd_id"),
                command_meta.get("trace_id"),
                terminal_path,
            )
        except Exception as e:
            log.debug("[SLOT_ARTIFACT_CLEANUP] execution artifacts clear failed slot=%s err=%s", slot_id, e)
        try:
            _clear_warm_registry_file(cfg, _slot_key_from_id(slot_id), log)
        except Exception:
            pass
        duration_ms = int((time.time() - started) * 1000)
        log.info(
            "[SLOT_TERMINAL_KILL_DONE] runner_id=%s slot_id=%s account_id=%s deployment_id=%s command_id=%s trace_id=%s terminal_path=%s killed_pids=%s terminal_gone=%s duration_ms=%s reason=stop_bot",
            os.getenv("RUNNER_ID", os.getenv("NODE_ID", "")),
            slot_id,
            command_meta.get("account_id") or command_meta.get("profile_id") or profile_id,
            command_meta.get("deployment_id"),
            command_meta.get("cmd_id"),
            command_meta.get("trace_id"),
            terminal_path,
            killed_pids,
            terminal_gone,
            duration_ms,
        )
        if not terminal_gone:
            log.error(
                "[SLOT_TERMINAL_KILL_FAILED] runner_id=%s slot_id=%s account_id=%s deployment_id=%s command_id=%s trace_id=%s terminal_path=%s reason=stop_bot",
                os.getenv("RUNNER_ID", os.getenv("NODE_ID", "")),
                slot_id,
                command_meta.get("account_id") or command_meta.get("profile_id") or profile_id,
                command_meta.get("deployment_id"),
                command_meta.get("cmd_id"),
                command_meta.get("trace_id"),
                terminal_path,
            )
            return _fail_detach("slot_terminal_kill_failed", "terminal still running after exact-path kill")
        try:
            _write_detach_ack_file(
                profile_id,
                slot_id,
                ok=True,
                reason="",
                terminal_killed=True,
                slot_release_mode="free",
                command_meta=command_meta,
                message="bot_worker_stopped_mt5_killed",
            )
        finally:
            _cleanup_signal_file()
        return True

    if use_kill:
        try:
            from worker.mt5_idle_cleanup import idle_session_end_cleanup
        except ImportError:
            from runner.app.worker.mt5_idle_cleanup import idle_session_end_cleanup
        log.info(
            "[TERMINAL_PRESERVE_CLEANUP] [DETACH] cmd_id=%s cmd_type=%s profile_id=%s slot_id=%s terminal=%s requested_kill_path=1",
            command_meta.get("cmd_id"),
            requested_cmd_type,
            profile_id,
            slot_id,
            terminal_path,
        )
        try:
            idle_session_end_cleanup(
                log,
                cfg,
                terminal_path,
                slot_dir,
                profile_id,
                slot_id,
                reason=requested_cmd_type or "soft_detach",
            )
        except Exception as e:
            log.exception("[DETACH] terminal cleanup failed profile_id=%s err=%s", profile_id, e)
            return _fail_detach("detach_cleanup_failed", str(e))
    else:
        try:
            from worker.mt5_idle_cleanup import transition_terminal_to_idle_standby
        except ImportError:
            from runner.app.worker.mt5_idle_cleanup import transition_terminal_to_idle_standby
        idle_cleanup_ok = transition_terminal_to_idle_standby(
            log,
            cfg,
            terminal_path,
            slot_dir,
            profile_id,
            slot_id,
        )
        if not idle_cleanup_ok:
            return _fail_detach("idle_cleanup_failed")
        try:
            sk = _slot_key_from_id(slot_id)
            _write_warm_registry_file(cfg, sk, log)
        except Exception:
            pass

    try:
        _write_detach_ack_file(
            profile_id,
            slot_id,
            ok=True,
            reason="",
            terminal_killed=False,
            slot_release_mode="warm",
            command_meta=command_meta,
        )
    finally:
        _cleanup_signal_file()
    return True


def _detach_signal_watcher(
    profile_id: str,
    stop_hb: threading.Event,
    detach_requested: threading.Event,
    log,
) -> None:
    try:
        env = _runner_env_storage()
        path = env.detach_signals_dir().resolve() / ("%s.json" % profile_id)
    except Exception as e:
        log.debug("[DETACH] watcher env fail %s", e)
        return
    while not stop_hb.is_set():
        try:
            if path.exists():
                detach_requested.set()
                stop_hb.set()
                log.info("[DETACH] signal received profile_id=%s", profile_id)
                return
        except Exception:
            pass
        time.sleep(0.25)


def _hold_prepared_session(
    job: dict[str, Any],
    profile_id: str,
    slot_id: str,
    log,
    detach_requested: threading.Event | None = None,
    start_loader: Callable[[], dict[str, Any] | None] | None = None,
) -> dict[str, Any] | str:
    cfg = _runner_env_storage()
    ttl_sec = float(getattr(cfg, "prepared_session_ttl_sec", 300.0) or 300.0)
    hb_sec = float(getattr(cfg, "heartbeat_sec", 10.0) or 10.0)

    if ttl_sec <= 0:
        return "expired"

    log.info(
        "[PREPARED] hold begin cmd_id=%s profile_id=%s slot_id=%s ttl_sec=%s",
        job.get("cmd_id"),
        profile_id,
        slot_id,
        ttl_sec,
    )

    stop_hb = threading.Event()
    hb_thread = threading.Thread(
        target=_heartbeat_loop,
        args=(
            slot_id,
            profile_id,
            stop_hb,
            hb_sec,
            _heartbeat_extra_from_job(
                job,
                cmd_type="prepare_account",
                prepared=True,
            ),
        ),
        daemon=True,
    )
    hb_thread.start()

    try:
        deadline = time.monotonic() + ttl_sec
        terminal_path = str(job.get("terminal_path") or "").strip()
        while time.monotonic() < deadline:
            if detach_requested is not None and detach_requested.is_set():
                log.info("[PREPARED] interrupted by detach cmd_id=%s profile_id=%s", job.get("cmd_id"), profile_id)
                return "detach"
            if start_loader is not None:
                start_job = start_loader()
                if isinstance(start_job, dict) and start_job:
                    return start_job
            if terminal_path:
                try:
                    try:
                        from shared.terminal_process import terminal_pids_for_path
                    except Exception:
                        from runner.app.shared.terminal_process import terminal_pids_for_path
                    if not terminal_pids_for_path(terminal_path):
                        log.warning("[PREPARED] terminal process lost profile_id=%s slot_id=%s", profile_id, slot_id)
                        break
                    time.sleep(0.5)
                    continue
                except Exception:
                    pass
            try:
                info = mt5.terminal_info() if mt5 else None
                if not info or not getattr(info, "connected", False):
                    log.warning("[PREPARED] broker connection lost profile_id=%s slot_id=%s", profile_id, slot_id)
                    break
            except Exception:
                break
            time.sleep(0.5)
    finally:
        stop_hb.set()
        if hb_thread.is_alive():
            hb_thread.join(timeout=1.0)

    if detach_requested is not None and detach_requested.is_set():
        return "detach"
    return "expired"


def _slot_key_from_id(slot_id: str) -> str:
    s = str(slot_id or "").strip()
    if s.startswith("slot_"):
        return s
    if s.isdigit():
        return f"slot_{int(s):02d}"
    return s or "slot_01"


def _write_warm_registry_file(env, slot_key: str, log) -> None:
    try:
        import json as _json
        import time as _time

        env.warm_registry_dir().mkdir(parents=True, exist_ok=True)
        fp = env.warm_registry_dir().resolve() / f"{slot_key}.json"
        fp.write_text(
            _json.dumps({"pid": os.getpid(), "slot_id": slot_key, "ts": _time.time()}, indent=2),
            encoding="utf-8",
        )
        log.info("[WARM_REGISTRY] wrote slot=%s pid=%s", slot_key, os.getpid())
    except Exception as e:
        log.debug("[WARM_REGISTRY] write failed slot=%s err=%s", slot_key, e)


def _clear_warm_registry_file(env, slot_key: str, log) -> None:
    try:
        (env.warm_registry_dir().resolve() / f"{slot_key}.json").unlink(missing_ok=True)
    except Exception as e:
        log.debug("[WARM_REGISTRY] clear failed slot=%s err=%s", slot_key, e)

