from __future__ import annotations

import hashlib
import os
import multiprocessing as mp
import queue
import subprocess
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

try:
    import psutil
except ImportError:
    psutil = None

from runner.app.runner_live_status import _current_process_session_id, _policy_target_session_id, _session_is_allowed
from runner.app.shared.mt5_credential_state import (
    MT5_CREDENTIAL_DIRTY_RUNTIME_AUTOLOGIN_CREDENTIALS,
    MT5_CREDENTIAL_NEEDS_REVIEW,
    detect_dirty_mt5_credential_state,
)
from ._deps import mt5
from .slot_health import _mark_slot_unhealthy


_MT5_INITIALIZE_HARD_TIMEOUT = False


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


# FIX D [IPC_10003]: enumerate every terminal64.exe whose resolved exe path matches
# the slot terminal. If two or more are alive simultaneously (Popen on retry while
# the previous instance has not exited cleanly), MT5 Python IPC pipe lookup becomes
# ambiguous and surfaces as -10003. Caller uses this to keep only the newest one.
def _list_slot_terminal_processes(terminal_path: str):
    if not terminal_path or not psutil:
        return []
    target = str(Path(terminal_path).resolve()).lower()
    procs = []
    for proc in psutil.process_iter(attrs=["pid", "exe", "create_time", "cmdline"]):
        try:
            exe = str(proc.info.get("exe") or "").lower()
            if not exe or exe != target:
                continue
            procs.append(proc)
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
    return procs


def _slot_terminal_owner_score(proc) -> int:
    """Score how likely a terminal process was launched by the runner."""
    try:
        cmdline = proc.info.get("cmdline") or []
    except Exception:
        cmdline = []
    text = " ".join(str(part) for part in cmdline).lower()
    score = 0
    if "/portable" in text:
        score += 1
    if "/config:" in text:
        score += 2
    if "/login:" in text:
        score += 4
    if "/password:" in text:
        score += 4
    if "/server:" in text:
        score += 4
    if "/nobanner" in text:
        score += 1
    return score


def _enforce_single_slot_terminal(terminal_path: str, log) -> int:
    """Kill duplicate terminal64.exe at the same slot path.

    Returns the number of duplicate instances killed. Prefer the runner-owned
    terminal, identified by /portable + /config + credential CLI flags. A manual
    double-click from the same slot path opens the same terminal64.exe without
    those flags and can otherwise steal focus/IPC from the real runner instance.
    If multiple runner-owned processes exist, keep the newest runner-owned one.
    """
    if not psutil:
        return 0
    procs = _list_slot_terminal_processes(terminal_path)
    if len(procs) <= 1:
        return 0
    try:
        procs.sort(key=lambda p: (_slot_terminal_owner_score(p), p.info.get("create_time") or 0.0))
    except Exception:
        pass
    keep = procs[-1]
    stale = [proc for proc in procs if proc.pid != keep.pid]
    if log:
        log.warning(
            "[MT5_INIT] slot_terminal_duplicate_resolution keep_pid=%s keep_score=%s duplicate_count=%s terminal_path=%s",
            keep.pid,
            _slot_terminal_owner_score(keep),
            len(stale),
            terminal_path,
        )
    killed = 0
    for proc in stale:
        try:
            pid = proc.info.get("pid")
            proc.kill()
            try:
                proc.wait(timeout=5.0)
            except psutil.TimeoutExpired:
                pass
            killed += 1
            if log:
                log.warning(
                    "[MT5_INIT] slot_terminal_duplicate_killed pid=%s terminal_path=%s",
                    pid,
                    terminal_path,
                )
        except (psutil.NoSuchProcess, psutil.AccessDenied) as exc:
            if log:
                log.debug("[MT5_INIT] duplicate kill skipped: %s", exc)
        except Exception as exc:
            if log:
                log.warning("[MT5_INIT] duplicate kill failed: %s", exc)
    return killed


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


def _reset_mt5_initialize_hard_timeout() -> None:
    global _MT5_INITIALIZE_HARD_TIMEOUT
    _MT5_INITIALIZE_HARD_TIMEOUT = False


def _mt5_initialize_hard_timeout_seen() -> bool:
    return bool(_MT5_INITIALIZE_HARD_TIMEOUT)


def _mt5_initialize_hard_timeout_sec(timeout_ms: int) -> float:
    default_sec = max(3.0, min((float(timeout_ms or 10000) / 1000.0) + 2.0, 15.0))
    return max(1.0, float(os.getenv("MT5_INIT_HARD_TIMEOUT_SEC", str(default_sec)) or default_sec))


def _mt5_initialize_native(kwargs: dict[str, object], *, hard_timeout_sec: float, log=None) -> bool:
    if os.getenv("MT5_INIT_HARD_TIMEOUT_ENABLED", "1").strip().lower() not in ("1", "true", "yes", "on"):
        return bool(mt5.initialize(**kwargs))

    result_queue: queue.Queue[tuple[str, object]] = queue.Queue(maxsize=1)

    def _target() -> None:
        try:
            result_queue.put(("ok", bool(mt5.initialize(**kwargs))))
        except BaseException as exc:
            result_queue.put(("error", exc))

    # MetaTrader5.initialize can ignore its own timeout while native IPC waits.
    # Keep a process-local hard guard so one stuck terminal cannot freeze the
    # worker until the outer manager kills it. A timed-out call is not retried in
    # the same process because the native thread may still be inside the MT5 DLL.
    thread = threading.Thread(target=_target, name="mt5_initialize_native", daemon=True)
    thread.start()
    thread.join(hard_timeout_sec)
    if thread.is_alive():
        global _MT5_INITIALIZE_HARD_TIMEOUT
        _MT5_INITIALIZE_HARD_TIMEOUT = True
        if log:
            log.warning(
                "[MT5_INIT] initialize_attempt_hard_timeout hard_timeout_sec=%s kwargs_keys=%s",
                hard_timeout_sec,
                sorted(kwargs.keys()),
            )
        return False
    try:
        status, value = result_queue.get_nowait()
    except queue.Empty:
        return False
    if status == "error":
        raise value
    return bool(value)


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
    # DBGMarkets/MT5 IPC guardrail: keep the MT5 Python API path in resolved
    # forward-slash form. On this VPS the package has repeatedly failed IPC
    # attach with -10003 when this was changed during popup debugging. This is
    # separate from process ownership: the terminal is still launched by runner
    # Popen with /login, /password, and /server to avoid the Open Account wizard.
    mt5_api_path = Path(tp).resolve().as_posix()

    attempts: list[dict[str, object]] = []
    direct_kwargs: dict[str, object] = {"path": mt5_api_path, "portable": True, "timeout": timeout_ms}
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
        fallback_kwargs = {"path": mt5_api_path, "portable": True, "timeout": timeout_ms}
        if fallback_kwargs != direct_kwargs:
            attempts.append(dict(fallback_kwargs))
        if allow_no_timeout_fallback:
            attempts.append({"path": mt5_api_path, "portable": True})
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
            ok = _mt5_initialize_native(
                kwargs,
                hard_timeout_sec=_mt5_initialize_hard_timeout_sec(timeout_ms),
                log=log,
            )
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
            if _mt5_initialize_hard_timeout_seen():
                return False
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

    # FIX D [IPC_10003]: collapse to a single live terminal64.exe per slot before
    # the first initialize call. Duplicates make MT5 Python pipe lookup ambiguous.
    if os.getenv("MT5_INIT_ENFORCE_SINGLE_TERMINAL", "1").strip().lower() in (
        "1",
        "true",
        "yes",
        "on",
    ):
        try:
            _enforce_single_slot_terminal(tp, log)
        except Exception as exc:
            log.debug("[MT5_INIT] enforce_single_slot_terminal failed: %s", exc)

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
            if _mt5_initialize_hard_timeout_seen():
                log.warning(
                    "[MT5_INIT] hard_timeout_abort path=%s terminal_running=%s",
                    tp,
                    _terminal_running(tp),
                )
                return False
        except Exception as exc:
            log.debug("Temporary MT5 initialize failure: %s", exc)
            if _mt5_initialize_hard_timeout_seen():
                return False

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
        if log:
            log.warning(
                "mt5 prelaunch refused: terminal binary missing",
                extra={
                    "phase": "mt5_prelaunch",
                    "reason": "terminal_missing",
                    "terminal_path_input": str(terminal_path or ""),
                    "terminal_path_resolved": tp,
                    "hint": "verify the broker terminal64.exe path on this VPS; deployment package may be misconfigured",
                },
            )
        return False, "terminal_missing"
    expected_login = _coerce_login_value(login) or 0
    if expected_login <= 0 or not str(password or "").strip() or not str(server or "").strip():
        if log:
            log.warning(
                "mt5 prelaunch refused: missing credentials",
                extra={
                    "phase": "mt5_prelaunch",
                    "reason": "missing_credentials",
                    "login_present": expected_login > 0,
                    "password_present": bool(str(password or "").strip()),
                    "server_present": bool(str(server or "").strip()),
                    "login_masked": _mask_login_for_log(expected_login) if expected_login else "",
                    "server": str(server or ""),
                    "hint": "credentials were stripped or not hydrated by backend bundle; check active_jobs/<account>.json",
                },
            )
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
            if log:
                log.error(
                    "mt5 prelaunch failed: terminal subprocess spawn returned False",
                    extra={
                        "phase": "mt5_prelaunch",
                        "reason": "terminal_spawn_failed",
                        "terminal_path": tp,
                        "slot_dir": slot_dir,
                        "config_path": str(cfg_path),
                        "login_masked": _mask_login_for_log(expected_login),
                        "server": str(server or ""),
                        "hint": "check Windows event log + permissions on terminal64.exe; antivirus may have killed the spawn",
                    },
                )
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
    # Keep the healthcheck path spelling identical to the production attach
    # path. Mixing backslash and forward-slash forms has caused MT5 IPC to
    # report -10003 even after the terminal is logged in and synchronized.
    mt5_api_path = Path(tp).resolve().as_posix()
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
                    path=mt5_api_path,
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
    allow_dirty_runtime_autologin_config: bool = False,
) -> bool:
    cfg = str(Path(config_path).resolve())
    tp = str(Path(terminal_path).resolve())
    if not Path(tp).is_file():
        log.error("[MT5_INIT] terminal64.exe missing: %s", tp)
        return False
    direct_login = _coerce_login_value(login)
    direct_password = str(password or "").strip()
    direct_server = str(server or "").strip()
    has_direct_credentials = direct_login is not None or bool(direct_password) or bool(direct_server)
    credential_state = detect_dirty_mt5_credential_state(config_path or slot_dir)
    runtime_credential_config = Path(cfg).name.lower() == "provisioning_login.ini"
    direct_runtime_credentials = (
        has_direct_credentials
        and credential_state.status == MT5_CREDENTIAL_DIRTY_RUNTIME_AUTOLOGIN_CREDENTIALS
    )
    runtime_autologin_config = (
        allow_dirty_runtime_autologin_config
        and credential_state.status == MT5_CREDENTIAL_DIRTY_RUNTIME_AUTOLOGIN_CREDENTIALS
    )
    if credential_state.is_dirty and not (
        (allow_runtime_credential_config and runtime_credential_config)
        or direct_runtime_credentials
        or runtime_autologin_config
    ):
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
    if direct_runtime_credentials:
        log.info(
            "[MT5_INIT] allowing direct-credential terminal spawn source=%s status=%s login=%s server=%s",
            credential_state.source_path,
            credential_state.status,
            credential_state.login_masked or "",
            direct_server,
        )
    if runtime_autologin_config:
        log.info(
            "[MT5_INIT] allowing portable autologin terminal spawn source=%s status=%s login=%s",
            credential_state.source_path,
            credential_state.status,
            credential_state.login_masked or "",
        )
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


def _terminal_log_candidates(slot_dir: str) -> list[Path]:
    slot_path = Path(slot_dir).resolve()
    log_dirs: list[Path] = []
    seen_dirs: set[str] = set()
    for name in ("logs", "Logs"):
        log_dir = slot_path / name
        key = str(log_dir).lower()
        if key in seen_dirs:
            continue
        seen_dirs.add(key)
        log_dirs.append(log_dir)

    candidates: list[Path] = []
    seen_files: set[str] = set()
    for log_dir in log_dirs:
        if not log_dir.is_dir():
            continue
        for path in log_dir.glob("*.log"):
            key = str(path).lower()
            if key in seen_files:
                continue
            seen_files.add(key)
            if not _is_terminal_readiness_log(path):
                continue
            candidates.append(path)
    def _mtime(path: Path) -> float:
        try:
            return path.stat().st_mtime if path.exists() else 0.0
        except OSError:
            return 0.0

    return sorted(candidates, key=_mtime)


def _is_terminal_readiness_log(path: Path | None) -> bool:
    if path is None:
        return False
    try:
        path = Path(path)
    except TypeError:
        return False
    return path.suffix.lower() == ".log" and len(path.stem) == 8 and path.stem.isdigit()


def _terminal_log_ignored_infos(slot_dir: str) -> list[dict[str, object]]:
    slot_path = Path(slot_dir).resolve()
    ignored: list[dict[str, object]] = []
    seen_files: set[str] = set()
    for name in ("logs", "Logs"):
        log_dir = slot_path / name
        if not log_dir.is_dir():
            continue
        for path in log_dir.glob("*.log"):
            key = str(path).lower()
            if key in seen_files:
                continue
            seen_files.add(key)
            if _is_terminal_readiness_log(path):
                continue
            try:
                ignored.append(
                    {
                        "path": str(path),
                        "exists": path.exists(),
                        "size": path.stat().st_size if path.exists() else 0,
                        "reason": "not_yyyymmdd_terminal_log",
                    }
                )
            except OSError:
                ignored.append({"path": str(path), "exists": False, "size": 0, "reason": "not_yyyymmdd_terminal_log"})
    return ignored


def _terminal_log_candidate_infos(slot_dir: str) -> list[dict[str, object]]:
    infos: list[dict[str, object]] = []
    for candidate in _terminal_log_candidates(slot_dir):
        try:
            infos.append(
                {
                    "path": str(candidate),
                    "exists": candidate.exists(),
                    "size": candidate.stat().st_size if candidate.exists() else 0,
                }
            )
        except OSError:
            infos.append({"path": str(candidate), "exists": False, "size": 0})
    return infos


def _latest_terminal_log_cursor(slot_dir: str) -> tuple[Path | None, int]:
    logs = _terminal_log_candidates(slot_dir)
    if not logs:
        return None, 0
    latest = logs[-1]
    try:
        return latest, latest.stat().st_size
    except OSError:
        return latest, 0


def _decode_terminal_log_bytes(raw: bytes) -> str:
    if not raw:
        return ""
    # MT5 logs are usually UTF-8-ish on this host, but AppData/portable logs can
    # show up as UTF-16LE. Score decodes instead of trusting any one encoding.
    encodings = ("utf-8-sig", "utf-8", "cp1252", "utf-16le")
    if raw.count(b"\x00") > max(2, len(raw) // 20):
        encodings = ("utf-16le", "utf-8-sig", "utf-8", "cp1252")
    best_text = ""
    best_score = -1
    for encoding in encodings:
        try:
            text = raw.decode(encoding, errors="ignore").replace("\x00", "")
        except Exception:
            continue
        lower = text.lower()
        score = text.count("\n")
        for token in (
            "network",
            "terminal",
            "compiler",
            "authorized on",
            "terminal synchronized",
            "trading has been enabled",
        ):
            if token in lower:
                score += 20
        if score > best_score:
            best_text = text
            best_score = score
    return best_text


def _terminal_log_backtrack_bytes() -> int:
    try:
        return max(1024, int(os.getenv("MT5_LOG_READY_BACKTRACK_BYTES", "65536") or 65536))
    except Exception:
        return 65536


def _read_terminal_log_window(
    slot_dir: str,
    cursor: tuple[Path | None, int],
    *,
    backtrack_bytes: int,
) -> dict[str, object]:
    cursor_path, cursor_size = cursor
    candidates = _terminal_log_candidates(slot_dir)
    candidate_infos = _terminal_log_candidate_infos(slot_dir)
    ignored_infos = _terminal_log_ignored_infos(slot_dir)

    # Once the watcher starts on a daily MT5 terminal log, keep following that
    # file. Do not switch to metaeditor.log or other sidecar logs just because
    # their mtime changes while MetaEditor recompilation runs.
    if _is_terminal_readiness_log(cursor_path) and cursor_path is not None and cursor_path.exists():
        path = cursor_path
    else:
        path = candidates[-1] if candidates else None
    if path is None or not path.exists():
        return {
            "path": path,
            "exists": False,
            "file_size": 0,
            "initial_cursor": int(cursor_size or 0),
            "read_start": 0,
            "bytes_read": 0,
            "text": "",
            "candidate_infos": candidate_infos,
            "ignored_log_infos": ignored_infos,
        }

    try:
        current_size = path.stat().st_size
        initial_cursor = int(cursor_size or 0)
        same_cursor_path = cursor_path is not None and str(path).lower() == str(cursor_path).lower()
        if not same_cursor_path:
            read_start = max(0, current_size - backtrack_bytes)
        else:
            read_start = max(0, min(initial_cursor, current_size) - backtrack_bytes)
        with path.open("rb") as handle:
            handle.seek(read_start)
            raw = handle.read()
            if same_cursor_path:
                new_start = 0 if current_size < initial_cursor else min(initial_cursor, current_size)
            else:
                new_start = read_start
            if new_start == read_start:
                new_raw = raw
            else:
                handle.seek(new_start)
                new_raw = handle.read()
        return {
            "path": path,
            "exists": True,
            "file_size": current_size,
            "initial_cursor": initial_cursor,
            "read_start": read_start,
            "bytes_read": len(raw),
            "text": _decode_terminal_log_bytes(raw),
            "new_start": new_start,
            "new_bytes_read": len(new_raw),
            "new_text": _decode_terminal_log_bytes(new_raw),
            "candidate_infos": candidate_infos,
            "ignored_log_infos": ignored_infos,
        }
    except OSError:
        return {
            "path": path,
            "exists": False,
            "file_size": 0,
            "initial_cursor": int(cursor_size or 0),
            "read_start": 0,
            "bytes_read": 0,
            "text": "",
            "candidate_infos": candidate_infos,
            "ignored_log_infos": ignored_infos,
        }


def _read_terminal_log_since(slot_dir: str, cursor: tuple[Path | None, int]) -> str:
    snapshot = _read_terminal_log_window(
        slot_dir,
        cursor,
        backtrack_bytes=_terminal_log_backtrack_bytes(),
    )
    return str(snapshot.get("text") or "")


def _redact_terminal_log_text(text: str, login_text: str) -> str:
    redacted = str(text or "")
    if login_text:
        redacted = redacted.replace(login_text, _mask_login_for_log(login_text))
    for marker in ("Password=", "password=", "/password:"):
        marker_lower = marker.lower()
        start = redacted.lower().find(marker_lower)
        while start >= 0:
            value_start = start + len(marker)
            value_end = value_start
            while value_end < len(redacted) and not redacted[value_end].isspace():
                value_end += 1
            redacted = redacted[:value_start] + "<redacted>" + redacted[value_end:]
            start = redacted.lower().find(marker_lower, value_start + len("<redacted>"))
    return redacted


def _terminal_log_tail(text: str, login_text: str, *, limit: int = 10) -> str:
    lines = [line.strip() for line in str(text or "").splitlines() if line.strip()]
    tail = lines[-max(1, limit) :]
    return " || ".join(_redact_terminal_log_text(line, login_text) for line in tail)


def _terminal_log_ready_flags(
    text: str,
    *,
    login_text: str,
    server_text: str,
    allow_auth_only_ready: bool,
) -> dict[str, bool]:
    lower = str(text or "").lower()
    login_lower = login_text.lower()
    server_lower = server_text.lower()
    lines = [line.strip() for line in str(text or "").splitlines() if line.strip()]
    auth_lines = [line for line in lines if "authorized on" in line.lower()]
    ready_lines = [
        line
        for line in lines
        if "terminal synchronized" in line.lower() or "trading has been enabled" in line.lower()
    ]
    authorized_seen = bool(auth_lines)
    synchronized_seen = "terminal synchronized" in lower or "terminal synchronized with" in lower
    trading_enabled_seen = "trading has been enabled" in lower
    trading_disabled_seen = "trading has been disabled" in lower or "trading disabled" in lower
    open_account_seen = "open an account" in lower
    login_mismatch = bool(auth_lines) and login_lower not in "\n".join(line.lower() for line in auth_lines)
    server_mismatch = bool(auth_lines) and bool(server_lower) and server_lower not in "\n".join(
        line.lower() for line in auth_lines
    )
    sync_ready = synchronized_seen or trading_enabled_seen
    ready_ok = sync_ready or (allow_auth_only_ready and authorized_seen)
    return {
        "authorized_seen": authorized_seen,
        "synchronized_seen": synchronized_seen,
        "trading_enabled_seen": trading_enabled_seen,
        "trading_disabled_seen": trading_disabled_seen,
        "open_account_seen": open_account_seen,
        "login_mismatch": login_mismatch,
        "server_mismatch": server_mismatch,
        "sync_ready": sync_ready,
        "ready_ok": ready_ok,
        "ready_lines_seen": bool(ready_lines),
    }


def classify_terminal_log_failure_reason(text: str, flags: dict[str, bool] | None = None) -> str:
    """Return a stable product reason for clear terminal-log failures.

    This is intentionally conservative: only terminal messages that are already
    final broker/account rejections fail fast. Slow network/broker startup still
    falls through to the normal readiness timeout.
    """
    lower = str(text or "").lower()
    if not lower:
        return ""

    if flags and bool(flags.get("ready_ok")):
        return ""

    if "trading has been disabled" in lower or "trading disabled" in lower:
        return "trading_disabled_on_server"

    authorization_failed = (
        ("authorization on" in lower and "failed" in lower)
        or "authorization failed" in lower
        or "authentication failed" in lower
    )
    if authorization_failed:
        if "invalid account" in lower or "account invalid" in lower or "account not found" in lower:
            return "mt5_invalid_account"
        if "invalid password" in lower or "wrong password" in lower or "bad password" in lower:
            return "mt5_invalid_password"
        if "account disabled" in lower or "account is disabled" in lower:
            return "mt5_account_disabled"
        return "mt5_authorization_failed"

    if flags and bool(flags.get("open_account_seen")):
        return "mt5_open_account_wizard"

    return ""


def _terminal_log_early_exit_reason(text: str, flags: dict[str, bool]) -> str:
    failure_reason = classify_terminal_log_failure_reason(text, flags)
    if failure_reason:
        return failure_reason
    if bool(flags.get("ready_ok")) or bool(flags.get("authorized_seen")):
        return ""
    lower = str(text or "").lower()
    if "stopped with 10053" in lower or "shutdown with 10053" in lower:
        return "terminal_stopped_10053_before_auth"
    if "exit with code" in lower and "authorized on" not in lower:
        return "terminal_exited_before_auth"
    return ""


def _wait_for_terminal_log_ready(
    slot_dir: str,
    log,
    *,
    login: object | None,
    server: str,
    cursor: tuple[Path | None, int],
    ready_probe: Callable[[], tuple[bool, str]] | None = None,
) -> bool:
    if not login or not server:
        return False
    login_text = str(login)
    login_log = _mask_login_for_log(login_text)
    server_text = str(server)
    timeout_sec = float(os.getenv("MT5_LOG_READY_TIMEOUT_SEC", "90"))
    # FIX C [IPC_10003]: terminal log says "synchronized"/"authorized" before MT5's
    # IPC server thread has finished publishing the named-pipe handler. With 1.0s
    # settle, mt5.initialize() in parent races the pipe server thread and rolls back
    # to -10003. 3.0s is empirically enough for live brokers (DBGMarkets-Live).
    settle_sec = float(os.getenv("MT5_LOG_READY_SETTLE_SEC", "3.0"))
    allow_auth_only_ready = os.getenv("MT5_LOG_READY_ALLOW_AUTH_ONLY", "1").strip().lower() in (
        "1",
        "true",
        "yes",
        "on",
    )
    wait_started_at = time.time()
    read_cursor = cursor
    cursor_rewound_after_log_rewrite = False
    backtrack_bytes = _terminal_log_backtrack_bytes()
    log.info(
        "[MT5_INIT] terminal_log_ready_watch_start slot_dir=%s login=%s server=%s timeout_sec=%s settle_sec=%s allow_auth_only=%s backtrack_bytes=%s initial_cursor_path=%s initial_cursor_size=%s candidates=%s ignored_log_paths=%s",
        slot_dir,
        login_log,
        server_text,
        timeout_sec,
        settle_sec,
        allow_auth_only_ready,
        backtrack_bytes,
        cursor[0],
        cursor[1],
        _terminal_log_candidate_infos(slot_dir),
        _terminal_log_ignored_infos(slot_dir),
    )
    deadline = time.monotonic() + max(1.0, timeout_sec)
    poll_index = 0
    last_tail = ""
    while time.monotonic() < deadline:
        if ready_probe is not None:
            try:
                probe_ready, probe_reason = ready_probe()
            except Exception as exc:
                probe_ready, probe_reason = False, f"ready_probe_failed:{exc}"
            if probe_ready:
                log.info(
                    "[MT5_INIT] terminal_log_ready bypassed login=%s server=%s ready_source=ea_bridge_heartbeat reason=%s",
                    login_log,
                    server_text,
                    probe_reason,
                )
                return True
        snapshot = _read_terminal_log_window(
            slot_dir,
            read_cursor,
            backtrack_bytes=backtrack_bytes,
        )
        chunk = str(snapshot.get("new_text") or "")
        if not chunk and int(snapshot.get("file_size") or 0) <= int(snapshot.get("initial_cursor") or 0):
            chunk = str(snapshot.get("text") or "")
        flags = _terminal_log_ready_flags(
            chunk,
            login_text=login_text,
            server_text=server_text,
            allow_auth_only_ready=allow_auth_only_ready,
        )
        compile_started = chunk.lower().rfind("full recompilation has been started")
        compile_finished = chunk.lower().rfind("full recompilation has been finished")
        compile_ok = compile_started < 0 or compile_finished > compile_started
        # Product runner readiness is based on broker terminal sync, not compiler
        # completion. Clean templates can start a recompilation that never emits a
        # matching "finished" line even though login/sync/trading are already live.
        ready_ok = bool(flags["ready_ok"])
        tail = _terminal_log_tail(chunk, login_text)
        poll_index += 1
        log.info(
            "[MT5_INIT] terminal_log_ready_poll poll=%s selected_terminal_log_path=%s exists=%s file_size=%s initial_cursor=%s read_start=%s bytes_read=%s new_start=%s new_bytes_read=%s authorized_seen=%s synchronized_seen=%s trading_enabled_seen=%s trading_disabled_seen=%s open_account_seen=%s login_mismatch=%s server_mismatch=%s compile_ok=%s ignored_log_paths=%s",
            poll_index,
            snapshot.get("path"),
            snapshot.get("exists"),
            snapshot.get("file_size"),
            snapshot.get("initial_cursor"),
            snapshot.get("read_start"),
            snapshot.get("bytes_read"),
            snapshot.get("new_start"),
            snapshot.get("new_bytes_read"),
            flags["authorized_seen"],
            flags["synchronized_seen"],
            flags["trading_enabled_seen"],
            flags["trading_disabled_seen"],
            flags["open_account_seen"],
            flags["login_mismatch"],
            flags["server_mismatch"],
            compile_ok,
            snapshot.get("ignored_log_infos"),
        )
        if tail and tail != last_tail:
            log.info("[MT5_INIT] terminal_log_ready_tail lines=%s", tail)
            last_tail = tail
        early_exit_reason = ""
        new_text = str(snapshot.get("new_text") or "")
        if int(snapshot.get("new_bytes_read") or 0) > 0 and new_text:
            new_flags = _terminal_log_ready_flags(
                new_text,
                login_text=login_text,
                server_text=server_text,
                allow_auth_only_ready=allow_auth_only_ready,
            )
            early_exit_reason = _terminal_log_early_exit_reason(new_text, new_flags)
        if early_exit_reason:
            log.error(
                "[MT5_INIT] terminal_log_early_exit login=%s server=%s reason=%s tail=%s",
                login_log,
                server_text,
                early_exit_reason,
                tail,
            )
            return False
        if flags["trading_disabled_seen"]:
            log.error(
                "[MT5_INIT] terminal_log_trade_disabled login=%s server=%s reason=trading_disabled_on_server tail=%s",
                login_log,
                server_text,
                tail,
            )
            return False
        if not ready_ok and not cursor_rewound_after_log_rewrite:
            cursor_path, previous_cursor_size = read_cursor
            if cursor_path is None or not cursor_path.exists():
                cursor_path, previous_cursor_size = _latest_terminal_log_cursor(slot_dir)
            if cursor_path is not None and cursor_path.exists():
                try:
                    stat = cursor_path.stat()
                    if stat.st_size > 0 and stat.st_mtime >= wait_started_at:
                        # MT5 can truncate/rewrite the daily log after launch, then grow it past
                        # the old cursor before this loop reads it. Rewind once so ready lines
                        # written near the top of the new log are not skipped.
                        read_cursor = (cursor_path, 0)
                        cursor_rewound_after_log_rewrite = True
                        log.info(
                            "[MT5_INIT] terminal_log_cursor_rewound path=%s old_cursor=%s current_size=%s",
                            cursor_path,
                            previous_cursor_size,
                            stat.st_size,
                        )
                        continue
                except OSError:
                    pass
        if ready_ok:
            if settle_sec > 0:
                time.sleep(min(settle_sec, 5.0))
            log.info(
                "[MT5_INIT] terminal_log_ready login=%s server=%s compile_ok=%s sync_ok=%s trading_enabled_seen=%s ready_source=%s",
                login_log,
                server_text,
                compile_ok,
                flags["sync_ready"],
                flags["trading_enabled_seen"],
                "trading_enabled"
                if flags["trading_enabled_seen"]
                else ("synchronized" if flags["synchronized_seen"] else "authorized"),
            )
            return True
        time.sleep(0.5)
    log.warning(
        "[MT5_INIT] terminal_log_ready_timeout login=%s server=%s timeout_sec=%s last_tail=%s",
        login_log,
        server_text,
        timeout_sec,
        last_tail,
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

# Startup guardrail for DBGMarkets portable slots:
# the production path is runner Popen with /login, /password, /server, then
# wait for terminal synchronization before attaching Python IPC. Do not enable
# MT5_SKIP_SUBPROCESS_SPAWN on this VPS unless testing an isolated slot; it lets
# MetaTrader5.initialize spawn terminal without runtime CLI credentials and can
# show the white "Open an Account" wizard.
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
    _reset_mt5_initialize_hard_timeout()
    skip_subprocess = os.getenv("MT5_SKIP_SUBPROCESS_SPAWN", "0").strip().lower() in (
        "1",
        "true",
        "yes",
        "on",
    )
    allow_unsafe_skip_subprocess = os.getenv(
        "MT5_ALLOW_UNSAFE_SKIP_SUBPROCESS_SPAWN",
        "0",
    ).strip().lower() in (
        "1",
        "true",
        "yes",
        "on",
    )
    if skip_subprocess and not allow_unsafe_skip_subprocess:
        log.warning(
            "[MT5_INIT] MT5_SKIP_SUBPROCESS_SPAWN=1 ignored; unsafe for DBGMarkets portable "
            "slots because it can open terminal without /login,/password,/server and show "
            "the Open an Account wizard. Set MT5_ALLOW_UNSAFE_SKIP_SUBPROCESS_SPAWN=1 only "
            "for isolated diagnostics."
        )
        skip_subprocess = False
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
        terminal_log_ready = False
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
                        _mask_login_for_log(log_ready_login),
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

        init_login = login
        init_password = password
        init_server = server
        path_only_after_log_ready = os.getenv(
            "MT5_INIT_ATTACH_PATH_ONLY_AFTER_LOG_READY",
            "0",
        ).strip().lower() in (
            "1",
            "true",
            "yes",
            "on",
        )
        allow_unsafe_path_only = os.getenv(
            "MT5_ALLOW_UNSAFE_PATH_ONLY_ATTACH",
            "0",
        ).strip().lower() in (
            "1",
            "true",
            "yes",
            "on",
        )
        if path_only_after_log_ready and not allow_unsafe_path_only:
            log.warning(
                "[MT5_INIT] MT5_INIT_ATTACH_PATH_ONLY_AFTER_LOG_READY=1 ignored; "
                "path-only attach repeatedly hit -10003 after DBGMarkets synchronized. "
                "Set MT5_ALLOW_UNSAFE_PATH_ONLY_ATTACH=1 only for isolated diagnostics."
            )
            path_only_after_log_ready = False
        if terminal_log_ready and path_only_after_log_ready:
            # MT5 already authenticated through the command-line launch above.
            # Passing credentials again into MetaTrader5.initialize can hang IPC on
            # some builds; attach path-only, then the normal mt5.login step verifies.
            # Keep this opt-in only. In production slots, path-only attach has been
            # observed to hang after a successful broker login/sync, leaving the
            # worker stuck in bootstrapping until the manager kills the slot.
            init_login = None
            init_password = ""
            init_server = ""
            log.info(
                "[MT5_INIT] attach_path_only_after_log_ready login=%s server=%s",
                str(log_ready_login or ""),
                str(log_ready_server or ""),
            )
        elif terminal_log_ready:
            # MT5 is already logged in from the worker-owned command-line launch,
            # but Python IPC still needs an initialize call. Use the documented
            # credential form by default and let the following mt5.login/verify
            # step prove the account, instead of forcing a fragile path-only attach.
            log.info(
                "[MT5_INIT] direct_credentials_after_log_ready login=%s server=%s",
                str(log_ready_login or ""),
                str(log_ready_server or ""),
            )

        # FIX A [IPC_10003]: subprocess probe before parent initialize.
        # Native mt5.initialize() can block 60s+ inside the MT5 DLL when the IPC
        # pipe handshake fails. The thread-based hard-timeout wrapper cannot kill
        # that native code; the daemon thread keeps running and poisons the parent
        # process state, so subsequent retries in the same process keep returning
        # -10003. Mirror the healthcheck pattern: prove the IPC pipe is alive in a
        # disposable child process (which we can mp.terminate() cleanly), then let
        # the parent attach. After a successful probe, the parent's initialize
        # races against a known-ready pipe server and completes fast.
        probe_enabled = os.getenv("MT5_INIT_SUBPROCESS_PROBE", "0").strip().lower() in (
            "1",
            "true",
            "yes",
            "on",
        )
        probe_required_credentials = (
            _coerce_login_value(login) is not None
            and bool(str(password or "").strip())
            and bool(str(server or "").strip())
        )
        if probe_enabled and terminal_log_ready and probe_required_credentials:
            try:
                probe_timeout_sec = max(
                    3.0,
                    float(os.getenv("MT5_INIT_SUBPROCESS_PROBE_TIMEOUT_SEC", "8") or 8.0),
                )
            except Exception:
                probe_timeout_sec = 8.0
            log.info(
                "[MT5_INIT] subprocess_probe_begin slot_dir=%s timeout_sec=%s",
                slot_dir,
                probe_timeout_sec,
            )
            probe_result = check_mt5_ipc_health(
                terminal_path=terminal_path,
                login=login,
                password=password,
                server=server,
                timeout_sec=probe_timeout_sec,
                max_retries=0,
                log=log,
            )
            log.info(
                "[MT5_INIT] subprocess_probe_end slot_dir=%s status=%s ok=%s account_login=%s",
                slot_dir,
                probe_result.status,
                probe_result.ok,
                probe_result.account_login,
            )
            if not probe_result.ok:
                # Subprocess probe could not attach IPC. Cleanup and retry from spawn.
                # Parent process is untouched, so retry actually has a fresh shot.
                if attempt < max_retries:
                    if cleanup_on_ipc_retry or kill_terminal_on_retry:
                        _cleanup_mt5_retry_state(slot_dir, log)
                        retry_spawn_needed = bool(spawn_terminal and not skip_subprocess)
                    log.warning(
                        "[IPC_1003_RECOVERY_BEGIN] subprocess_probe_failed slot_dir=%s attempt=%s/%s status=%s probe_err=%s",
                        slot_dir,
                        attempt + 1,
                        max_retries + 1,
                        probe_result.status,
                        probe_result.message,
                    )
                    continue
                log.error(
                    "[IPC_1003_RECOVERY_FAILED] subprocess_probe_exhausted slot_dir=%s status=%s probe_err=%s",
                    slot_dir,
                    probe_result.status,
                    probe_result.message,
                )
                return False
            # Probe succeeded: IPC pipe is responsive. Drop any stale parent-side
            # MT5 state before the real attach so we don't race against a shutdown
            # the probe just did inside the child process.
            _shutdown_mt5(log)

        if _safe_mt5_init(
            terminal_path,
            timeout_sec,
            log,
            login=init_login,
            password=init_password,
            server=init_server,
        ):
            return True
        if _mt5_initialize_hard_timeout_seen():
            log.warning(
                "[MT5_INIT] initialize_hard_timeout_no_retry slot_dir=%s terminal_path=%s",
                slot_dir,
                terminal_path,
            )
            return False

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


def _spawn_mt5_for_ea_bridge_and_wait(
    terminal_path: str,
    slot_dir: str,
    timeout_sec: float,
    config_path: str,
    log,
    *,
    login: object | None = None,
    password: str = "",
    server: str = "",
    log_ready_login: object | None = None,
    log_ready_server: str = "",
    ready_probe: Callable[[], tuple[bool, str]] | None = None,
) -> bool:
    """Launch MT5 and wait for native log readiness only.

    EA Bridge mode deliberately avoids MetaTrader5.initialize(), because the MT5
    Python IPC pipe is the failing component on this Windows node. This helper
    keeps runner-owned Popen and launches directly into the prepared EA Bridge
    startup config so the user sees the final chart/runtime only.
    """
    def _wait_log_ready(cursor):
        previous_timeout = os.environ.get("MT5_LOG_READY_TIMEOUT_SEC")
        os.environ["MT5_LOG_READY_TIMEOUT_SEC"] = str(max(3.0, float(timeout_sec)))
        try:
            log.info(
                "[EA_BRIDGE] terminal_log_ready_wait_requested login=%s server=%s",
                _mask_login_for_log(log_ready_login),
                str(log_ready_server),
            )
            return _wait_for_terminal_log_ready(
                slot_dir,
                log,
                login=log_ready_login,
                server=log_ready_server,
                cursor=cursor,
                ready_probe=ready_probe,
            )
        finally:
            if previous_timeout is None:
                os.environ.pop("MT5_LOG_READY_TIMEOUT_SEC", None)
            else:
                os.environ["MT5_LOG_READY_TIMEOUT_SEC"] = previous_timeout

    log_cursor = _latest_terminal_log_cursor(slot_dir)
    use_cli_credentials = os.getenv("RUNNER_EA_BRIDGE_CLI_CREDENTIALS", "0").strip().lower() in (
        "1",
        "true",
        "yes",
        "on",
    )
    spawn_login = login if use_cli_credentials else None
    spawn_password = password if use_cli_credentials else ""
    spawn_server = server if use_cli_credentials else ""
    if not use_cli_credentials:
        log.info(
            "[EA_BRIDGE] launching terminal with portable autologin config; cli_credentials=disabled login=%s server=%s",
            _mask_login_for_log(log_ready_login or login),
            str(log_ready_server or server or ""),
        )
    log.info("[EA_BRIDGE] phase=ea_attach_boot_start config=%s", config_path)
    if not _spawn_mt5_subprocess(
        terminal_path,
        slot_dir,
        config_path,
        log,
        login=spawn_login,
        password=spawn_password,
        server=spawn_server,
        enable_experts=True,
        allow_dirty_runtime_autologin_config=True,
    ):
        return False
    if not (log_ready_login and log_ready_server):
        try:
            time.sleep(max(0.0, float(timeout_sec)))
        except Exception:
            pass
        return True
    return _wait_log_ready(log_cursor)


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
