from __future__ import annotations

import time
from typing import Any, Mapping

try:
    from runner.models.slot_contract import slot_contract_id, slot_storage_id
except Exception:
    def _slot_number(slot_id: Any) -> int | None:
        raw = str(slot_id or "").strip().lower()
        if not raw:
            return None
        digits = ""
        if raw.startswith(("slot-", "slot_")):
            digits = raw[5:]
        elif raw.startswith("slot"):
            digits = raw[4:]
        elif raw.isdigit():
            digits = raw
        digits = "".join(ch for ch in digits if ch.isdigit())
        if not digits:
            return None
        try:
            return int(digits)
        except Exception:
            return None

    def slot_storage_id(slot_id: Any) -> str:
        raw = str(slot_id or "").strip()
        if not raw:
            return ""
        number = _slot_number(raw)
        if number is not None:
            return f"slot_{number:02d}"
        return raw.replace("-", "_")

    def slot_contract_id(slot_id: Any) -> str:
        raw = str(slot_id or "").strip()
        if not raw:
            return ""
        number = _slot_number(raw)
        if number is not None:
            return f"slot-{number:02d}"
        return raw.replace("_", "-")

_UNSET = object()


def normalize_slot_id(slot_id: Any) -> str:
    return slot_storage_id(slot_id)


def contract_slot_id(slot_id: Any) -> str:
    return slot_contract_id(slot_id)


def _clean_str(value: Any) -> str:
    return str(value or "").strip()


def requested_cmd_type(source: Mapping[str, Any] | None, default: str = "") -> str:
    data = source or {}
    for key in ("requested_cmd_type", "incoming_cmd_type", "_incoming_cmd_type", "cmd_type"):
        value = _clean_str(data.get(key))
        if value:
            return value.lower()
    return _clean_str(default).lower()


def _event_created_at(value: Any = None) -> int:
    if value not in (None, ""):
        try:
            return int(float(value))
        except Exception:
            pass
    return int(time.time())


def command_meta(
    source: Mapping[str, Any] | None,
    *,
    node_id: str = "",
    slot_id: Any = _UNSET,
    cmd_type: str = "",
    created_at: Any = _UNSET,
) -> dict[str, Any]:
    data = source or {}
    effective_slot = data.get("slot_id") if slot_id is _UNSET else slot_id
    meta: dict[str, Any] = {
        "cmd_id": _clean_str(data.get("cmd_id")),
        "cmd_type": requested_cmd_type(data, cmd_type),
        "profile_id": _clean_str(data.get("profile_id")),
        "node_id": _clean_str(node_id or data.get("node_id")),
        "created_at": _event_created_at(None if created_at is _UNSET else created_at),
    }

    norm_slot = contract_slot_id(effective_slot)
    if norm_slot:
        meta["slot_id"] = norm_slot

    telegram_id = data.get("telegram_id")
    if telegram_id not in (None, ""):
        meta["telegram_id"] = str(telegram_id).strip()

    deployment_id = data.get("deployment_id")
    if deployment_id not in (None, ""):
        meta["deployment_id"] = deployment_id

    return meta


def build_event(
    source: Mapping[str, Any] | None,
    event_type: str,
    *,
    node_id: str = "",
    slot_id: Any = _UNSET,
    cmd_type: str = "",
    created_at: Any = _UNSET,
    status: Any = _UNSET,
    reason: Any = _UNSET,
    error: Any = _UNSET,
    message: Any = _UNSET,
    extra: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    payload = command_meta(
        source,
        node_id=node_id,
        slot_id=slot_id,
        cmd_type=cmd_type,
        created_at=created_at,
    )
    payload["event"] = event_type
    payload["event_type"] = event_type

    if status is not _UNSET:
        payload["status"] = status
    if reason is not _UNSET:
        payload["reason"] = reason
    if error is not _UNSET:
        payload["error"] = error
    if message is not _UNSET:
        payload["message"] = message

    if extra:
        for key, value in extra.items():
            if value is _UNSET:
                continue
            if value is None and key not in payload:
                continue
            payload[key] = value

    return payload
