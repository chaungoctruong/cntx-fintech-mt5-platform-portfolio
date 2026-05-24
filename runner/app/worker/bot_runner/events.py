from __future__ import annotations

import json
import logging
import time
from uuid import uuid4

from ._deps import redis_lib

try:
    from shared.config import RunnerEnv
    from shared.event_contract import _UNSET, build_event, contract_slot_id
except Exception:
    from runner.app.shared.config import RunnerEnv
    from runner.app.shared.event_contract import _UNSET, build_event, contract_slot_id

_log = logging.getLogger(__name__)


def _normalize_error_reason(reason: str, message: str | None = None) -> str:
    raw_reason = str(reason or "").strip().lower()
    raw_message = str(message or "").strip().lower()
    text = f"{raw_reason} {raw_message}".strip()

    direct_map = {
        "mt5_invalid_account": "mt5_invalid_account",
        "mt5_invalid_password": "mt5_invalid_password",
        "mt5_account_disabled": "mt5_account_disabled",
        "mt5_authorization_failed": "mt5_authorization_failed",
        "mt5_open_account_wizard": "mt5_open_account_wizard",
        "trading_disabled_on_server": "trading_disabled_on_server",
        "mt5_initialize_failed": "mt5_initialize_failed",
        "prepare_terminal_failed": "prepare_terminal_failed",
        "mt5_login_failed": "mt5_login_failed",
        "hot_swap_login_failed": "mt5_login_failed",
        "connection_timeout": "mt5_server_not_responding",
        "login_timeout": "mt5_server_not_responding",
        "verify_server_mismatch": "mt5_server_not_responding",
        "verify_login_mismatch": "mt5_invalid_account",
        "verify_account_info_none": "mt5_invalid_account",
        "verify_no_account_info": "mt5_invalid_account",
        "missing_credentials": "mt5_invalid_credentials",
    }
    if raw_reason in direct_map:
        return direct_map[raw_reason]

    if any(token in text for token in ("invalid password", "wrong password", "authorization failed")):
        return "mt5_invalid_password"
    if any(token in text for token in ("invalid account", "account not found", "account invalid")):
        return "mt5_invalid_account"
    if any(token in text for token in ("server mismatch", "login timeout", "connection timeout", "no connection", "not connected", "broker")):
        return "mt5_server_not_responding"
    if "initialize" in text:
        return "mt5_initialize_failed"
    if raw_reason in {"prepare_files_failed", "prepare_terminal_failed"}:
        return "prepare_terminal_failed"
    if raw_reason in {"missing_credentials", "verify_login_mismatch", "verify_account_info_none"}:
        return "mt5_invalid_credentials"
    return direct_map.get(raw_reason, raw_reason or "mt5_login_failed")


def _make_error_event(job: dict, reason: str, message: str | None = None, cmd_type: str | None = None) -> dict:
    env = RunnerEnv()
    normalized_reason = _normalize_error_reason(reason, message)
    event = build_event(
        job,
        "error",
        node_id=env.node_id,
        slot_id=(job or {}).get("slot_id"),
        cmd_type=cmd_type or "",
        reason=normalized_reason,
        error=str(reason or normalized_reason),
        message=message,
    )
    command_payload = (job or {}).get("payload") if isinstance((job or {}).get("payload"), dict) else {}
    reservation_id = (
        (job or {}).get("login_reservation_id")
        or (job or {}).get("reservation_id")
        or command_payload.get("login_reservation_id")
        or command_payload.get("reservation_id")
        or command_payload.get("binding_id")
        or ""
    )
    event.update(
        command_id=(job or {}).get("cmd_id") or (job or {}).get("command_id") or "",
        account_id=(job or {}).get("account_id") or (job or {}).get("profile_id") or "",
        runner_id=(job or {}).get("runner_id") or (job or {}).get("node_id") or env.node_id,
        login_reservation_id=reservation_id,
        reservation_id=reservation_id,
        binding_id=(job or {}).get("binding_id") or command_payload.get("binding_id") or "",
        login_slot_ttl_sec=(job or {}).get("login_slot_ttl_sec") or command_payload.get("login_slot_ttl_sec") or "",
        account_login=(job or {}).get("account_login") or (job or {}).get("login") or "",
        account_server=(job or {}).get("account_server") or (job or {}).get("server") or "",
    )
    return event


def _login_slot_reason(reason: str) -> str:
    text = str(reason or "").strip().lower()
    if text in {
        "invalid password",
        "invalid account",
        "mt5_invalid_password",
        "mt5_invalid_account",
        "mt5_account_disabled",
        "mt5_authorization_failed",
        "mt5_invalid_credentials",
        "mt5_login_failed",
    }:
        return "mt5_auth_failed"
    if text in {"mt5_server_not_responding", "connection_timeout", "login_timeout"}:
        return "mt5_server_unreachable"
    if text in {"mt5_initialize_failed", "prepare_terminal_failed", "prepare_files_failed"}:
        return "terminal_launch_failed"
    if "timeout" in text:
        return "terminal_log_ready_timeout"
    return text or "internal_error"


def _push_event(evt: dict) -> None:
    if not redis_lib:
        return

    payload = dict(evt or {})
    command_payload = payload.get("payload")
    if isinstance(command_payload, dict):
        for key in ("login_reservation_id", "reservation_id", "binding_id", "login_slot_ttl_sec"):
            if payload.get(key) in (None, "") and command_payload.get(key) not in (None, ""):
                payload[key] = command_payload.get(key)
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
        if payload.get("slot_id"):
            payload["slot_id"] = contract_slot_id(payload.get("slot_id"))

        stream_key = env.execution_event_stream_key
        command_id = str(payload.get("command_id") or payload.get("cmd_id") or "")
        runner_event_type = str(payload.get("event_type") or payload.get("event") or event_name)
        cmd_type_text = " ".join(
            str(payload.get(k) or "").strip().lower()
            for k in ("cmd_type", "command_type", "requested_cmd_type")
        )
        is_login_slot = runner_event_type == "account_prepared" or "reserve_or_login_slot" in cmd_type_text or "prepare_account" in cmd_type_text
        top_event_type = "RUNTIME_LOG"
        if runner_event_type == "account_prepared":
            top_event_type = "LOGIN_SLOT_VERIFIED"
        elif runner_event_type == "login_slot_released":
            top_event_type = "LOGIN_SLOT_RELEASED"
        elif runner_event_type == "error" and is_login_slot:
            top_event_type = "LOGIN_SLOT_FAILED"
        reservation_id = str(
            payload.get("login_reservation_id")
            or payload.get("reservation_id")
            or payload.get("binding_id")
            or command_id
        )
        stream_payload = dict(payload)
        if top_event_type.startswith("LOGIN_SLOT_"):
            elapsed_ms = payload.get("elapsed_ms")
            if elapsed_ms in (None, ""):
                try:
                    elapsed_ms = max(0, int((time.time() - float(payload.get("created_at") or time.time())) * 1000))
                except Exception:
                    elapsed_ms = 0
            reason_value = str(payload.get("reason") or "").strip()
            try:
                ttl_sec = int(float(payload.get("login_slot_ttl_sec") or 300))
            except Exception:
                ttl_sec = 300
            try:
                created_ts = float(payload.get("created_at") or time.time())
            except Exception:
                created_ts = time.time()
            login_value = str(payload.get("account_login") or payload.get("login") or "").strip()
            server_value = str(payload.get("account_server") or payload.get("server") or "").strip()
            if top_event_type == "LOGIN_SLOT_VERIFIED":
                stream_payload.update(
                    status="verified",
                    reason="login_verified",
                    cleanup_done=False,
                    slot_ttl_sec=ttl_sec,
                    expires_at=int(created_ts + ttl_sec),
                )
            elif top_event_type == "LOGIN_SLOT_FAILED":
                error_code = _login_slot_reason(reason_value)
                stream_payload.update(
                    status="failed",
                    reason=error_code,
                    error_code=error_code,
                    retryable=error_code not in {"mt5_auth_failed"},
                    cleanup_done=bool(payload.get("cleanup_done", True)),
                )
                stream_payload.setdefault("user_message", "Không xác minh được tài khoản MT5. Vui lòng kiểm tra login, mật khẩu hoặc server.")
            else:
                stream_payload.update(status="released", reason=reason_value or "ttl_expired", cleanup_done=bool(payload.get("cleanup_done", True)))
            stream_payload.update(
                login_reservation_id=reservation_id,
                reservation_id=reservation_id,
                command_type="RESERVE_OR_LOGIN_SLOT",
                login_slot_ttl_sec=ttl_sec,
                mt5_login=login_value,
                mt5_server=server_value,
                account_login=login_value,
                account_server=server_value,
                terminal_pid=int(float(payload.get("terminal_pid") or 0)),
                elapsed_ms=elapsed_ms,
            )
        stream_payload.setdefault("runner_event_type", runner_event_type)
        stream_payload.setdefault("runner_event_message", stream_payload.get("message") or runner_event_type)
        stream_payload["event"] = top_event_type
        stream_payload["event_type"] = top_event_type
        if not str(stream_payload.get("message") or "").strip():
            stream_payload["message"] = runner_event_type
        event_payload = json.dumps(stream_payload, ensure_ascii=False)
        event_id = str(payload.get("event_id") or uuid4().hex)
        if top_event_type.startswith("LOGIN_SLOT_") and reservation_id:
            event_id = f"login-slot:{reservation_id}:{top_event_type.rsplit('_', 1)[-1].lower()}"
        r = redis_lib.from_url(env.redis_url, decode_responses=True)
        r.xadd(
            stream_key,
            {
                "event_id": event_id,
                "event_type": top_event_type,
                "account_id": str(payload.get("account_id") or payload.get("profile_id") or ""),
                "deployment_id": str(payload.get("deployment_id") or ""),
                "bot_id": str(payload.get("bot_id") or payload.get("strategy_id") or ""),
                "runner_id": str(payload.get("runner_id") or payload.get("node_id") or ""),
                "slot_id": str(payload.get("slot_id") or ""),
                "command_id": command_id,
                "reservation_id": str(stream_payload.get("reservation_id") or ""),
                "login_reservation_id": str(stream_payload.get("login_reservation_id") or ""),
                "status": str(stream_payload.get("status") or ""),
                "reason": str(stream_payload.get("reason") or ""),
                "error_code": str(stream_payload.get("error_code") or ""),
                "elapsed_ms": str(stream_payload.get("elapsed_ms") or ""),
                "slot_ttl_sec": str(stream_payload.get("slot_ttl_sec") or ""),
                "expires_at": str(stream_payload.get("expires_at") or ""),
                "account_login": str(stream_payload.get("account_login") or stream_payload.get("mt5_login") or ""),
                "account_server": str(stream_payload.get("account_server") or stream_payload.get("mt5_server") or ""),
                "severity": "error" if runner_event_type.lower() == "error" else "info",
                "payload": event_payload,
                "payload_json": event_payload,
                "runner_event_type": runner_event_type,
                "trace_id": str(payload.get("trace_id") or ""),
            },
            maxlen=100000,
        )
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
