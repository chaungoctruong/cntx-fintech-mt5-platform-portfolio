from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any, Iterator


_ATOMIC_REPLACE_RETRIES = 8
_ATOMIC_REPLACE_RETRY_DELAY_SEC = 0.05


def write_json_atomic(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    for attempt in range(_ATOMIC_REPLACE_RETRIES + 1):
        try:
            tmp.replace(path)
            return
        except PermissionError:
            if attempt >= _ATOMIC_REPLACE_RETRIES:
                raise
            time.sleep(_ATOMIC_REPLACE_RETRY_DELAY_SEC * (attempt + 1))


def read_json(path: Path, *, deadline: float | None = None, poll_sec: float = 0.05) -> dict[str, Any]:
    while True:
        try:
            return json.loads(path.read_text(encoding="utf-8-sig"))
        except (PermissionError, json.JSONDecodeError):
            if deadline is None or time.time() >= deadline:
                raise
            time.sleep(max(0.01, float(poll_sec)))
        except UnicodeDecodeError:
            if deadline is None or time.time() >= deadline:
                raise
            time.sleep(max(0.01, float(poll_sec)))


def move_request_to_processing(path: Path) -> Path | None:
    if path.suffix == ".processing":
        return path if path.is_file() else None
    processing = path.with_suffix(".processing")
    try:
        path.replace(processing)
        return processing
    except FileNotFoundError:
        return None
    except PermissionError:
        return None
    except Exception:
        return None


def request_id_from_processing_path(path: Path) -> str:
    name = path.name
    if name.endswith(".processing"):
        return name[: -len(".processing")]
    return path.stem


def request_is_expired(request: dict[str, Any], *, now: float | None = None) -> bool:
    expires_at = float(request.get("expires_at") or 0.0)
    if expires_at <= 0.0:
        return False
    return float(now if now is not None else time.time()) >= expires_at


def iter_requests_for_worker(request_dir: Path, *, stale_processing_sec: float = 30.0) -> Iterator[Path]:
    now = time.time()
    for path in sorted(request_dir.glob("*.processing")):
        try:
            age_sec = max(0.0, now - path.stat().st_mtime)
        except Exception:
            age_sec = stale_processing_sec
        if age_sec >= max(1.0, float(stale_processing_sec)):
            yield path
    for path in sorted(request_dir.glob("*.json")):
        processing_path = move_request_to_processing(path)
        if processing_path is not None:
            yield processing_path


def remove_request_artifact(path: Path) -> None:
    try:
        path.unlink(missing_ok=True)
    except Exception:
        pass
