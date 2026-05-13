from __future__ import annotations

import json
import logging
import os
import re
import subprocess
import sys
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any

try:
    import MetaTrader5 as mt5
except ImportError:
    mt5 = None

try:
    import psutil
except ImportError:  # pragma: no cover - psutil is available in production requirements
    psutil = None

from runner.app.shared.config import RunnerEnv
from runner.app.shared.mt5_credential_state import detect_dirty_mt5_credential_state
from runner.app.shared.mt5_bootstrap_contract import (
    clear_slot_execution_artifacts,
    initialize_mt5_with_retry as _safe_mt5_init_with_retry,
    kill_existing_terminal,
    login_with_timeout as mt5_login_with_timeout,
    prepare_files,
    prepare_terminal_log_verification_slot,
    sanitize_slot_for_verification,
    sanitize_slot_for_warm_prewarm,
    spawn_mt5_subprocess as _spawn_mt5_subprocess,
    terminal_running as _terminal_running,
    verify_login_session,
    wait_for_broker_connection as _wait_for_broker_connection,
    write_common_login_ini,
)
from runner.models.slot_contract import slot_contract_id, slot_storage_id

log = logging.getLogger("runner.control_plane.verification")


def _verification_mt5_init_lock_path(env: RunnerEnv) -> Path:
    return (env.storage_dir / "control_plane" / "verification_mt5_init.lock").resolve()


def _process_exists(pid: int) -> bool:
    if pid <= 0:
        return False
    if psutil is not None:
        try:
            return bool(psutil.pid_exists(pid))
        except Exception:
            return True
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except Exception:
        return True
    return True


def _slot_terminal_process_ids(slot_dir: str | Path, terminal_path: str | Path) -> list[int]:
    if psutil is None:
        return []
    try:
        slot_root = Path(slot_dir).resolve()
        terminal = Path(terminal_path).resolve()
    except Exception:
        return []
    if not slot_root:
        return []
    pids: list[int] = []
    for proc in psutil.process_iter(attrs=["pid", "exe"]):
        try:
            exe = proc.info.get("exe")
            if not exe:
                continue
            if Path(str(exe)).resolve() != terminal:
                continue
            pids.append(int(proc.info.get("pid") or proc.pid))
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
        except Exception:
            continue
    return sorted(pid for pid in pids if pid > 0)


def _verification_lock_owner_pid(lock_path: Path) -> int:
    try:
        payload = json.loads(lock_path.read_text(encoding="utf-8"))
        return int(payload.get("pid") or 0) if isinstance(payload, dict) else 0
    except Exception:
        return 0


def _clear_dead_verification_init_lock(env: RunnerEnv) -> bool:
    lock_path = _verification_mt5_init_lock_path(env)
    if not lock_path.is_file():
        return False
    owner_pid = _verification_lock_owner_pid(lock_path)
    if owner_pid > 0 and _process_exists(owner_pid):
        return False
    try:
        lock_path.unlink(missing_ok=True)
        return True
    except OSError:
        return False


def _template_terminal_lock_path(env: RunnerEnv, terminal_path: str | Path) -> Path:
    try:
        key = uuid.uuid5(uuid.NAMESPACE_URL, str(Path(terminal_path).resolve()).lower()).hex
    except Exception:
        key = uuid.uuid4().hex
    return (env.storage_dir / "control_plane" / "template_terminal_locks" / f"{key}.lock").resolve()


@contextmanager
def _template_terminal_lock(
    env: RunnerEnv,
    terminal_path: str | Path,
    *,
    timeout_sec: float,
    stale_sec: float = 120.0,
    poll_sec: float = 0.05,
):
    lock_path = _template_terminal_lock_path(env, terminal_path)
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + max(0.0, float(timeout_sec))
    lock_payload = json.dumps(
        {
            "pid": os.getpid(),
            "terminal_path": str(terminal_path),
            "acquired_at": time.time(),
        },
        ensure_ascii=False,
    )
    acquired = False
    while True:
        try:
            fd = os.open(str(lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(lock_payload)
            acquired = True
            break
        except FileExistsError:
            try:
                stat = lock_path.stat()
                owner_pid = _verification_lock_owner_pid(lock_path)
                owner_dead = owner_pid > 0 and not _process_exists(owner_pid)
                stale = (time.time() - float(stat.st_mtime)) > max(15.0, float(stale_sec))
                if owner_dead or stale:
                    lock_path.unlink(missing_ok=True)
                    continue
            except OSError:
                pass
            if time.monotonic() >= deadline:
                raise TimeoutError("template_terminal_lock_timeout")
            time.sleep(max(0.02, float(poll_sec)))

    try:
        yield str(lock_path)
    finally:
        if acquired:
            try:
                lock_path.unlink(missing_ok=True)
            except OSError:
                pass


def _decode_terminal_log(raw: bytes) -> str:
    if not raw:
        return ""
    for encoding in ("utf-16le", "utf-8-sig", "utf-8"):
        try:
            text = raw.decode(encoding, errors="ignore")
        except Exception:
            continue
        if text and text.count("\x00") < max(1, len(text) // 10):
            return text.replace("\x00", "")
    return raw.decode(errors="ignore").replace("\x00", "")


def _terminal_log_path(slot_dir: str | Path, *, now: float | None = None) -> Path:
    stamp = time.strftime("%Y%m%d", time.localtime(now or time.time()))
    return Path(slot_dir).resolve() / "logs" / f"{stamp}.log"


def _terminal_log_offset(slot_dir: str | Path) -> int:
    path = _terminal_log_path(slot_dir)
    try:
        return int(path.stat().st_size)
    except OSError:
        return 0


def _read_terminal_log_bytes(path: Path, offset: int) -> bytes:
    if os.name != "nt":
        with path.open("rb") as fh:
            fh.seek(offset)
            return fh.read()

    import ctypes
    import msvcrt
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateFileW.argtypes = (
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.LPVOID,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    )
    kernel32.CreateFileW.restype = wintypes.HANDLE
    kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
    kernel32.CloseHandle.restype = wintypes.BOOL

    generic_read = 0x80000000
    file_share_read = 0x00000001
    file_share_write = 0x00000002
    file_share_delete = 0x00000004
    open_existing = 3
    file_attribute_normal = 0x00000080
    invalid_handle_value = ctypes.c_void_p(-1).value

    handle = kernel32.CreateFileW(
        str(path),
        generic_read,
        file_share_read | file_share_write | file_share_delete,
        None,
        open_existing,
        file_attribute_normal,
        None,
    )
    if handle == invalid_handle_value:
        raise OSError(ctypes.get_last_error(), f"CreateFileW failed for {path}")
    try:
        fd = msvcrt.open_osfhandle(int(handle), os.O_RDONLY)
    except Exception:
        kernel32.CloseHandle(handle)
        raise
    with os.fdopen(fd, "rb") as fh:
        fh.seek(offset)
        return fh.read()


def _read_terminal_log_since(slot_dir: str | Path, offset: int) -> str:
    path = _terminal_log_path(slot_dir)
    try:
        safe_offset = max(0, int(offset))
        try:
            size = int(path.stat().st_size)
        except OSError:
            size = 0
        if safe_offset > size:
            # MT5 can recreate/truncate the daily log during verification slot
            # cleanup. An offset from the previous file would skip fresh login
            # lines in the new smaller file, so fall back to reading from start.
            safe_offset = 0
        return _decode_terminal_log(_read_terminal_log_bytes(path, safe_offset))
    except OSError:
        return ""


def _classify_terminal_login_log(text: str, *, login: str, server: str) -> tuple[str, str]:
    expected_login = re.escape(str(login or "").strip())
    expected_server = re.escape(str(server or "").strip())
    if not expected_login:
        return "", ""
    auth_failed_line = ""
    for raw_line in str(text or "").splitlines():
        line = raw_line.strip()
        lowered = line.lower()
        if not re.search(rf"'{expected_login}'", line):
            continue
        has_expected_server = not expected_server or re.search(expected_server, line, re.IGNORECASE)
        if "authorized on" in lowered and has_expected_server:
            return "authorized", line
        failure_tokens = (
            "authorization failed",
            "invalid account",
            "unknown account",
            "connect failed",
            "login failed",
        )
        server_specific_failure = "authorization on" in lowered and "failed" in lowered and has_expected_server
        if server_specific_failure or any(token in lowered for token in failure_tokens):
            # MT5 can emit a transient "authorization on ... failed" line and
            # then a later "authorized on ..." line for the same login after
            # access-point discovery. Keep scanning and prefer success if it is
            # present in the same flushed chunk.
            auth_failed_line = line
    if auth_failed_line:
        return "auth_failed", auth_failed_line
    return "", ""


def _wait_for_terminal_login_log(
    *,
    slot_dir: str | Path,
    login: str,
    server: str,
    offset: int,
    timeout_sec: float,
    poll_sec: float = 0.2,
    auth_failure_grace_sec: float = 2.0,
) -> tuple[str, str, int]:
    started = time.monotonic()
    deadline = started + max(0.5, float(timeout_sec))
    last_text = ""
    auth_failed_line = ""
    auth_failed_seen_at = 0.0
    auth_grace_sec = max(0.0, float(auth_failure_grace_sec or 0.0))
    while time.monotonic() < deadline:
        last_text = _read_terminal_log_since(slot_dir, offset)
        status, line = _classify_terminal_login_log(last_text, login=login, server=server)
        if status == "authorized":
            return status, line, int((time.monotonic() - started) * 1000)
        if status == "auth_failed":
            auth_failed_line = line or auth_failed_line
            if auth_failed_seen_at <= 0.0:
                auth_failed_seen_at = time.monotonic()
            if time.monotonic() - auth_failed_seen_at >= auth_grace_sec:
                return "auth_failed", auth_failed_line, int((time.monotonic() - started) * 1000)
        time.sleep(max(0.05, float(poll_sec)))
    # MT5 can flush terminal logs right at the edge of the wait window. Read
    # once more at the deadline instead of classifying a stale previous poll.
    final_text = _read_terminal_log_since(slot_dir, offset) or last_text
    status, line = _classify_terminal_login_log(final_text, login=login, server=server)
    if status == "authorized":
        return status, line, int((time.monotonic() - started) * 1000)
    if status == "auth_failed":
        auth_failed_line = line or auth_failed_line
    if auth_failed_line:
        return "auth_failed", auth_failed_line, int((time.monotonic() - started) * 1000)
    return status, line, int((time.monotonic() - started) * 1000)


@contextmanager
def _verification_mt5_init_lock(
    env: RunnerEnv,
    *,
    timeout_sec: float,
    poll_sec: float = 0.2,
    stale_sec: float = 300.0,
):
    lock_path = _verification_mt5_init_lock_path(env)
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(
        {
            "pid": os.getpid(),
            "acquired_at": time.time(),
        },
        ensure_ascii=False,
    )
    deadline = time.monotonic() + max(1.0, float(timeout_sec))
    acquired = False

    while time.monotonic() < deadline:
        try:
            fd = os.open(str(lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(payload)
            acquired = True
            break
        except FileExistsError:
            try:
                stat = lock_path.stat()
                owner_pid = _verification_lock_owner_pid(lock_path)
                owner_dead = owner_pid > 0 and not _process_exists(owner_pid)
                if owner_dead or (time.time() - float(stat.st_mtime)) > max(30.0, float(stale_sec)):
                    lock_path.unlink(missing_ok=True)
                    continue
            except OSError:
                pass
            time.sleep(max(0.05, float(poll_sec)))

    if not acquired:
        raise TimeoutError("verification_mt5_init_lock_timeout")

    try:
        yield str(lock_path)
    finally:
        try:
            lock_path.unlink(missing_ok=True)
        except OSError:
            pass


class AccountVerifier:
    def __init__(self, env: RunnerEnv, *, execution_adapter=None, slot_manager=None, interactive_consumer: bool = False) -> None:
        self._env = env
        self._execution_adapter = execution_adapter
        self._slot_manager = slot_manager
        self._interactive_consumer = bool(interactive_consumer)

    def _select_slot_id(self, bundle: dict[str, Any]) -> str:
        if bool(getattr(self._env, "verification_use_template", False)):
            template_slot = str(getattr(self._env, "verification_template_slot_id", "template") or "template").strip()
            return template_slot
        sticky = dict(bundle.get("sticky_binding") or {})
        slot_id = str(bundle.get("slot_id") or bundle.get("preferred_slot_id") or sticky.get("slot_id") or "").strip()
        if slot_id:
            return slot_contract_id(slot_id)
        if self._slot_manager is not None:
            try:
                for record in self._slot_manager.list_records():
                    if record.account_id == str(bundle.get("account_id") or "").strip():
                        return slot_contract_id(record.slot_id)
                for record in self._slot_manager.list_records():
                    if record.state.value in {"EMPTY", "STOPPED", "READY"}:
                        return slot_contract_id(record.slot_id)
            except Exception:
                pass
        return "slot-01"

    def _resolve_terminal_path(self, slot_id: str) -> str:
        if bool(getattr(self._env, "verification_use_template", False)):
            template_slot = str(getattr(self._env, "verification_template_slot_id", "template") or "template").strip()
            if str(slot_id or "").strip() == template_slot:
                verification_terminal = str(os.getenv("RUNNER_VERIFICATION_TEMPLATE_TERMINAL_PATH") or "").strip()
                if verification_terminal:
                    return str(Path(verification_terminal).expanduser().resolve())
                verification_root = str(os.getenv("RUNNER_VERIFICATION_TEMPLATE_ROOT") or "").strip()
                if verification_root:
                    return str((Path(verification_root).expanduser().resolve() / "terminal64.exe").resolve())
                configured = str(getattr(self._env, "template_terminal_path", "") or "").strip()
                if configured:
                    return str(Path(configured).expanduser().resolve())
                return str((Path(self._env.templates_root).resolve() / "terminal64.exe").resolve())
        if self._execution_adapter is not None:
            try:
                return str(self._execution_adapter.resolve_terminal_path(slot_id) or "")
            except Exception:
                pass
        base = (self._env.mt5_instances_dir or "").strip()
        if not base:
            base = str((Path(__file__).resolve().parents[2] / "engineer" / "slots").resolve())
        return str((Path(base) / slot_storage_id(slot_id) / "terminal64.exe").resolve())

    def _trace_path(self) -> Path | None:
        raw = str(os.getenv("RUNNER_VERIFICATION_TRACE_FILE") or "").strip()
        if not raw:
            return None
        try:
            return Path(raw).resolve()
        except Exception:
            return None

    def _write_trace(self, payload: dict[str, Any]) -> None:
        trace_path = self._trace_path()
        if trace_path is None:
            return
        try:
            trace_path.parent.mkdir(parents=True, exist_ok=True)
            trace_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
        except Exception:
            pass

    def _record_step(self, payload: dict[str, Any], step: str, status: str, *, started_at: float | None = None, **extra: Any) -> None:
        entry = {
            "step": str(step or "").strip(),
            "status": str(status or "").strip(),
            "at": time.time(),
        }
        if started_at is not None:
            entry["elapsed_ms"] = int(max(0.0, time.monotonic() - started_at) * 1000)
        for key, value in extra.items():
            if value is None:
                continue
            entry[key] = value
        steps = list(payload.get("steps") or [])
        steps.append(entry)
        payload["steps"] = steps[-100:]
        self._write_trace(payload)

    @contextmanager
    def _trace_step(self, payload: dict[str, Any], step: str, **extra: Any):
        started_at = time.monotonic()
        self._record_step(payload, step, "start", **extra)
        try:
            yield
        except Exception as exc:
            self._record_step(payload, step, "exception", started_at=started_at, error=str(exc)[:500])
            raise
        else:
            self._record_step(payload, step, "end", started_at=started_at)

    _FAILURE_PHASE_NEEDLES: tuple[str, ...] = (
        "_failed",
        "_timeout",
        "_invalid",
        "_unavailable",
        "_error",
        "exception",
        "dirty",
        "mismatch",
    )

    def _set_phase(self, payload: dict[str, Any], phase: str, **extra: Any) -> None:
        phase_norm = str(phase or "").strip()
        payload["phase"] = phase_norm
        payload["updated_at"] = time.time()
        for key, value in extra.items():
            if value is None:
                continue
            payload[key] = value
        self._write_trace(payload)

        # Mirror the phase to the logger so operators can correlate log + trace
        # without opening trace files. Failure-shaped phases are surfaced at
        # WARNING level; everything else is INFO.
        log_extra: dict[str, Any] = {
            "phase": phase_norm,
            "verification_id": payload.get("verification_id") or payload.get("request_id"),
            "account_id": payload.get("account_id"),
            "account_login": payload.get("account_login"),
            "broker": payload.get("broker"),
            "server": payload.get("server"),
            "slot_id": payload.get("slot_id"),
            "reason": payload.get("reason"),
        }
        for key in (
            "credential_state",
            "credential_state_reason",
            "verification_remaining_sec",
            "mt5_last_error",
            "terminal_template_error",
            "duration_ms",
        ):
            value = extra.get(key) if key in extra else payload.get(key)
            if value not in (None, ""):
                log_extra[key] = value
        log_extra = {k: v for k, v in log_extra.items() if v not in (None, "")}
        is_failure = any(needle in phase_norm.lower() for needle in self._FAILURE_PHASE_NEEDLES)
        if is_failure:
            log.warning("verification phase failure", extra=log_extra)
        else:
            log.info("verification phase", extra=log_extra)

    def _subprocess_enabled(self) -> bool:
        if self._interactive_consumer:
            return False
        raw = str(os.getenv("RUNNER_VERIFICATION_SUBPROCESS_ENABLED") or "").strip().lower()
        if raw:
            return raw in {"1", "true", "yes", "on"}
        return bool(getattr(self._env, "verification_subprocess_enabled", True))

    def _warm_attach_enabled(self) -> bool:
        raw = str(os.getenv("RUNNER_VERIFICATION_WARM_ATTACH_ENABLED") or "").strip().lower()
        if raw:
            return raw in {"1", "true", "yes", "on"}
        return bool(getattr(self._env, "verification_warm_attach_enabled", True))

    def _log_fast_path_enabled(self) -> bool:
        raw = str(os.getenv("RUNNER_VERIFICATION_LOG_FAST_PATH_ENABLED") or "").strip().lower()
        if raw:
            return raw in {"1", "true", "yes", "on"}
        return True

    def _verification_work_dir(self) -> Path:
        root = (self._env.storage_dir / "verification_subprocess").resolve()
        root.mkdir(parents=True, exist_ok=True)
        return root

    @staticmethod
    def _bundle_deadline_at(bundle: dict[str, Any]) -> float:
        for key in ("verification_deadline_at", "hard_deadline_at", "deadline_at"):
            try:
                value = float(bundle.get(key) or 0.0)
            except Exception:
                value = 0.0
            if value > 0.0:
                return value
        return 0.0

    @staticmethod
    def _deadline_remaining_sec(deadline_at: float, *, default_sec: float) -> float:
        if deadline_at <= 0.0:
            return max(0.0, float(default_sec))
        return max(0.0, float(deadline_at) - time.time())

    @staticmethod
    def _template_terminal_error(templates_root: str | Path | None) -> str:
        raw = str(templates_root or "").strip()
        if not raw:
            return "terminal_template_invalid:TEMPLATES_ROOT_missing"
        root = Path(raw).expanduser()
        if not root.is_absolute():
            root = (Path.cwd() / root).resolve()
        if not root.is_dir():
            return f"terminal_template_invalid:TEMPLATES_ROOT_missing:{root}"
        if not (root / "terminal64.exe").is_file():
            return f"terminal_template_invalid:terminal64.exe_missing:{root}"
        return ""

    @staticmethod
    def _build_subprocess_code() -> str:
        return r"""
import json
import os
import sys
from pathlib import Path

payload_path = Path(sys.argv[1])
bundle = json.loads(payload_path.read_text(encoding='utf-8'))
os.environ['RUNNER_VERIFICATION_SUBPROCESS_ENABLED'] = '0'

from runner.app.shared.config import RunnerEnv, load_env
from runner.control_plane.verification import AccountVerifier
from runner.mt5_adapter.worker_managed import WorkerManagedMT5Adapter

load_env()
env = RunnerEnv()
verifier = AccountVerifier(env, execution_adapter=WorkerManagedMT5Adapter(env), slot_manager=None)
result = verifier.verify(bundle)
sys.stdout.write(json.dumps(result, ensure_ascii=False))
"""

    def _verify_in_subprocess(self, bundle: dict[str, Any]) -> dict[str, Any]:
        work_dir = self._verification_work_dir()
        suffix = uuid.uuid4().hex
        payload_path = work_dir / f"{suffix}.json"
        trace_path = work_dir / f"{suffix}.trace.json"
        payload_path.write_text(json.dumps(bundle, ensure_ascii=False, indent=2), encoding="utf-8")
        trace_path.write_text("{}", encoding="utf-8")

        child_env = dict(os.environ)
        child_env["RUNNER_VERIFICATION_SUBPROCESS_ENABLED"] = "0"
        child_env["RUNNER_VERIFICATION_TRACE_FILE"] = str(trace_path)
        configured_timeout = max(1.0, float(getattr(self._env, "verification_subprocess_timeout_sec", 10.0) or 10.0))
        configured_timeout = min(
            configured_timeout,
            max(1.0, float(getattr(self._env, "verification_subprocess_timeout_cap_sec", configured_timeout) or configured_timeout)),
        )
        try:
            bundle_timeout = float(bundle.get("verification_subprocess_timeout_sec") or 0.0)
        except Exception:
            bundle_timeout = 0.0
        if bundle_timeout > 0.0:
            configured_timeout = min(configured_timeout, max(1.0, bundle_timeout))
        deadline_at = self._bundle_deadline_at(bundle)
        remaining_sec = self._deadline_remaining_sec(deadline_at, default_sec=configured_timeout)
        if deadline_at > 0.0 and remaining_sec < 1.0:
            slot_id = self._select_slot_id(bundle)
            return {
                "account_id": str(bundle.get("account_id") or ""),
                "slot_id": slot_contract_id(slot_id),
                "runner_id": self._env.node_id,
                "broker": str(bundle.get("broker") or ""),
                "server": str((bundle.get("account") or {}).get("server") or bundle.get("server") or ""),
                "login": str((bundle.get("account") or {}).get("login") or bundle.get("login") or ""),
                "verified": False,
                "reason": "verification_hard_timeout",
                "phase": "verification_hard_timeout",
                "verification_deadline_at": deadline_at,
                "verification_remaining_sec": remaining_sec,
            }
        timeout_sec = min(configured_timeout, remaining_sec)

        try:
            completed = subprocess.run(
                [sys.executable, "-c", self._build_subprocess_code(), str(payload_path)],
                cwd=str(Path(__file__).resolve().parents[2]),
                env=child_env,
                capture_output=True,
                text=True,
                timeout=timeout_sec,
                check=False,
            )
        except subprocess.TimeoutExpired:
            _clear_dead_verification_init_lock(self._env)
            terminal_path = str(bundle.get("terminal_path") or self._resolve_terminal_path(self._select_slot_id(bundle)) or "").strip()
            slot_id = self._select_slot_id(bundle)
            try:
                trace_payload = json.loads(trace_path.read_text(encoding="utf-8"))
            except Exception:
                trace_payload = {}
            last_phase = str(trace_payload.get("phase") or "").strip() if isinstance(trace_payload, dict) else ""
            trace_updated_at = trace_payload.get("updated_at") if isinstance(trace_payload, dict) else None
            timeout_payload = dict(trace_payload) if isinstance(trace_payload, dict) else {}
            timeout_payload.update(
                {
                    "phase": "verification_subprocess_timeout",
                    "subprocess_timeout_sec": timeout_sec,
                    "subprocess_timeout_last_phase": last_phase,
                    "subprocess_timeout_trace_updated_at": trace_updated_at,
                    "subprocess_timeout_child_killed": True,
                    "updated_at": time.time(),
                }
            )
            try:
                trace_path.write_text(json.dumps(timeout_payload, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
            except Exception:
                pass
            return {
                "account_id": str(bundle.get("account_id") or ""),
                "slot_id": slot_contract_id(slot_id),
                "runner_id": self._env.node_id,
                "broker": str(bundle.get("broker") or ""),
                "server": str((bundle.get("account") or {}).get("server") or bundle.get("server") or ""),
                "login": str((bundle.get("account") or {}).get("login") or bundle.get("login") or ""),
                "verified": False,
                "reason": "verification_subprocess_timeout",
                "terminal_path": terminal_path,
                "phase": "verification_subprocess_timeout",
                "subprocess_timeout_last_phase": last_phase,
                "subprocess_timeout_sec": timeout_sec,
                "subprocess_timeout_child_killed": True,
            }

        stdout = str(completed.stdout or "").strip()
        stderr = str(completed.stderr or "").strip()
        if not stdout:
            result = {
                "account_id": str(bundle.get("account_id") or ""),
                "slot_id": slot_contract_id(self._select_slot_id(bundle)),
                "runner_id": self._env.node_id,
                "broker": str(bundle.get("broker") or ""),
                "server": str((bundle.get("account") or {}).get("server") or bundle.get("server") or ""),
                "login": str((bundle.get("account") or {}).get("login") or bundle.get("login") or ""),
                "verified": False,
                "reason": f"verification_subprocess_exit_{completed.returncode}",
                "phase": "verification_subprocess_failed",
            }
            if stderr:
                result["stderr"] = stderr
        else:
            try:
                parsed = json.loads(stdout)
            except Exception:
                parsed = {
                    "account_id": str(bundle.get("account_id") or ""),
                    "slot_id": slot_contract_id(self._select_slot_id(bundle)),
                    "runner_id": self._env.node_id,
                    "verified": False,
                    "reason": "verification_subprocess_invalid_json",
                    "phase": "verification_subprocess_failed",
                    "stdout": stdout[:500],
                }
                if stderr:
                    parsed["stderr"] = stderr
            result = dict(parsed) if isinstance(parsed, dict) else {}

        try:
            trace_payload = json.loads(trace_path.read_text(encoding="utf-8"))
        except Exception:
            trace_payload = {}
        if isinstance(trace_payload, dict) and trace_payload:
            for key in ("phase", "updated_at", "mt5_last_error", "config_path", "terminal_path"):
                if key not in result and trace_payload.get(key) is not None:
                    result[key] = trace_payload.get(key)
        return result

    @staticmethod
    def _stringify_mt5_error(raw: Any) -> str:
        if raw in (None, "", ()):
            return ""
        try:
            if isinstance(raw, (tuple, list)) and len(raw) >= 2:
                return f"{raw[0]}:{raw[1]}"
        except Exception:
            pass
        return str(raw)

    def _template_verification_enabled(self, slot_id: str = "") -> bool:
        if not bool(getattr(self._env, "verification_use_template", False)):
            return False
        if not str(slot_id or "").strip():
            return True
        template_slot = str(getattr(self._env, "verification_template_slot_id", "template") or "template").strip().lower()
        return str(slot_id or "").strip().lower() == template_slot

    def _template_no_kill_enabled(self) -> bool:
        return bool(getattr(self._env, "template_verification_no_kill", True))

    def _verify_template_no_kill(
        self,
        *,
        account_id: str,
        login: str,
        password: str,
        server: str,
        broker: str,
        slot_id: str,
        terminal_path: str,
        deadline_at: float = 0.0,
    ) -> dict[str, Any]:
        profile_id = account_id or login or "template-verification"
        storage_slot_id = slot_storage_id(slot_id)
        slot_dir = str(Path(terminal_path).resolve().parent)
        payload = {
            "account_id": account_id,
            "slot_id": slot_contract_id(slot_id),
            "runner_id": self._env.node_id,
            "broker": broker,
            "server": server,
            "login": login,
            "verified": False,
            "reason": "",
            "terminal_path": terminal_path,
            "phase": "template_no_kill_pending",
            "verification_method": "template_mt5_api_no_kill",
            "template_no_kill": True,
        }
        self._set_phase(payload, "template_no_kill_pending")
        if mt5 is None:
            payload["reason"] = "mt5_library_unavailable"
            self._set_phase(payload, "mt5_library_unavailable")
            return payload

        template_error = self._template_terminal_error(Path(terminal_path).resolve().parent)
        if template_error:
            payload["reason"] = template_error
            self._set_phase(payload, "terminal_template_invalid", terminal_template_error=template_error)
            return payload
        # Template verification may carry a previous or freshly hydrated
        # credential config. That is unsafe for runtime START_BOT, but valid
        # for the dedicated verification lane because the backend bundle is
        # the credential source and no runtime slot is bound here.
        credential_state = detect_dirty_mt5_credential_state(
            Path(slot_dir) / "config" / "config.ini",
            runtime_slot=False,
        )
        if credential_state.is_dirty:
            payload["reason"] = "mt5_dirty_credential_state"
            self._set_phase(
                payload,
                "mt5_dirty_credential_state",
                credential_state=credential_state.status,
                credential_state_reason=credential_state.reason,
            )
            return payload

        def remaining(default_sec: float, *, min_required_sec: float = 0.5, phase: str = "verification_hard_timeout") -> float | None:
            value = self._deadline_remaining_sec(deadline_at, default_sec=default_sec)
            if deadline_at > 0.0 and value < min_required_sec:
                payload["reason"] = "verification_hard_timeout"
                self._set_phase(payload, phase, verification_deadline_at=deadline_at, verification_remaining_sec=value)
                return None
            return max(min_required_sec, min(float(default_sec), value))

        lock_context = None
        try:
            lock_timeout_default = min(1.0, max(0.2, float(getattr(self._env, "template_terminal_lock_timeout_sec", 7.0) or 7.0)))
            lock_timeout_value = remaining(
                lock_timeout_default,
                min_required_sec=0.2,
                phase="verification_hard_timeout_before_template_lock",
            )
            if lock_timeout_value is None:
                return payload
            self._set_phase(payload, "template_terminal_lock_wait", template_terminal_lock_timeout_sec=lock_timeout_value)
            lock_context = _template_terminal_lock(
                self._env,
                terminal_path,
                timeout_sec=lock_timeout_value,
                stale_sec=float(getattr(self._env, "template_terminal_lock_stale_sec", 120.0) or 120.0),
            )
            lock_path = lock_context.__enter__()
            self._set_phase(payload, "template_terminal_lock_acquired", template_terminal_lock_path=lock_path)
            config_path = str((Path(slot_dir) / "config" / "config.ini").resolve())
            terminal_was_running = _terminal_running(terminal_path)
            payload["terminal_running_before"] = terminal_was_running
            init_default_sec = (
                min(2.0, float(getattr(self._env, "verification_warm_attach_timeout_sec", 3.0) or 3.0))
                if terminal_was_running
                else min(5.0, float(getattr(self._env, "verification_mt5_init_timeout_sec", self._env.mt5_boot_timeout_sec) or self._env.mt5_boot_timeout_sec))
            )
            init_timeout_value = remaining(init_default_sec, min_required_sec=0.5, phase="verification_hard_timeout_before_template_init")
            if init_timeout_value is None:
                return payload
            self._set_phase(
                payload,
                "template_mt5_initialize",
                config_path=config_path,
                terminal_running=terminal_was_running,
                mt5_init_timeout_sec=init_timeout_value,
            )
            with self._trace_step(
                payload,
                "template_mt5_initialize_no_kill",
                terminal_running=terminal_was_running,
                timeout_sec=init_timeout_value,
            ):
                initialized = _safe_mt5_init_with_retry(
                    terminal_path=terminal_path,
                    slot_dir=slot_dir,
                    timeout_sec=init_timeout_value,
                    config_path=config_path,
                    log=log,
                    boot_wait_sec=0.0 if terminal_was_running else self._env.mt5_init_boot_wait_sec,
                    max_retries=0,
                    kill_terminal_on_retry=False,
                    cleanup_on_ipc_retry=False,
                    spawn_terminal=not terminal_was_running,
                    login=login,
                    password=password,
                    server=server,
                )
            if not initialized:
                last_error = self._stringify_mt5_error(mt5.last_error() if mt5 is not None else None)
                payload["reason"] = f"terminal_initialize_failed:{last_error}" if last_error else "terminal_initialize_failed"
                self._set_phase(payload, "mt5_initialize_failed", mt5_last_error=last_error)
                return payload

            configured_login_timeout_sec = min(3.0, max(1.0, float(getattr(self._env, "mt5_login_timeout_sec", self._env.mt5_boot_timeout_sec))))
            login_timeout_value = remaining(configured_login_timeout_sec, min_required_sec=1.0, phase="verification_hard_timeout_before_template_login")
            if login_timeout_value is None:
                return payload
            self._set_phase(payload, "mt5_login", login_timeout_sec=login_timeout_value)
            with self._trace_step(payload, "template_mt5_login_no_kill", login_timeout_sec=login_timeout_value):
                ok_login, why_login = mt5_login_with_timeout(
                    mt5,
                    int(login),
                    password,
                    server,
                    login_timeout_value,
                    log,
                    storage_slot_id,
                    profile_id,
                )
            if not ok_login:
                payload["reason"] = why_login or "mt5_login_failed"
                last_error = self._stringify_mt5_error(mt5.last_error() if mt5 is not None else None)
                self._set_phase(payload, "mt5_login_failed", mt5_last_error=last_error)
                return payload

            self._set_phase(payload, "verify_login_session")
            with self._trace_step(payload, "template_verify_login_session_no_kill"):
                ok_verify, why_verify = verify_login_session(
                    mt5,
                    int(login),
                    server,
                    log,
                    storage_slot_id,
                    profile_id,
                )
            if not ok_verify:
                payload["reason"] = why_verify or "mt5_verify_failed"
                self._set_phase(payload, "verify_login_failed")
                return payload

            payload["verified"] = True
            payload["reason"] = "ok"
            with self._trace_step(payload, "account_info"):
                account_info = mt5.account_info()
            with self._trace_step(payload, "terminal_info"):
                terminal_info = mt5.terminal_info()
            if account_info is not None:
                try:
                    payload["account_info"] = account_info._asdict()
                except Exception:
                    payload["account_info"] = {}
            if terminal_info is not None:
                try:
                    payload["terminal_info"] = terminal_info._asdict()
                except Exception:
                    payload["terminal_info"] = {}
            self._set_phase(payload, "verified")
            return payload
        except Exception as exc:
            payload["reason"] = str(exc) or "template_verification_failed"
            if str(exc) == "template_terminal_lock_timeout":
                payload["reason"] = "template_terminal_lock_timeout"
                self._set_phase(payload, "template_terminal_lock_timeout")
            else:
                self._set_phase(payload, "exception")
            return payload
        finally:
            self._write_trace(payload)
            try:
                if mt5 is not None:
                    mt5.shutdown()
            except Exception:
                pass
            if lock_context is not None:
                try:
                    lock_context.__exit__(None, None, None)
                except Exception:
                    pass

    def _verify_with_runtime_bootstrap(
        self,
        *,
        account_id: str,
        login: str,
        password: str,
        server: str,
        broker: str,
        slot_id: str,
        terminal_path: str,
        deadline_at: float = 0.0,
    ) -> dict[str, Any]:
        profile_id = account_id or login or "verification"
        storage_slot_id = slot_storage_id(slot_id)
        slot_dir = str(Path(terminal_path).resolve().parent)
        payload = {
            "account_id": account_id,
            "slot_id": slot_contract_id(slot_id),
            "runner_id": self._env.node_id,
            "broker": broker,
            "server": server,
            "login": login,
            "verified": False,
            "reason": "",
            "terminal_path": terminal_path,
            "phase": "bootstrap_pending",
        }
        self._set_phase(payload, "bootstrap_pending")
        if mt5 is None:
            payload["reason"] = "mt5_library_unavailable"
            self._set_phase(payload, "mt5_library_unavailable")
            return payload
        if self._template_verification_enabled(slot_id) and self._template_no_kill_enabled():
            return self._verify_template_no_kill(
                account_id=account_id,
                login=login,
                password=password,
                server=server,
                broker=broker,
                slot_id=slot_id,
                terminal_path=terminal_path,
                deadline_at=deadline_at,
            )

        def remaining(default_sec: float, *, min_required_sec: float = 0.5, phase: str = "verification_hard_timeout") -> float | None:
            value = self._deadline_remaining_sec(deadline_at, default_sec=default_sec)
            if deadline_at > 0.0 and value < min_required_sec:
                payload["reason"] = "verification_hard_timeout"
                self._set_phase(payload, phase, verification_deadline_at=deadline_at, verification_remaining_sec=value)
                return None
            return max(min_required_sec, min(float(default_sec), value))

        try:
            config_path = str((Path(slot_dir) / "config" / "config.ini").resolve())
            # Same verification-only credential context as the no-kill path:
            # keep blocking password-empty autologin state, but do not treat a
            # hydrated verification password as stale runtime slot state.
            credential_state = detect_dirty_mt5_credential_state(config_path, runtime_slot=False)
            if credential_state.is_dirty:
                payload["reason"] = "mt5_dirty_credential_state"
                self._set_phase(
                    payload,
                    "mt5_dirty_credential_state",
                    credential_state=credential_state.status,
                    credential_state_reason=credential_state.reason,
                )
                return payload
            configured_init_timeout_sec = max(
                float(self._env.mt5_boot_timeout_sec),
                float(getattr(self._env, "verification_mt5_init_timeout_sec", self._env.mt5_boot_timeout_sec)),
            )
            init_timeout_value = remaining(configured_init_timeout_sec, phase="verification_hard_timeout_before_mt5_init")
            if init_timeout_value is None:
                return payload
            init_timeout_sec = init_timeout_value
            init_retry_count = max(0, int(getattr(self._env, "verification_mt5_init_retry_count", 1)))
            lock_timeout_value = remaining(init_timeout_sec, min_required_sec=1.0, phase="verification_hard_timeout_before_mt5_lock")
            if lock_timeout_value is None:
                return payload
            lock_timeout_sec = lock_timeout_value
            self._set_phase(
                payload,
                "mt5_init_lock_wait",
                mt5_init_lock_timeout_sec=lock_timeout_sec,
                mt5_init_timeout_sec=init_timeout_sec,
                mt5_init_retry_count=init_retry_count,
            )
            try:
                with _verification_mt5_init_lock(self._env, timeout_sec=lock_timeout_sec) as lock_path:
                    self._set_phase(payload, "mt5_init_lock_acquired", mt5_init_lock_path=lock_path)
                    terminal_was_running = _terminal_running(terminal_path)
                    template_reset_mode = self._template_verification_enabled(slot_id) and not self._template_no_kill_enabled()
                    log_fast_path = self._log_fast_path_enabled() and bool(login and password and server)
                    warm_attach = terminal_was_running and self._warm_attach_enabled() and not template_reset_mode
                    initialized = False
                    warm_attach_timeout_sec = min(
                        init_timeout_sec,
                        max(1.0, float(getattr(self._env, "verification_warm_attach_timeout_sec", 5.0) or 5.0)),
                    )
                    if terminal_was_running and log_fast_path and warm_attach:
                        self._set_phase(payload, "warm_attach_preferred_over_terminal_log_fast_path", terminal_running=True)
                    elif terminal_was_running and log_fast_path:
                        self._set_phase(payload, "warm_attach_disabled_for_terminal_log_fast_path", terminal_running=True)
                    elif terminal_was_running and not warm_attach:
                        self._set_phase(payload, "warm_attach_skipped", terminal_running=True)
                    # A sanitized package may show MT5's first-run Open an
                    # Account wizard if launched path-only. Verification must
                    # attach through the owning worker terminal with runtime
                    # credentials, then verify terminal_info/account_info,
                    # instead of waiting for or clicking through MT5 UI.
                    if warm_attach and login and password and server:
                        self._set_phase(
                            payload,
                            "mt5_initialize",
                            config_path=config_path,
                            mt5_init_mode="warm_attach_direct_credentials_then_login",
                        )
                        with self._trace_step(
                            payload,
                            "mt5_initialize_warm_attach_direct_credentials",
                            terminal_running=True,
                            timeout_sec=warm_attach_timeout_sec,
                        ):
                            initialized = _safe_mt5_init_with_retry(
                                terminal_path=terminal_path,
                                slot_dir=slot_dir,
                                timeout_sec=warm_attach_timeout_sec,
                                config_path=config_path,
                                log=log,
                                boot_wait_sec=self._env.mt5_init_boot_wait_sec,
                                max_retries=0,
                                kill_terminal_on_retry=False,
                                spawn_terminal=False,
                                login=login,
                                password=password,
                                server=server,
                            )
                        if not initialized:
                            direct_error = self._stringify_mt5_error(mt5.last_error() if mt5 is not None else None)
                            self._set_phase(payload, "warm_attach_direct_credentials_failed", mt5_last_error=direct_error)
                    elif warm_attach:
                        payload["reason"] = "missing_mt5_credentials"
                        self._set_phase(payload, "missing_mt5_credentials")
                        return payload

                    if not initialized:
                        template_error = self._template_terminal_error(self._env.templates_root)
                        if template_error:
                            payload["reason"] = template_error
                            self._set_phase(payload, "terminal_template_invalid", terminal_template_error=template_error)
                            return payload
                        cold_boot_reason = "terminal_missing"
                        if terminal_was_running:
                            if warm_attach:
                                cold_boot_reason = "warm_attach_failed"
                            else:
                                cold_boot_reason = "warm_attach_disabled"
                        if log_fast_path:
                            old_terminal_pids = _slot_terminal_process_ids(slot_dir, terminal_path)
                            self._set_phase(
                                payload,
                                "slot_cleanup_start",
                                cleanup_mode="terminal_log_fast_path",
                                terminal_running=terminal_was_running,
                                old_terminal_pids=old_terminal_pids,
                                recycle_reason=cold_boot_reason,
                                recycle_component="AccountVerifier.verify",
                            )
                            with self._trace_step(
                                payload,
                                "slot_cleanup_runtime_fast",
                                terminal_running=terminal_was_running,
                                old_terminal_pids=old_terminal_pids,
                                recycle_reason=cold_boot_reason,
                                recycle_component="AccountVerifier.verify",
                            ):
                                try:
                                    kill_existing_terminal(slot_dir)
                                except Exception:
                                    pass
                                try:
                                    clear_slot_execution_artifacts(self._env, slot_id)
                                except Exception:
                                    pass
                            init_timeout_value = remaining(configured_init_timeout_sec, phase="verification_hard_timeout_before_spawn")
                            if init_timeout_value is None:
                                return payload
                            init_timeout_sec = init_timeout_value
                            self._set_phase(payload, "slot_cleanup_end", cleanup_mode="terminal_log_fast_path")
                            self._set_phase(payload, "prepare_terminal_log_fast_path")
                            with self._trace_step(payload, "prepare_terminal_log_fast_path"):
                                prepare_terminal_log_verification_slot(
                                    terminal_path,
                                    login=login,
                                    password=password,
                                    server=server,
                                    templates_root=self._env.templates_root,
                                )
                        else:
                            self._set_phase(payload, "slot_cleanup_start")
                            with self._trace_step(payload, "slot_cleanup_runtime"):
                                self._cleanup_slot_runtime(slot_id=slot_id, terminal_path=terminal_path)
                            init_timeout_value = remaining(configured_init_timeout_sec, phase="verification_hard_timeout_before_spawn")
                            if init_timeout_value is None:
                                return payload
                            init_timeout_sec = init_timeout_value
                            self._set_phase(payload, "slot_cleanup_end")
                            self._set_phase(payload, "prepare_files")
                            with self._trace_step(payload, "prepare_files"):
                                prepare_files(
                                    slot_dir=slot_dir,
                                    login=int(login),
                                    password=password,
                                    server=server,
                                    templates_root=self._env.templates_root,
                                    runtime_log=log,
                                    profile_id=profile_id,
                                    slot_id=storage_slot_id,
                                )
                            self._set_phase(payload, "sanitize_verification_slot")
                            with self._trace_step(payload, "sanitize_verification_slot"):
                                sanitize_slot_for_verification(
                                    terminal_path,
                                    server=server,
                                    templates_root=self._env.templates_root,
                                )
                                write_common_login_ini(
                                    terminal_path,
                                    login=login,
                                    password=password,
                                    server=server,
                                    autoconnect=True,
                                    experts_enabled=False,
                                )
                        if self._log_fast_path_enabled() and login and password and server:
                            log_timeout_value = remaining(
                                min(
                                    max(1.0, float(getattr(self._env, "verification_terminal_log_timeout_sec", 20.0) or 20.0)),
                                    init_timeout_sec,
                                ),
                                min_required_sec=1.0,
                                phase="verification_hard_timeout_before_terminal_log_wait",
                            )
                            if log_timeout_value is None:
                                return payload
                            log_offset = _terminal_log_offset(slot_dir)
                            self._set_phase(
                                payload,
                                "terminal_log_fast_path_spawn",
                                config_path=config_path,
                                terminal_log_offset=log_offset,
                                terminal_log_timeout_sec=log_timeout_value,
                            )
                            spawned = _spawn_mt5_subprocess(
                                terminal_path,
                                slot_dir,
                                config_path,
                                log,
                                login=login,
                                password=password,
                                server=server,
                            )
                            payload["new_terminal_pids"] = _slot_terminal_process_ids(slot_dir, terminal_path)
                            if spawned:
                                self._set_phase(payload, "terminal_log_fast_path_wait")
                                status, line, elapsed_ms = _wait_for_terminal_login_log(
                                    slot_dir=slot_dir,
                                    login=login,
                                    server=server,
                                    offset=log_offset,
                                    timeout_sec=log_timeout_value,
                                )
                                payload["terminal_log_elapsed_ms"] = elapsed_ms
                                payload["terminal_process_ids"] = _slot_terminal_process_ids(slot_dir, terminal_path)
                                if status == "authorized":
                                    payload["verified"] = True
                                    payload["reason"] = "ok"
                                    payload["verification_method"] = "terminal_log"
                                    self._set_phase(payload, "verified", terminal_log_line=line)
                                    return payload
                                if status == "auth_failed":
                                    payload["reason"] = "login_returned_false"
                                    payload["verification_method"] = "terminal_log"
                                    self._set_phase(payload, "mt5_login_failed", terminal_log_line=line)
                                    return payload
                                payload["reason"] = "terminal_log_verification_timeout"
                                payload["verification_method"] = "terminal_log"
                                self._set_phase(
                                    payload,
                                    "terminal_log_verification_timeout",
                                    terminal_log_elapsed_ms=elapsed_ms,
                                )
                                return payload
                            else:
                                payload["reason"] = "terminal_log_fast_path_spawn_failed"
                                payload["verification_method"] = "terminal_log"
                                self._set_phase(payload, "terminal_log_fast_path_spawn_failed")
                                return payload
                        self._set_phase(payload, "mt5_initialize", config_path=config_path, mt5_init_mode="spawn_then_login")
                        with self._trace_step(payload, "mt5_initialize_spawn_then_login", terminal_running=_terminal_running(terminal_path)):
                            initialized = _safe_mt5_init_with_retry(
                                terminal_path=terminal_path,
                                slot_dir=slot_dir,
                                timeout_sec=init_timeout_sec,
                                config_path=config_path,
                                log=log,
                                boot_wait_sec=self._env.mt5_init_boot_wait_sec,
                                max_retries=init_retry_count,
                                kill_terminal_on_retry=False,
                                cleanup_on_ipc_retry=False,
                                spawn_terminal=True,
                                login=login,
                                password=password,
                                server=server,
                            )
                    if not initialized:
                        last_error = self._stringify_mt5_error(mt5.last_error() if mt5 is not None else None)
                        payload["reason"] = f"terminal_initialize_failed:{last_error}" if last_error else "terminal_initialize_failed"
                        self._set_phase(payload, "mt5_initialize_failed", mt5_last_error=last_error)
                        return payload
                    configured_login_timeout_sec = max(1.0, float(getattr(self._env, "mt5_login_timeout_sec", self._env.mt5_boot_timeout_sec)))
                    login_timeout_value = remaining(configured_login_timeout_sec, min_required_sec=1.0, phase="verification_hard_timeout_before_login")
                    if login_timeout_value is None:
                        return payload
                    login_timeout_sec = login_timeout_value
                    self._set_phase(payload, "mt5_login", login_timeout_sec=login_timeout_sec)
                    with self._trace_step(payload, "mt5_login", login_timeout_sec=login_timeout_sec):
                        ok_login, why_login = mt5_login_with_timeout(
                            mt5,
                            int(login),
                            password,
                            server,
                            login_timeout_sec,
                            log,
                            storage_slot_id,
                            profile_id,
                        )
                    if not ok_login:
                        payload["reason"] = why_login or "mt5_login_failed"
                        last_error = self._stringify_mt5_error(mt5.last_error() if mt5 is not None else None)
                        self._set_phase(payload, "mt5_login_failed", mt5_last_error=last_error)
                        return payload
                    self._set_phase(payload, "verify_login_session")
                    with self._trace_step(payload, "verify_login_session"):
                        ok_verify, why_verify = verify_login_session(
                            mt5,
                            int(login),
                            server,
                            log,
                            storage_slot_id,
                            profile_id,
                        )
                    if not ok_verify:
                        payload["reason"] = why_verify or "mt5_verify_failed"
                        self._set_phase(payload, "verify_login_failed")
                        return payload
            except TimeoutError:
                payload["reason"] = "verification_mt5_init_lock_timeout"
                self._set_phase(payload, "mt5_init_lock_timeout")
                return payload
            self._set_phase(payload, "broker_wait")
            broker_timeout_value = remaining(float(self._env.mt5_connect_timeout_sec), min_required_sec=0.5, phase="verification_hard_timeout_before_broker_wait")
            if broker_timeout_value is None:
                return payload
            with self._trace_step(payload, "broker_wait", timeout_sec=broker_timeout_value):
                connected = _wait_for_broker_connection(
                    profile_id=profile_id,
                    slot_id=storage_slot_id,
                    slot_dir=slot_dir,
                    timeout_sec=broker_timeout_value,
                    log=log,
                )
            if not connected:
                payload["reason"] = "broker_connection_timeout"
                self._set_phase(payload, "broker_wait_failed")
                return payload
            payload["verified"] = True
            payload["reason"] = "ok"
            with self._trace_step(payload, "account_info"):
                account_info = mt5.account_info()
            with self._trace_step(payload, "terminal_info"):
                terminal_info = mt5.terminal_info()
            if account_info is not None:
                try:
                    payload["account_info"] = account_info._asdict()
                except Exception:
                    payload["account_info"] = {}
            if terminal_info is not None:
                try:
                    payload["terminal_info"] = terminal_info._asdict()
                except Exception:
                    payload["terminal_info"] = {}
            self._set_phase(payload, "verified")
            return payload
        except Exception as exc:
            payload["reason"] = str(exc) or "verification_bootstrap_failed"
            self._set_phase(payload, "exception")
            return payload
        finally:
            self._write_trace(payload)
            try:
                if mt5 is not None:
                    mt5.shutdown()
            except Exception:
                pass

    def _cleanup_slot_runtime(self, *, slot_id: str, terminal_path: str) -> None:
        slot_root = str(Path(terminal_path).resolve().parent)
        try:
            kill_existing_terminal(slot_root)
        except Exception:
            pass
        try:
            sanitize_slot_for_warm_prewarm(
                str(Path(slot_root) / "terminal64.exe"),
                server=str(getattr(self._env, "mt5_warm_server", "") or "").strip(),
                templates_root=getattr(self._env, "templates_root", None),
            )
        except Exception:
            pass
        try:
            clear_slot_execution_artifacts(self._env, slot_id)
        except Exception:
            pass

    def verify(self, bundle: dict[str, Any]) -> dict[str, Any]:
        account = dict(bundle.get("account") or bundle.get("bundle") or bundle)
        account_id = str(account.get("account_id") or bundle.get("account_id") or "").strip()
        login = str(account.get("login") or "").strip()
        password = str(account.get("password") or "").strip()
        server = str(account.get("server") or "").strip()
        broker = str(account.get("broker") or bundle.get("broker") or "").strip()
        slot_id = self._select_slot_id(bundle)
        terminal_path = self._resolve_terminal_path(slot_id)

        payload = {
            "account_id": account_id,
            "slot_id": slot_contract_id(slot_id),
            "runner_id": self._env.node_id,
            "broker": broker,
            "server": server,
            "login": login,
            "verified": False,
            "reason": "",
            "terminal_path": terminal_path,
        }
        if not login or not password or not server:
            payload["reason"] = "missing_mt5_credentials"
            payload["phase"] = "missing_mt5_credentials"
            return payload
        if self._subprocess_enabled():
            return self._verify_in_subprocess(bundle)
        return self._verify_with_runtime_bootstrap(
            account_id=account_id,
            login=login,
            password=password,
            server=server,
            broker=broker,
            slot_id=slot_id,
            terminal_path=terminal_path,
            deadline_at=self._bundle_deadline_at(bundle),
        )
