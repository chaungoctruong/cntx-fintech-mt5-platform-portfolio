from __future__ import annotations

import os
import subprocess
import time
from pathlib import Path

try:
    import psutil
except ImportError:
    psutil = None

from runner.app.runner_live_status import _current_process_session_id, _policy_target_session_id, _session_is_allowed

from ._deps import mt5
from .slot_health import _mark_slot_unhealthy


def _mt5_last_error() -> tuple[object | None, str]:
    if not mt5:
        return None, ""
    try:
        err = mt5.last_error()
    except Exception:
        return None, ""
    if err in (None, "", ()):
        return None, ""
    if isinstance(err, (tuple, list)):
        code = err[0] if err else None
        message = str(err[1] if len(err) > 1 else code or "")
        return code, message
    return err, str(err)


def _is_ipc_error(code: object | None, message: str) -> bool:
    text = str(message or "").strip().lower()
    return code in {-10001, -10005} or ("ipc" in text and any(token in text for token in ("failed", "timeout")))


def _terminal_running(terminal_path: str) -> bool:
    if not terminal_path or not psutil:
        return False
    target = str(Path(terminal_path).resolve()).lower()
    for proc in psutil.process_iter(attrs=["exe"]):
        try:
            exe = str(proc.info.get("exe") or "").lower()
            if exe and exe == target:
                return True
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
    return False


def _coerce_login_value(login: object | None) -> int | None:
    if login in (None, "", 0, "0"):
        return None
    try:
        value = int(login)
    except (TypeError, ValueError):
        return None
    return value if value > 0 else None


def _mt5_initialize_call(
    tp: str,
    *,
    timeout_ms: int,
    login: object | None = None,
    password: str = "",
    server: str = "",
    log=None,
) -> bool:
    direct_login = _coerce_login_value(login)
    direct_password = str(password or "").strip()
    direct_server = str(server or "").strip()

    attempts: list[dict[str, object]] = []
    direct_kwargs: dict[str, object] = {"path": tp, "portable": True, "timeout": timeout_ms}
    if direct_login is not None:
        direct_kwargs["login"] = direct_login
    if direct_password:
        direct_kwargs["password"] = direct_password
    if direct_server:
        direct_kwargs["server"] = direct_server
    attempts.append(dict(direct_kwargs))
    has_direct_credentials = (
        direct_login is not None or bool(direct_password) or bool(direct_server)
    )
    allow_no_timeout_fallback = os.getenv("MT5_INIT_ALLOW_NO_TIMEOUT_FALLBACK", "0").strip().lower() in (
        "1",
        "true",
        "yes",
        "on",
    )
    if allow_no_timeout_fallback:
        direct_no_timeout = dict(direct_kwargs)
        direct_no_timeout.pop("timeout", None)
        if direct_no_timeout != direct_kwargs:
            attempts.append(direct_no_timeout)
    # Path-only fallback is intentionally disabled when credentials are present.
    # If a slot terminal is stuck on a modal Login dialog (common when warm pool
    # left the previous account in a bad state), path-only mt5.initialize() will
    # attach silently and time out 60s on the IPC handshake, masking the real
    # auth failure. A direct-credentials attempt either succeeds, returns
    # AUTHORIZATION_FAILED quickly, or surfaces the real IPC error so the
    # caller can decide to recycle the slot terminal explicitly.
    if not has_direct_credentials:
        fallback_kwargs = {"path": tp, "portable": True, "timeout": timeout_ms}
        if fallback_kwargs != direct_kwargs:
            attempts.append(dict(fallback_kwargs))
        if allow_no_timeout_fallback:
            attempts.append({"path": tp, "portable": True})
    elif allow_no_timeout_fallback and log:
        log.info(
            "[MT5_INIT] path_only fallback skipped because credentials are present "
            "(login=%s server=%s)",
            "yes" if direct_login is not None else "no",
            direct_server or "",
        )

    for index, kwargs in enumerate(attempts, start=1):
        has_login = "login" in kwargs
        has_password = "password" in kwargs
        has_server = "server" in kwargs
        has_timeout = "timeout" in kwargs
        mode = "direct_credentials" if has_login or has_password or has_server else "path_only"
        if not has_timeout:
            mode = f"{mode}_no_timeout"
        t0 = time.monotonic()
        if log:
            log.info(
                "[MT5_INIT] initialize_attempt_start index=%s mode=%s has_login=%s has_password=%s server=%s timeout_ms=%s",
                index,
                mode,
                has_login,
                has_password,
                str(kwargs.get("server") or ""),
                kwargs.get("timeout", ""),
            )
        try:
            ok = bool(mt5.initialize(**kwargs))
            elapsed_ms = int((time.monotonic() - t0) * 1000)
            if log:
                code, message = _mt5_last_error()
                log.info(
                    "[MT5_INIT] initialize_attempt_end index=%s mode=%s ok=%s elapsed_ms=%s last_error=%s:%s",
                    index,
                    mode,
                    ok,
                    elapsed_ms,
                    code,
                    message,
                )
            if ok:
                return True
        except TypeError as exc:
            if log:
                log.info(
                    "[MT5_INIT] initialize_attempt_type_error index=%s mode=%s elapsed_ms=%s err=%s",
                    index,
                    mode,
                    int((time.monotonic() - t0) * 1000),
                    exc,
                )
            continue
        except Exception as exc:
            if log:
                log.warning(
                    "[MT5_INIT] initialize_attempt_exception index=%s mode=%s elapsed_ms=%s err=%s",
                    index,
                    mode,
                    int((time.monotonic() - t0) * 1000),
                    exc,
                )
            raise
    return False


def _safe_mt5_init(
    terminal_path: str,
    timeout_sec: float,
    log,
    *,
    login: object | None = None,
    password: str = "",
    server: str = "",
) -> bool:
    if not mt5:
        log.error("[MT5_INIT] MetaTrader5 Python package missing - pip install MetaTrader5 (same arch as terminal64.exe)")
        return False

    tp = str(Path(terminal_path).resolve())
    if not Path(tp).is_file():
        log.error("[MT5_INIT] terminal64.exe not found: %s", tp)
        return False

    deadline = time.monotonic() + timeout_sec
    init_poll_sec = float(os.getenv("MT5_INIT_POLL_SEC", "0.5"))
    single_call_timeout_sec = max(
        init_poll_sec,
        float(os.getenv("MT5_INIT_SINGLE_CALL_TIMEOUT_SEC", str(min(max(timeout_sec, 3.0), 10.0)))),
    )
    single_call_timeout_ms = max(1000, int(single_call_timeout_sec * 1000))
    ipc_abort_after = max(1, int(os.getenv("MT5_INIT_IPC_ABORT_AFTER", "3") or 3))
    terminal_missing_abort_sec = max(1.0, float(os.getenv("MT5_INIT_TERMINAL_MISSING_ABORT_SEC", "3.0") or 3.0))
    consecutive_ipc_failures = 0
    started_at = time.monotonic()
    direct_login = _coerce_login_value(login)
    direct_init = direct_login is not None or bool(str(password or "").strip()) or bool(str(server or "").strip())
    terminal_already_running = _terminal_running(tp)

    log.info(
        "[MT5_INIT] Waiting timeout=%ss path=%s (resolved) direct_init=%s",
        timeout_sec,
        tp,
        direct_init,
    )
    default_initial_delay = "0.0" if terminal_already_running else "0.5"
    initial_delay_sec = max(0.0, float(os.getenv("MT5_INIT_INITIAL_DELAY_SEC", default_initial_delay) or 0.0))
    if initial_delay_sec > 0.0:
        time.sleep(initial_delay_sec)

    while time.monotonic() < deadline:
        try:
            if _mt5_initialize_call(
                tp,
                timeout_ms=single_call_timeout_ms,
                login=direct_login,
                password=password,
                server=server,
                log=log,
            ):
                return True
        except Exception as exc:
            log.debug("Temporary MT5 initialize failure: %s", exc)

        code, message = _mt5_last_error()
        if _is_ipc_error(code, message):
            consecutive_ipc_failures += 1
            if consecutive_ipc_failures >= ipc_abort_after:
                log.warning(
                    "[MT5_INIT] early abort repeated IPC failure path=%s failures=%s last_error=%s:%s terminal_running=%s",
                    tp,
                    consecutive_ipc_failures,
                    code,
                    message,
                    _terminal_running(tp),
                )
                return False
        else:
            consecutive_ipc_failures = 0

        if not _terminal_running(tp) and (time.monotonic() - started_at) >= terminal_missing_abort_sec and code is not None:
            log.warning(
                "[MT5_INIT] early abort terminal not running path=%s last_error=%s:%s",
                tp,
                code,
                message,
            )
            return False

        time.sleep(init_poll_sec)

    err = mt5.last_error() if mt5 else None
    log.error("MT5 initialize timeout=%ss last_error=%s", timeout_sec, err)
    return False


def _mt5_init_error_code():
    code, _ = _mt5_last_error()
    return code


def _shutdown_mt5(log=None) -> None:
    try:
        if mt5:
            mt5.shutdown()
            if log:
                log.debug("mt5.shutdown() done")
    except Exception as exc:
        if log:
            log.debug("mt5.shutdown() ignored: %s", exc)


def _mt5_spawn_allowed(slot_dir: str) -> tuple[bool, int | None, int | None, str]:
    roots: list[Path] = []
    try:
        roots.append(Path(slot_dir).resolve().parent)
    except Exception:
        roots = []
    current_session_id = _current_process_session_id()
    target_session_id = _policy_target_session_id(roots or None)
    if current_session_id is None or int(current_session_id) <= 0:
        return False, current_session_id, target_session_id, "interactive_session_required_for_mt5_spawn"
    if target_session_id is not None and not _session_is_allowed(current_session_id, target_session_id):
        return False, current_session_id, target_session_id, "mt5_spawn_session_mismatch"
    return True, current_session_id, target_session_id, ""


def _spawn_mt5_subprocess(
    terminal_path: str,
    slot_dir: str,
    config_path: str,
    log,
) -> bool:
    cfg = str(Path(config_path).resolve())
    tp = str(Path(terminal_path).resolve())
    if not Path(tp).is_file():
        log.error("[MT5_INIT] terminal64.exe missing: %s", tp)
        return False
    spawn_allowed, current_session_id, target_session_id, reason = _mt5_spawn_allowed(slot_dir)
    if not spawn_allowed:
        log.error(
            "[MT5_INIT] blocked terminal spawn path=%s slot_dir=%s reason=%s current_session_id=%s target_session_id=%s",
            tp,
            slot_dir,
            reason,
            current_session_id,
            target_session_id,
        )
        return False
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
    except Exception as exc:
        log.exception("[MT5_INIT] subprocess Popen failed (will still try mt5.initialize): %s", exc)
        return False


def _latest_terminal_log_cursor(slot_dir: str) -> tuple[Path | None, int]:
    logs_dir = Path(slot_dir).resolve() / "logs"
    if not logs_dir.is_dir():
        return None, 0
    logs = sorted(logs_dir.glob("*.log"), key=lambda item: item.stat().st_mtime if item.exists() else 0)
    if not logs:
        return None, 0
    latest = logs[-1]
    try:
        return latest, latest.stat().st_size
    except OSError:
        return latest, 0


def _read_terminal_log_since(slot_dir: str, cursor: tuple[Path | None, int]) -> str:
    cursor_path, cursor_size = cursor
    path = cursor_path
    if path is None or not path.exists():
        path, cursor_size = _latest_terminal_log_cursor(slot_dir)
    if path is None or not path.exists():
        return ""
    try:
        with path.open("rb") as handle:
            handle.seek(max(0, int(cursor_size or 0)))
            raw = handle.read()
        for encoding in ("utf-16le", "utf-8-sig", "utf-8"):
            try:
                text = raw.decode(encoding, errors="ignore")
                if "Network" in text or "Terminal" in text or "Compiler" in text:
                    return text
            except Exception:
                continue
        return raw.decode("utf-8", errors="ignore")
    except OSError:
        return ""


def _wait_for_terminal_log_ready(
    slot_dir: str,
    log,
    *,
    login: object | None,
    server: str,
    cursor: tuple[Path | None, int],
) -> bool:
    if not login or not server:
        return False
    login_text = str(login)
    server_text = str(server)
    timeout_sec = float(os.getenv("MT5_LOG_READY_TIMEOUT_SEC", "90"))
    settle_sec = float(os.getenv("MT5_LOG_READY_SETTLE_SEC", "1.0"))
    deadline = time.monotonic() + max(1.0, timeout_sec)
    while time.monotonic() < deadline:
        chunk = _read_terminal_log_since(slot_dir, cursor)
        auth_ok = (
            f"'{login_text}': authorized on {server_text}" in chunk
            or f"'{login_text}': authorized on" in chunk
        )
        sync_ok = f"'{login_text}': terminal synchronized" in chunk
        compile_started = chunk.rfind("full recompilation has been started")
        compile_finished = chunk.rfind("full recompilation has been finished")
        compile_ok = compile_started < 0 or compile_finished > compile_started
        if auth_ok and sync_ok and compile_ok:
            if settle_sec > 0:
                time.sleep(min(settle_sec, 5.0))
            log.info(
                "[MT5_INIT] terminal_log_ready login=%s server=%s compile_ok=%s sync_ok=%s",
                login_text,
                server_text,
                compile_ok,
                sync_ok,
            )
            return True
        time.sleep(0.5)
    log.warning(
        "[MT5_INIT] terminal_log_ready_timeout login=%s server=%s timeout_sec=%s",
        login_text,
        server_text,
        timeout_sec,
    )
    return False


def _cleanup_mt5_retry_state(slot_dir: str, log) -> None:
    _shutdown_mt5(log)
    try:
        from ._deps import kill_existing_terminal
    except Exception:
        from runner.app.worker.bot_runner._deps import kill_existing_terminal
    try:
        from runner.app.worker.mt5_surgeon import cleanup_mt5_runtime_state, cleanup_stale_mt5_ipc_artifacts
    except Exception:
        cleanup_mt5_runtime_state = None
        cleanup_stale_mt5_ipc_artifacts = None

    try:
        kill_existing_terminal(slot_dir)
    except Exception as exc:
        log.warning("[MT5_INIT] retry cleanup failed slot_dir=%s err=%s", slot_dir, exc)
    if cleanup_mt5_runtime_state is not None:
        try:
            cleanup_mt5_runtime_state(slot_dir)
        except Exception as exc:
            log.debug("[MT5_INIT] runtime-state cleanup failed slot_dir=%s err=%s", slot_dir, exc)
    if cleanup_stale_mt5_ipc_artifacts is not None:
        try:
            cleanup_stale_mt5_ipc_artifacts(slot_dir)
        except Exception as exc:
            log.debug("[MT5_INIT] stale artifact cleanup failed slot_dir=%s err=%s", slot_dir, exc)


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
    cleanup_on_ipc_retry: bool = True,
    spawn_terminal: bool = True,
    login: object | None = None,
    password: str = "",
    server: str = "",
    log_ready_login: object | None = None,
    log_ready_server: str = "",
) -> bool:
    skip_subprocess = os.getenv("MT5_SKIP_SUBPROCESS_SPAWN", "0").strip().lower() in (
        "1",
        "true",
        "yes",
        "on",
    )
    spawn_on_retry = os.getenv("MT5_SPAWN_ON_RETRY", "0").strip().lower() in (
        "1",
        "true",
        "yes",
        "on",
    )
    if skip_subprocess:
        log.info("[MT5_INIT] MT5_SKIP_SUBPROCESS_SPAWN=1 - only mt5.initialize (no Popen)")

    for attempt in range(max_retries + 1):
        _shutdown_mt5(log)
        if attempt > 0:
            time.sleep(min(2.0 + float(attempt), 8.0))

        should_spawn = spawn_terminal and (
            (attempt == 0 and not skip_subprocess)
            or (attempt > 0 and (spawn_on_retry or kill_terminal_on_retry) and not skip_subprocess)
        )
        log_cursor = _latest_terminal_log_cursor(slot_dir) if should_spawn else (None, 0)
        if should_spawn:
            spawned = _spawn_mt5_subprocess(terminal_path, slot_dir, config_path, log)
            if spawned:
                if log_ready_login and log_ready_server:
                    log.info(
                        "[MT5_INIT] terminal_log_ready_wait_requested login=%s server=%s",
                        str(log_ready_login),
                        str(log_ready_server),
                    )
                    _wait_for_terminal_log_ready(
                        slot_dir,
                        log,
                        login=log_ready_login,
                        server=log_ready_server,
                        cursor=log_cursor,
                    )
                else:
                    time.sleep(boot_wait_sec)

        if _safe_mt5_init(
            terminal_path,
            timeout_sec,
            log,
            login=login,
            password=password,
            server=server,
        ):
            return True

        code, message = _mt5_last_error()
        retry_needs_cleanup = bool(kill_terminal_on_retry or (cleanup_on_ipc_retry and _is_ipc_error(code, message)))
        if attempt < max_retries:
            if retry_needs_cleanup:
                _cleanup_mt5_retry_state(slot_dir, log)
                time.sleep(min(2.0 + float(attempt), 6.0))
            log.warning(
                "MT5 init retry attempt=%s/%s slot_dir=%s last_code=%s last_error=%s cleanup_retry=%s",
                attempt + 1,
                max_retries + 1,
                slot_dir,
                code,
                message,
                retry_needs_cleanup,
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
