from __future__ import annotations

import hashlib
import os
import multiprocessing as mp
import queue
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

try:
    import psutil
except ImportError:
    psutil = None

from runner.app.runner_live_status import _current_process_session_id, _policy_target_session_id, _session_is_allowed
from runner.app.shared.mt5_credential_state import (
    MT5_CREDENTIAL_NEEDS_REVIEW,
    detect_dirty_mt5_credential_state,
)

from ._deps import mt5
from .slot_health import _mark_slot_unhealthy


@dataclass(slots=True)
class MT5IPCHealthResult:
    status: str
    ok: bool = False
    error_code: object | None = None
    message: str = ""
    terminal_info_present: bool = False
    account_info_present: bool = False
    account_login: int = 0
    expected_login: int = 0

    def to_dict(self) -> dict[str, object]:
        return {
            "status": self.status,
            "ok": self.ok,
            "error_code": self.error_code,
            "message": self.message,
            "terminal_info_present": self.terminal_info_present,
            "account_info_present": self.account_info_present,
            "account_login": self.account_login,
            "expected_login": self.expected_login,
        }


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
    return code in {-10001, -10003, -10005} or ("ipc" in text and any(token in text for token in ("failed", "timeout")))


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


def _slot_skipupdate_token(slot_dir: str) -> str:
    try:
        normalized = str(Path(slot_dir).resolve()).lower().replace("\\", "/")
    except Exception:
        normalized = str(slot_dir or "").lower().replace("\\", "/")
    return hashlib.sha256(f"spider-windows-mt5-skipupdate:{normalized}".encode("utf-8")).hexdigest().upper()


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
    # Dirty templates can block on a password-empty Login modal; clean sanitized
    # templates can block on MT5's first-run Open an Account wizard. Both cases
    # can surface as IPC -10003/-10005. The smooth path is always worker-owned:
    # prepare the slot copy, launch the exact terminal in that worker session,
    # initialize/login with runtime credentials, then gate readiness on
    # terminal_info() and account_info().login. Never click through MT5 UI.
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


def _health_status_from_error(code: object | None, message: str) -> str:
    text = str(message or "").lower()
    if str(code) == "-10003" or "-10003" in text:
        return "IPC_10003"
    if str(code) == "-10005" or "-10005" in text:
        return "IPC_10005"
    if _is_ipc_error(code, message):
        return "IPC_FAILED"
    if "timeout" in text:
        return "TIMEOUT"
    return "INITIALIZE_FAILED"


def _mask_login_for_log(login: object) -> str:
    text = str(login or "").strip()
    if not text or text == "0":
        return ""
    if len(text) <= 4:
        return "***"
    return f"{text[:2]}***{text[-2:]}"


def _write_transient_credential_config(
    *,
    slot_dir: str,
    login: object,
    password: str,
    server: str,
) -> Path:
    """Write a temporary MT5 boot config used only by provisioning.

    Clean MT5 slots can stop at the first-run "Open an Account" wizard before
    Python IPC is ready. Launching the terminal once with this config lets MT5
    consume runtime credentials without UI automation. The caller must remove
    the file after the terminal has had time to read it.
    """

    cfg_dir = Path(slot_dir).resolve() / "config"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    path = cfg_dir / "provisioning_login.ini"
    lines = [
        "[Common]",
        f"Login={int(_coerce_login_value(login) or 0)}",
        f"Password={str(password or '').strip()}",
        f"Server={str(server or '').strip()}",
        "AutoConnect=1",
        "ProxyEnable=0",
        "ProxyType=0",
        "CertInstall=1",
        "CertConfirm=0",
        "NewsEnable=0",
        "SoundEnable=0",
        "NotificationsEnable=0",
        "EnableOpenCL=0",
        "Services=0",
        "",
        "[Charts]",
        "MaxBars=1000",
        "ChartHistory=0",
        "ChartData=0",
        "PreloadCharts=0",
        "",
        "[Experts]",
        "AllowLiveTrading=0",
        "AllowDllImport=0",
        "AllowConfirms=0",
        "ExpertsEnable=0",
        "Enabled=0",
        "",
    ]
    path.write_text("\r\n".join(lines), encoding="utf-16le")
    return path


def _cleanup_transient_credential_config(path: Path, log=None) -> None:
    try:
        if not path.exists():
            return
        sanitized = (
            "[Common]\r\n"
            "Login=0\r\n"
            "Password=\r\n"
            "Server=\r\n"
            "AutoConnect=0\r\n"
        )
        try:
            path.write_text(sanitized, encoding="utf-16le")
        except Exception:
            pass
        path.unlink(missing_ok=True)
    except Exception as exc:
        if log:
            log.warning("[MT5_PRELAUNCH] transient credential config cleanup skipped path=%s err=%s", path, exc)


def cleanup_transient_mt5_provisioning_config(terminal_path: str, log=None) -> None:
    if not terminal_path:
        return
    slot_dir = Path(terminal_path).resolve().parent
    seen: set[str] = set()
    for folder in ("config", "Config"):
        path = slot_dir / folder / "provisioning_login.ini"
        try:
            key = str(path.resolve()).lower()
        except Exception:
            key = str(path).lower()
        if key in seen:
            continue
        seen.add(key)
        _cleanup_transient_credential_config(path, log)


def prelaunch_mt5_with_runtime_credentials(
    *,
    terminal_path: str,
    login: object,
    password: str,
    server: str,
    wait_sec: float | None = None,
    cleanup_after_spawn: bool = True,
    log=None,
) -> tuple[bool, str]:
    """Worker-owned prelaunch that bypasses MT5 first-run UI without clicks.

    The password exists only in a transient config file long enough for MT5 to
    read it. The path and masked login can be logged; the secret value cannot.
    """

    tp = str(Path(terminal_path).resolve()) if terminal_path else ""
    if not tp or not Path(tp).is_file():
        return False, "terminal_missing"
    expected_login = _coerce_login_value(login) or 0
    if expected_login <= 0 or not str(password or "").strip() or not str(server or "").strip():
        return False, "missing_credentials"
    slot_dir = str(Path(tp).resolve().parent)
    clear_mql5_surface = os.getenv("MT5_PRELAUNCH_CLEAR_MQL5_RUNTIME_SURFACE", "0").strip().lower() in (
        "1",
        "true",
        "yes",
        "on",
    )
    if clear_mql5_surface:
        try:
            from runner.app.worker.mt5_surgeon import clear_slot_mql5_runtime_surface

            clear_slot_mql5_runtime_surface(slot_dir)
            if log:
                log.info("[MT5_PRELAUNCH] mql5_runtime_surface_cleared slot_dir=%s", slot_dir)
        except Exception as exc:
            if log:
                log.warning("[MT5_PRELAUNCH] mql5_runtime_surface_cleanup_failed slot_dir=%s err=%s", slot_dir, exc)
    log_cursor = _latest_terminal_log_cursor(slot_dir)
    cfg_path = _write_transient_credential_config(
        slot_dir=slot_dir,
        login=expected_login,
        password=str(password or ""),
        server=str(server or ""),
    )
    try:
        if log:
            log.info(
                "[MT5_PRELAUNCH] credential_config_spawn slot_dir=%s login=%s server=%s config=%s",
                slot_dir,
                _mask_login_for_log(expected_login),
                str(server or ""),
                cfg_path,
            )
        spawned = _spawn_mt5_subprocess(
            tp,
            slot_dir,
            str(cfg_path),
            log,
            allow_runtime_credential_config=True,
            enable_experts=False,
        )
        if not spawned:
            return False, "terminal_spawn_failed"
        wait_for_log_ready = os.getenv("MT5_PRELAUNCH_WAIT_FOR_LOG_READY", "1").strip().lower() in (
            "1",
            "true",
            "yes",
            "on",
        )
        if wait_for_log_ready:
            if log:
                log.info(
                    "[MT5_PRELAUNCH] terminal_log_ready_wait_requested login=%s server=%s",
                    _mask_login_for_log(expected_login),
                    str(server or ""),
                )
            if _wait_for_terminal_log_ready(slot_dir, log, login=expected_login, server=str(server or ""), cursor=log_cursor):
                return True, "terminal_prelaunched_with_runtime_credentials_log_ready"
            if os.getenv("MT5_PRELAUNCH_REQUIRE_LOG_READY", "1").strip().lower() in ("1", "true", "yes", "on"):
                return False, "terminal_log_ready_timeout"
        delay = wait_sec
        if delay is None:
            try:
                delay = float(os.getenv("MT5_PROVISION_PRELAUNCH_WAIT_SEC", "8") or 8)
            except Exception:
                delay = 8.0
        time.sleep(max(0.0, min(float(delay or 0.0), 20.0)))
        return True, "terminal_prelaunched_with_runtime_credentials"
    finally:
        if cleanup_after_spawn:
            _cleanup_transient_credential_config(cfg_path, log)


def _check_mt5_ipc_health_inprocess(
    *,
    terminal_path: str,
    login: object,
    password: str,
    server: str,
    timeout_sec: float = 60.0,
    max_retries: int = 1,
    log=None,
) -> MT5IPCHealthResult:
    """Bounded credential-first MT5 IPC/account healthcheck.

    This helper intentionally does not place orders and does not log password
    values. It is used by provisioning gates to decide whether a runtime slot
    can be marked IPC_READY.
    """
    expected_login = _coerce_login_value(login) or 0
    if not mt5:
        return MT5IPCHealthResult(status="MT5_PACKAGE_MISSING", expected_login=expected_login, message="MetaTrader5 package missing")
    tp = str(Path(terminal_path).resolve()) if terminal_path else ""
    if not tp or not Path(tp).is_file():
        return MT5IPCHealthResult(status="TERMINAL_MISSING", expected_login=expected_login, message="terminal64.exe missing")
    if expected_login <= 0 or not str(password or "").strip() or not str(server or "").strip():
        return MT5IPCHealthResult(status="MISSING_CREDENTIALS", expected_login=expected_login, message="missing login/password/server")

    attempts = max(1, int(max_retries or 0) + 1)
    timeout_ms = max(1000, int(max(1.0, float(timeout_sec or 60.0)) * 1000))
    last = MT5IPCHealthResult(status="INITIALIZE_FAILED", expected_login=expected_login)
    for attempt in range(1, attempts + 1):
        try:
            mt5.shutdown()
        except Exception:
            pass
        if log:
            log.info(
                "[IPC_HEALTH] attempt_start attempt=%s/%s terminal_path=%s login=%s server=%s",
                attempt,
                attempts,
                tp,
                _mask_login_for_log(expected_login),
                str(server or ""),
            )
        try:
            ok = bool(
                mt5.initialize(
                    path=tp,
                    login=int(expected_login),
                    password=str(password or ""),
                    server=str(server or ""),
                    timeout=timeout_ms,
                    portable=True,
                )
            )
        except Exception as exc:
            last = MT5IPCHealthResult(
                status="INITIALIZE_EXCEPTION",
                expected_login=expected_login,
                message=str(exc),
            )
            if log:
                log.warning("[IPC_HEALTH] initialize_exception attempt=%s err=%s", attempt, exc)
            continue

        if not ok:
            code, message = _mt5_last_error()
            last = MT5IPCHealthResult(
                status=_health_status_from_error(code, message),
                expected_login=expected_login,
                error_code=code,
                message=message,
            )
            if log:
                log.warning(
                    "[IPC_HEALTH] initialize_failed attempt=%s status=%s error_code=%s message=%s",
                    attempt,
                    last.status,
                    code,
                    message,
                )
            continue

        try:
            terminal_info = mt5.terminal_info()
        except Exception:
            terminal_info = None
        try:
            account_info = mt5.account_info()
        except Exception:
            account_info = None
        terminal_present = terminal_info is not None
        account_present = account_info is not None
        actual_login = int(getattr(account_info, "login", 0) or 0) if account_info is not None else 0
        if not terminal_present:
            last = MT5IPCHealthResult(
                status="TERMINAL_INFO_NONE",
                expected_login=expected_login,
                terminal_info_present=False,
                account_info_present=account_present,
                account_login=actual_login,
                message="terminal_info returned None",
            )
        elif not account_present:
            last = MT5IPCHealthResult(
                status="ACCOUNT_INFO_NONE",
                expected_login=expected_login,
                terminal_info_present=True,
                account_info_present=False,
                message="account_info returned None",
            )
        elif actual_login != expected_login:
            last = MT5IPCHealthResult(
                status="WRONG_ACCOUNT",
                expected_login=expected_login,
                terminal_info_present=True,
                account_info_present=True,
                account_login=actual_login,
                message="account_info.login mismatch",
            )
        else:
            last = MT5IPCHealthResult(
                status="PASS",
                ok=True,
                expected_login=expected_login,
                terminal_info_present=True,
                account_info_present=True,
                account_login=actual_login,
            )
        if log:
            log.info(
                "[IPC_HEALTH] attempt_end attempt=%s status=%s terminal_info=%s account_info=%s account_match=%s",
                attempt,
                last.status,
                terminal_present,
                account_present,
                actual_login == expected_login,
            )
        if last.ok:
            break
        time.sleep(min(2.0, 0.5 * attempt))
    try:
        mt5.shutdown()
    except Exception:
        pass
    return last


def _ipc_health_subprocess_entry(result_queue, kwargs: dict[str, object]) -> None:
    try:
        result = _check_mt5_ipc_health_inprocess(**kwargs, log=None)
    except Exception as exc:
        result = MT5IPCHealthResult(status="IPC_HEALTH_EXCEPTION", message=str(exc))
    try:
        result_queue.put(result.to_dict())
    except Exception:
        pass


def _check_mt5_ipc_health_subprocess(
    *,
    terminal_path: str,
    login: object,
    password: str,
    server: str,
    timeout_sec: float,
    max_retries: int,
    log=None,
) -> MT5IPCHealthResult:
    expected_login = _coerce_login_value(login) or 0
    hard_timeout_sec = max(5.0, min(float(timeout_sec or 60.0) + 5.0, 70.0))
    ctx = mp.get_context("spawn")
    result_queue = ctx.Queue(maxsize=1)
    kwargs = {
        "terminal_path": terminal_path,
        "login": login,
        "password": password,
        "server": server,
        "timeout_sec": timeout_sec,
        "max_retries": max_retries,
    }
    proc = ctx.Process(target=_ipc_health_subprocess_entry, args=(result_queue, kwargs))
    proc.daemon = True
    proc.start()
    proc.join(hard_timeout_sec)
    if proc.is_alive():
        if log:
            log.warning(
                "[IPC_HEALTH] hard_timeout terminal_path=%s timeout_sec=%s pid=%s",
                terminal_path,
                hard_timeout_sec,
                proc.pid,
            )
        proc.terminate()
        proc.join(5.0)
        return MT5IPCHealthResult(
            status="IPC_HEALTH_TIMEOUT",
            expected_login=expected_login,
            message=f"healthcheck exceeded hard timeout {hard_timeout_sec:.1f}s",
        )
    try:
        payload = result_queue.get_nowait()
    except queue.Empty:
        payload = {}
    except Exception:
        payload = {}
    if not isinstance(payload, dict) or not payload:
        return MT5IPCHealthResult(
            status="IPC_HEALTH_NO_RESULT",
            expected_login=expected_login,
            message=f"healthcheck subprocess exited code {proc.exitcode}",
        )
    try:
        return MT5IPCHealthResult(**payload)
    except Exception as exc:
        return MT5IPCHealthResult(
            status="IPC_HEALTH_BAD_RESULT",
            expected_login=expected_login,
            message=str(exc),
        )


def check_mt5_ipc_health(
    *,
    terminal_path: str,
    login: object,
    password: str,
    server: str,
    timeout_sec: float = 60.0,
    max_retries: int = 1,
    log=None,
) -> MT5IPCHealthResult:
    use_subprocess = os.getenv("MT5_IPC_HEALTH_SUBPROCESS", "1").strip().lower() in (
        "1",
        "true",
        "yes",
        "on",
    )
    if use_subprocess:
        return _check_mt5_ipc_health_subprocess(
            terminal_path=terminal_path,
            login=login,
            password=password,
            server=server,
            timeout_sec=timeout_sec,
            max_retries=max_retries,
            log=log,
        )
    return _check_mt5_ipc_health_inprocess(
        terminal_path=terminal_path,
        login=login,
        password=password,
        server=server,
        timeout_sec=timeout_sec,
        max_retries=max_retries,
        log=log,
    )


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
    *,
    login: object | None = None,
    password: str = "",
    server: str = "",
    allow_runtime_credential_config: bool = False,
    enable_experts: bool | None = None,
) -> bool:
    cfg = str(Path(config_path).resolve())
    tp = str(Path(terminal_path).resolve())
    if not Path(tp).is_file():
        log.error("[MT5_INIT] terminal64.exe missing: %s", tp)
        return False
    credential_state = detect_dirty_mt5_credential_state(config_path or slot_dir)
    runtime_credential_config = Path(cfg).name.lower() == "provisioning_login.ini"
    if credential_state.is_dirty and not (allow_runtime_credential_config and runtime_credential_config):
        log.error(
            "[MT5_INIT] blocked path-only terminal spawn reason=mt5_dirty_credential_state status=%s detail=%s source=%s login=%s accounts_dat=%s servers_dat=%s",
            credential_state.status,
            credential_state.reason,
            credential_state.source_path,
            credential_state.login_masked or "",
            credential_state.accounts_dat_count,
            credential_state.servers_dat_count,
        )
        try:
            slot_name = Path(slot_dir).resolve().name
            if slot_name.lower().startswith("slot_"):
                _mark_slot_unhealthy(
                    slot_name,
                    "mt5_dirty_credential_state",
                    log,
                    terminal_path=tp,
                    extra={
                        "credential_state": credential_state.status,
                        "credential_state_reason": credential_state.reason,
                    },
                )
        except Exception:
            pass
        return False
    if credential_state.is_dirty and allow_runtime_credential_config and runtime_credential_config:
        log.info(
            "[MT5_INIT] allowing transient runtime credential config spawn source=%s status=%s login=%s",
            credential_state.source_path,
            credential_state.status,
            credential_state.login_masked or "",
        )
    if credential_state.status == MT5_CREDENTIAL_NEEDS_REVIEW:
        log.warning(
            "[MT5_INIT] path-only terminal spawn credential_state_needs_review detail=%s source=%s accounts_dat=%s servers_dat=%s",
            credential_state.reason,
            credential_state.source_path,
            credential_state.accounts_dat_count,
            credential_state.servers_dat_count,
        )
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
    direct_login = _coerce_login_value(login)
    direct_password = str(password or "").strip()
    direct_server = str(server or "").strip()
    cmd = [tp, f"/skipupdate:{_slot_skipupdate_token(slot_dir)}", "/portable", f"/config:{cfg}"]
    if direct_login is not None:
        cmd.append(f"/login:{direct_login}")
    if direct_password:
        cmd.append(f"/password:{direct_password}")
    if direct_server:
        cmd.append(f"/server:{direct_server}")
    cmd.append("/nobanner")
    if enable_experts is None:
        enable_experts = os.getenv("MT5_SPAWN_ENABLE_EXPERTS", "0").strip().lower() in (
            "1",
            "true",
            "yes",
            "on",
        )
    if enable_experts:
        cmd.insert(-1, "/enable_experts")
    try:
        flags = 0
        startupinfo = None
        if os.name == "nt":
            startupinfo = subprocess.STARTUPINFO()
            startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
            startupinfo.wShowWindow = 2  # SW_SHOWMINIMIZED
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
            startupinfo=startupinfo,
        )
        log_cmd = ["***redacted-password***" if part.lower().startswith("/password:") else part for part in cmd]
        log.info("[MT5_INIT] subprocess spawned cmd=%s cwd=%s", " ".join(log_cmd), slot_dir)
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

    require_log_ready = os.getenv("MT5_REQUIRE_TERMINAL_LOG_READY", "1").strip().lower() in (
        "1",
        "true",
        "yes",
        "on",
    )
    retry_spawn_needed = False
    for attempt in range(max_retries + 1):
        _shutdown_mt5(log)
        if attempt > 0:
            time.sleep(min(2.0 + float(attempt), 8.0))

        should_spawn = spawn_terminal and (
            (attempt == 0 and not skip_subprocess)
            or (
                attempt > 0
                and (spawn_on_retry or kill_terminal_on_retry or retry_spawn_needed)
                and not skip_subprocess
            )
        )
        log_cursor = _latest_terminal_log_cursor(slot_dir) if should_spawn else (None, 0)
        if should_spawn:
            spawned = _spawn_mt5_subprocess(
                terminal_path,
                slot_dir,
                config_path,
                log,
                login=login,
                password=password,
                server=server,
            )
            if spawned:
                if log_ready_login and log_ready_server:
                    log.info(
                        "[MT5_INIT] terminal_log_ready_wait_requested login=%s server=%s",
                        str(log_ready_login),
                        str(log_ready_server),
                    )
                    terminal_log_ready = _wait_for_terminal_log_ready(
                        slot_dir,
                        log,
                        login=log_ready_login,
                        server=log_ready_server,
                        cursor=log_cursor,
                    )
                    if not terminal_log_ready and require_log_ready:
                        log.warning(
                            "[MT5_INIT] terminal_log_ready_required_failed slot_dir=%s attempt=%s/%s",
                            slot_dir,
                            attempt + 1,
                            max_retries + 1,
                        )
                        if attempt < max_retries:
                            if cleanup_on_ipc_retry or kill_terminal_on_retry:
                                _cleanup_mt5_retry_state(slot_dir, log)
                                retry_spawn_needed = bool(spawn_terminal and not skip_subprocess)
                            continue
                        return False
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
                status = _health_status_from_error(code, message)
                if status in {"IPC_10003", "IPC_10005", "IPC_FAILED"}:
                    log.warning(
                        "[IPC_1003_RECOVERY_BEGIN] slot_dir=%s terminal_path=%s attempt=%s/%s status=%s last_code=%s last_error=%s",
                        slot_dir,
                        terminal_path,
                        attempt + 1,
                        max_retries + 1,
                        status,
                        code,
                        message,
                    )
                _cleanup_mt5_retry_state(slot_dir, log)
                retry_spawn_needed = bool(spawn_terminal and not skip_subprocess)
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
        if retry_needs_cleanup and _health_status_from_error(code, message) in {"IPC_10003", "IPC_10005", "IPC_FAILED"}:
            log.error(
                "[IPC_1003_RECOVERY_FAILED] slot_dir=%s terminal_path=%s attempts=%s last_code=%s last_error=%s",
                slot_dir,
                terminal_path,
                max_retries + 1,
                code,
                message,
            )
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
