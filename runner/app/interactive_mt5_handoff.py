from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

try:
    from runner.models.slot_contract import slot_storage_id
except Exception:
    def slot_storage_id(slot_id: Any) -> str:
        raw = str(slot_id or "").strip()
        if not raw:
            return ""
        lowered = raw.lower()
        digits = ""
        if lowered.startswith(("slot-", "slot_")):
            digits = lowered[5:]
        elif lowered.startswith("slot"):
            digits = lowered[4:]
        else:
            digits = lowered
        digits = "".join(ch for ch in digits if ch.isdigit())
        if not digits:
            return raw.replace("-", "_")
        return f"slot_{int(digits):02d}"


def _slot_key(slot_id: str) -> str:
    return slot_storage_id(slot_id)


def _read_json(path: Path) -> dict[str, Any]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}
    return dict(payload) if isinstance(payload, dict) else {}


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def request_path(env, slot_id: str) -> Path:
    return env.interactive_launch_requests_dir() / f"{_slot_key(slot_id)}.json"


def response_path(env, slot_id: str) -> Path:
    return env.interactive_launch_responses_dir() / f"{_slot_key(slot_id)}.json"


def write_launch_request(
    env,
    slot_id: str,
    *,
    request_type: str = "ensure_warm_slots",
    profile_id: str = "",
    command_id: str = "",
    trace_id: str = "",
    reason: str = "",
    source: str = "",
    target_session_id: int | None = None,
    shard_name: str = "",
    report_suffix: str = "",
    attempts: int | None = None,
    stagger_sec: float | None = None,
    settle_sec: float | None = None,
    stable_sec: float | None = None,
    final_settle_sec: float | None = None,
    expires_at: float | None = None,
    relaunch_slot: bool | None = None,
) -> dict[str, Any]:
    slot_key = _slot_key(slot_id)
    now = time.time()
    path = request_path(env, slot_key)
    payload = _read_json(path)
    requested_at = float(payload.get("requested_at") or now)
    request_type_value = str(request_type or payload.get("request_type") or "ensure_warm_slots")
    response_path(env, slot_key).unlink(missing_ok=True)
    payload.update(
        {
            "slot_id": slot_key,
            "request_type": request_type_value,
            "profile_id": str(profile_id or payload.get("profile_id") or ""),
            "command_id": str(command_id or payload.get("command_id") or ""),
            "trace_id": str(trace_id or payload.get("trace_id") or ""),
            "reason": str(reason or payload.get("reason") or ""),
            "source": str(source or payload.get("source") or ""),
            "target_session_id": target_session_id if target_session_id is not None else payload.get("target_session_id"),
            "shard_name": str(shard_name or payload.get("shard_name") or ""),
            "report_suffix": str(report_suffix or payload.get("report_suffix") or ""),
            "requested_at": requested_at,
            "updated_at": now,
            "expires_at": float(expires_at) if expires_at else payload.get("expires_at"),
        }
    )
    if relaunch_slot is not None:
        payload["relaunch_slot"] = bool(relaunch_slot)
    if attempts is not None:
        payload["attempts"] = int(attempts)
    if stagger_sec is not None:
        payload["stagger_sec"] = float(stagger_sec)
    if settle_sec is not None:
        payload["settle_sec"] = float(settle_sec)
    if stable_sec is not None:
        payload["stable_sec"] = float(stable_sec)
    if final_settle_sec is not None:
        payload["final_settle_sec"] = float(final_settle_sec)
    _write_json(path, payload)
    return payload


def update_launch_request(env, slot_id: str, updates: dict[str, Any]) -> dict[str, Any]:
    slot_key = _slot_key(slot_id)
    path = request_path(env, slot_key)
    payload = _read_json(path)
    if not payload:
        payload = {"slot_id": slot_key, "request_type": "ensure_warm_slots", "requested_at": time.time()}
    payload["slot_id"] = slot_key
    payload.update(dict(updates or {}))
    payload["updated_at"] = time.time()
    _write_json(path, payload)
    return payload


def clear_launch_request(env, slot_id: str) -> None:
    request_path(env, slot_id).unlink(missing_ok=True)


def list_pending_requests(env, slot_ids: list[str] | None = None) -> dict[str, dict[str, Any]]:
    selected = {_slot_key(slot_id) for slot_id in (slot_ids or []) if _slot_key(slot_id)}
    payloads: dict[str, dict[str, Any]] = {}
    for path in sorted(env.interactive_launch_requests_dir().glob("*.json")):
        payload = _read_json(path)
        slot_id = _slot_key(payload.get("slot_id") or path.stem)
        if not slot_id:
            continue
        expires_at = payload.get("expires_at")
        try:
            expired = expires_at is not None and float(expires_at) > 0 and time.time() >= float(expires_at)
        except Exception:
            expired = False
        if expired:
            path.unlink(missing_ok=True)
            continue
        if selected and slot_id not in selected:
            continue
        payload["slot_id"] = slot_id
        payloads[slot_id] = payload
    return payloads


def write_launch_response(
    env,
    slot_id: str,
    *,
    accepted: bool,
    ready: bool,
    running_slots_after: int | None = None,
    missing_slots_after: list[str] | None = None,
    report_path_value: str = "",
    error: str = "",
    current_session_id: int | None = None,
    target_session_id: int | None = None,
    request: dict[str, Any] | None = None,
    worker_pid: int | None = None,
    worker_status: str = "",
    active_job_path: str = "",
    runtime_state: str = "",
) -> dict[str, Any]:
    slot_key = _slot_key(slot_id)
    payload = {
        "slot_id": slot_key,
        "accepted": bool(accepted),
        "ready": bool(ready),
        "processed_at": time.time(),
        "running_slots_after": running_slots_after,
        "missing_slots_after": list(missing_slots_after or []),
        "report_path": str(report_path_value or ""),
        "error": str(error or ""),
        "current_session_id": current_session_id,
        "target_session_id": target_session_id,
        "worker_pid": int(worker_pid or 0),
        "worker_status": str(worker_status or "").strip(),
        "active_job_path": str(active_job_path or "").strip(),
    }
    if worker_pid is not None:
        payload["worker_pid"] = int(worker_pid)
    if active_job_path:
        payload["active_job_path"] = str(active_job_path)
    if runtime_state:
        payload["runtime_state"] = str(runtime_state)
    if request:
        payload["request"] = dict(request)
        for key in ("profile_id", "command_id", "trace_id", "reason", "source"):
            if request.get(key) is not None:
                payload[key] = request.get(key)
    _write_json(response_path(env, slot_key), payload)
    return payload


def load_launch_response(env, slot_id: str) -> dict[str, Any]:
    return _read_json(response_path(env, slot_id))


def clear_launch_response(env, slot_id: str) -> None:
    response_path(env, slot_id).unlink(missing_ok=True)


def interactive_ready_slots(env, slot_ids: list[str] | None = None, *, max_age_sec: float = 120.0) -> list[str]:
    selected = {_slot_key(slot_id) for slot_id in (slot_ids or []) if _slot_key(slot_id)}
    ready: list[str] = []
    now = time.time()
    for path in sorted(env.interactive_launch_responses_dir().glob("*.json")):
        payload = _read_json(path)
        slot_id = _slot_key(payload.get("slot_id") or path.stem)
        if not slot_id:
            continue
        if selected and slot_id not in selected:
            continue
        try:
            processed_at = float(payload.get("processed_at") or 0.0)
        except Exception:
            processed_at = 0.0
        if processed_at <= 0.0 or (now - processed_at) > max(1.0, float(max_age_sec)):
            continue
        if bool(payload.get("accepted")) and bool(payload.get("ready")):
            ready.append(slot_id)
    return ready
