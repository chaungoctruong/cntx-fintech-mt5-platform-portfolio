from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any


def _read_json(path: Path) -> dict[str, Any]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}
    return dict(payload) if isinstance(payload, dict) else {}


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(payload, ensure_ascii=False, indent=2)
    last_error: OSError | None = None
    for attempt in range(8):
        tmp = path.with_name(f"{path.name}.{os.getpid()}.{time.time_ns()}.{attempt}.tmp")
        try:
            tmp.write_text(text, encoding="utf-8")
            tmp.replace(path)
            return
        except OSError as exc:
            last_error = exc
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
            if attempt >= 7:
                break
            time.sleep(0.05 * (attempt + 1))
    if last_error is not None:
        raise last_error


def _unlink_json(path: Path, *, attempts: int = 10, retry_sec: float = 0.05) -> bool:
    for attempt in range(max(1, int(attempts))):
        try:
            path.unlink(missing_ok=True)
            return True
        except FileNotFoundError:
            return True
        except OSError:
            if attempt >= max(1, int(attempts)) - 1:
                return False
            time.sleep(max(0.0, float(retry_sec)))
    return False


def request_path(env, job_id: str) -> Path:
    return env.interactive_verification_requests_dir() / f"{str(job_id or '').strip()}.json"


def response_path(env, job_id: str) -> Path:
    return env.interactive_verification_responses_dir() / f"{str(job_id or '').strip()}.json"


def write_verification_request(
    env,
    job_id: str,
    *,
    slot_id: str,
    account_id: str,
    trace_id: str = "",
    bundle: dict[str, Any] | None = None,
    source: str = "",
    target_session_id: int | None = None,
    expires_at: float | None = None,
) -> dict[str, Any]:
    now = time.time()
    payload = {
        "job_id": str(job_id or "").strip(),
        "slot_id": str(slot_id or "").strip(),
        "account_id": str(account_id or "").strip(),
        "trace_id": str(trace_id or "").strip(),
        "bundle": dict(bundle or {}),
        "source": str(source or "").strip(),
        "target_session_id": target_session_id,
        "requested_at": now,
        "updated_at": now,
        "expires_at": float(expires_at) if expires_at else None,
    }
    _write_json(request_path(env, job_id), payload)
    return payload


def load_verification_request(env, job_id: str) -> dict[str, Any]:
    return _read_json(request_path(env, job_id))


def update_verification_request(env, job_id: str, updates: dict[str, Any]) -> dict[str, Any]:
    payload = load_verification_request(env, job_id)
    if not payload:
        return {}
    payload.update(dict(updates or {}))
    payload["updated_at"] = time.time()
    _write_json(request_path(env, job_id), payload)
    return payload


def clear_verification_request(env, job_id: str) -> bool:
    return _unlink_json(request_path(env, job_id))


def list_pending_verification_requests(env) -> dict[str, dict[str, Any]]:
    payloads: dict[str, dict[str, Any]] = {}
    now = time.time()
    for path in sorted(env.interactive_verification_requests_dir().glob("*.json")):
        payload = _read_json(path)
        job_id = str(payload.get("job_id") or path.stem).strip()
        if not job_id:
            continue
        try:
            expires_at = float(payload.get("expires_at") or 0.0)
        except Exception:
            expires_at = 0.0
        if expires_at > 0.0 and now >= expires_at:
            _unlink_json(path)
            continue
        payload["job_id"] = job_id
        payloads[job_id] = payload
    return payloads


def write_verification_response(
    env,
    job_id: str,
    *,
    accepted: bool,
    result: dict[str, Any] | None = None,
    error: str = "",
    current_session_id: int | None = None,
    target_session_id: int | None = None,
) -> dict[str, Any]:
    payload = {
        "job_id": str(job_id or "").strip(),
        "accepted": bool(accepted),
        "result": dict(result or {}),
        "error": str(error or "").strip(),
        "processed_at": time.time(),
        "current_session_id": current_session_id,
        "target_session_id": target_session_id,
    }
    _write_json(response_path(env, job_id), payload)
    return payload


def load_verification_response(env, job_id: str) -> dict[str, Any]:
    return _read_json(response_path(env, job_id))


def clear_verification_response(env, job_id: str) -> bool:
    return _unlink_json(response_path(env, job_id))
