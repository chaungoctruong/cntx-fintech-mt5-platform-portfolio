from __future__ import annotations

import time
from pathlib import Path
from typing import Any

try:
    import psutil
except ImportError:  # pragma: no cover - psutil is present on production runners.
    psutil = None

_PSUTIL_ERRORS = (
    (psutil.NoSuchProcess, psutil.AccessDenied, OSError) if psutil is not None else (OSError,)
)


def _require_psutil() -> None:
    if psutil is None:
        raise RuntimeError("psutil_required_for_exact_terminal_process_control")


def _resolved_key(path: str | Path) -> str:
    try:
        return str(Path(path).expanduser().resolve()).casefold()
    except Exception:
        return ""


def _terminal_processes_for_path(terminal_path: str | Path) -> list[Any]:
    _require_psutil()
    target = _resolved_key(terminal_path)
    if not target:
        return []
    matches: list[Any] = []
    for proc in psutil.process_iter(attrs=["pid", "name", "exe"]):
        try:
            if str(proc.info.get("name") or "").strip().casefold() != "terminal64.exe":
                continue
            exe = str(proc.info.get("exe") or "").strip()
            if exe and _resolved_key(exe) == target:
                matches.append(proc)
        except _PSUTIL_ERRORS:
            continue
        except Exception:
            continue
    return matches


def terminal_pids_for_path(terminal_path: str) -> list[int]:
    pids: list[int] = []
    for proc in _terminal_processes_for_path(terminal_path):
        try:
            pids.append(int(proc.pid))
        except Exception:
            continue
    return sorted(set(pids))


def kill_exact_terminal_path(terminal_path: str, timeout_sec: float = 3.0) -> list[int]:
    procs = _terminal_processes_for_path(terminal_path)
    killed: list[int] = []
    for proc in procs:
        try:
            killed.append(int(proc.pid))
            proc.terminate()
        except _PSUTIL_ERRORS:
            continue
        except Exception:
            continue

    deadline = time.monotonic() + max(0.2, float(timeout_sec or 0.0))
    for proc in procs:
        remaining = max(0.05, deadline - time.monotonic())
        try:
            proc.wait(timeout=remaining)
        except _PSUTIL_ERRORS:
            continue
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass
    return sorted(set(killed))


def assert_no_terminal_for_path(terminal_path: str) -> bool:
    return not terminal_pids_for_path(terminal_path)
