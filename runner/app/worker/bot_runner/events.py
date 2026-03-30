from __future__ import annotations

import json
import logging
from typing import Any

from ._deps import redis_lib

try:
    from shared.config import RunnerEnv
    from shared.event_contract import _UNSET, build_event
except Exception:
    from runner.app.shared.config import RunnerEnv
    from runner.app.shared.event_contract import _UNSET, build_event

_log = logging.getLogger(__name__)


def _normalize_error_reason(reason: str, message: str | None = None) -> str:
    raw_reason = str(reason or "").strip().lower()
    raw_message = str(message or "").strip().lower()
    text = f"{raw_reason} {raw_message}".strip()

    if any(token in text for token in ("invalid password", "wrong password", "authorization failed")):
        return "invalid password"
    if any(token in text for token in ("invalid account", "account not found", "account invalid")):
        return "invalid account"
    if any(token in text for token in ("server mismatch", "login timeout", "connection timeout", "no connection", "not connected", "broker")):
        return "mt5_server_not_responding"
    if "initialize" in text:
        return "mt5_initialize_failed"
    if raw_reason in {"prepare_files_failed", "prepare_terminal_failed"}:
        return "prepare_terminal_failed"
    if raw_reason in {"missing_credentials", "verify_login_mismatch", "verify_account_info_none"}:
        return "mt5_invalid_credentials"

    direct_map = {
        "mt5_initialize_failed": "mt5_initialize_failed",
        "prepare_terminal_failed": "prepare_terminal_failed",
        "mt5_login_failed": "mt5_login_failed",
        "hot_swap_login_failed": "mt5_login_failed",
        "connection_timeout": "mt5_server_not_responding",
        "login_timeout": "mt5_server_not_responding",
        "verify_server_mismatch": "mt5_server_not_responding",
        "verify_login_mismatch": "invalid account",
        "verify_account_info_none": "invalid account",
        "verify_no_account_info": "invalid account",
        "missing_credentials": "mt5_invalid_credentials",
    }
    return direct_map.get(raw_reason, raw_reason or "mt5_login_failed")


def _make_error_event(job: dict, reason: str, message: str | None = None, cmd_type: str | None = None) -> dict:
    env = RunnerEnv()
    normalized_reason = _normalize_error_reason(reason, message)
    return build_event(
        job,
        "error",
        node_id=env.node_id,
        slot_id=(job or {}).get("slot_id"),
        cmd_type=cmd_type or "",
        reason=normalized_reason,
        error=str(reason or normalized_reason),
        message=message,
    )


def _push_event(evt: dict) -> None:
    if not redis_lib:
        return

    payload = dict(evt or {})
    event_name = str(payload.get("event") or payload.get("event_type") or "").strip() or "telemetry_update"
    stream_key = "?"
    profile_id = payload.get("profile_id", "")

    try:
        env = RunnerEnv()
        stream_key = env.event_stream_key
        extra = dict(payload)
        status = extra.pop("status") if "status" in extra else _UNSET
        reason = extra.pop("reason") if "reason" in extra else _UNSET
        error = extra.pop("error") if "error" in extra else _UNSET
        message = extra.pop("message") if "message" in extra else _UNSET
        extra.pop("event", None)
        extra.pop("event_type", None)

        payload = build_event(
            payload,
            event_name,
            node_id=env.node_id,
            slot_id=payload.get("slot_id"),
            cmd_type=str(payload.get("cmd_type") or ""),
            created_at=payload.get("created_at"),
            status=status,
            reason=reason,
            error=error,
            message=message,
            extra=extra,
        )

        r = redis_lib.from_url(env.redis_url, decode_responses=True)
        r.xadd(stream_key, {"payload": json.dumps(payload)}, maxlen=100000)
        r.close()
        _log.debug(
            "[EVENT] pushed event=%s profile_id=%s cmd_id=%s stream=%s",
            event_name,
            profile_id,
            payload.get("cmd_id", ""),
            stream_key,
        )
    except Exception as e:
        _log.warning(
            "[EVENT] push failed event=%s profile_id=%s stream=%s err=%s",
            event_name,
            profile_id,
            stream_key,
            e,
        )
