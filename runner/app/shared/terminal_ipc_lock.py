from __future__ import annotations

import json
import os
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any

try:
    import psutil
except ImportError:  # pragma: no cover - psutil is available in production
    psutil = None

try:
    from runner.app.shared.event_contract import normalize_slot_id
except Exception:
    from shared.event_contract import normalize_slot_id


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


def _owner_pid(lock_path: Path) -> int:
    try:
        payload = json.loads(lock_path.read_text(encoding="utf-8"))
        return int(payload.get("pid") or 0) if isinstance(payload, dict) else 0
    except Exception:
        return 0


def slot_terminal_lock_path(env: Any, slot_id: str) -> Path:
    slot = normalize_slot_id(slot_id)
    return (env.storage_dir / "slot_terminal_locks" / f"{slot}.lock").resolve()


@contextmanager
def slot_terminal_ipc_lock(
    env: Any,
    slot_id: str,
    *,
    terminal_path: str = "",
    timeout_sec: float = 15.0,
    stale_sec: float = 300.0,
    poll_sec: float = 0.05,
):
    slot = normalize_slot_id(slot_id)
    if not slot:
        raise ValueError("slot_id_required")
    lock_path = slot_terminal_lock_path(env, slot)
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + max(0.0, float(timeout_sec))
    pid = os.getpid()
    payload = json.dumps(
        {
            "pid": pid,
            "slot_id": slot,
            "terminal_path": str(terminal_path or ""),
            "acquired_at": time.time(),
        },
        ensure_ascii=False,
    )
    acquired = False
    reentrant = False
    while True:
        try:
            fd = os.open(str(lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(payload)
            acquired = True
            break
        except FileExistsError:
            owner_pid = _owner_pid(lock_path)
            if owner_pid == pid:
                reentrant = True
                break
            try:
                stat = lock_path.stat()
                owner_dead = owner_pid > 0 and not _process_exists(owner_pid)
                stale = (time.time() - float(stat.st_mtime)) > max(15.0, float(stale_sec))
                if owner_dead or stale:
                    lock_path.unlink(missing_ok=True)
                    continue
            except OSError:
                pass
            if time.monotonic() >= deadline:
                raise TimeoutError(f"slot_terminal_lock_timeout:{slot}")
            time.sleep(max(0.02, float(poll_sec)))

    try:
        yield str(lock_path)
    finally:
        if acquired and not reentrant:
            try:
                lock_path.unlink(missing_ok=True)
            except OSError:
                pass
