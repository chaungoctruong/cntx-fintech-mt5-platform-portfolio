"""MANDATORY: Read repository-root AGENTS.md before editing architecture, gateway flow, queueing, or execution behavior."""

from __future__ import annotations

import asyncio
import json
import os
import sys
import time
from pathlib import Path
from typing import Any

try:
    from gateway.command_normalize import normalize_command_type, pending_job_filename, SUPPORTED_CANONICAL
except Exception:
    from runner.app.gateway.command_normalize import normalize_command_type, pending_job_filename, SUPPORTED_CANONICAL

try:
    from redis import asyncio as redis_asyncio
except ImportError:
    redis_asyncio = None

try:
    from redis.exceptions import ReadOnlyError as _ReadOnlyError
except ImportError:
    _ReadOnlyError = None  # type: ignore[misc,assignment]

try:
    from shared.redis_master import (
        is_readonly_error,
        is_unblocked_role_change,
        recover_writer_master,
        startup_master_gate,
    )
except Exception:
    from runner.app.shared.redis_master import (
        is_readonly_error,
        is_unblocked_role_change,
        recover_writer_master,
        startup_master_gate,
    )

_here = Path(__file__).resolve().parent
_app = _here.parent
if str(_app) not in sys.path:
    sys.path.insert(0, str(_app))

try:
    from shared.config import load_env, ensure_required_env, RunnerEnv
    from shared.event_contract import build_event, normalize_slot_id as _normalize_slot_id
    from shared.logger import get_gateway_logger, LogContext, redact_for_log
except Exception:
    from runner.app.shared.config import load_env, ensure_required_env, RunnerEnv
    from runner.app.shared.event_contract import build_event, normalize_slot_id as _normalize_slot_id
    from runner.app.shared.logger import get_gateway_logger, LogContext, redact_for_log

import logging as _logging

load_env()
ensure_required_env()
_env = RunnerEnv()
_env.logs_dir.mkdir(parents=True, exist_ok=True)
_env.pending_jobs_dir().mkdir(parents=True, exist_ok=True)
log = get_gateway_logger(_env.logs_dir)
audit_log = _logging.getLogger("runner.audit.commands")

_writer_ctx: dict[str, Any] | None = None


def _bind_writer_ctx(ctx: dict[str, Any] | None) -> None:
    global _writer_ctx
    _writer_ctx = ctx


def _live_redis(redis: Any) -> Any:
    if _writer_ctx is not None:
        c = _writer_ctx.get("client")
        if c is not None:
            return c
    return redis

def _normalize_redis_stream_fields(flds: Any) -> dict[str, Any]:
    """xreadgroup may return dict or list of pairs; keys may be str or bytes if decode_responses=False elsewhere."""
    if not flds:
        return {}
    if isinstance(flds, dict):
        out: dict[str, Any] = {}
        for k, v in flds.items():
            sk = k.decode("utf-8", errors="replace") if isinstance(k, bytes) else str(k)
            out[sk] = v
        return out
    try:
        return _normalize_redis_stream_fields(dict(flds))
    except Exception:
        return {}


def _safe_raw_fields_for_log(fields: dict[str, Any], max_each: int = 400) -> str:
    """Log-friendly preview of Redis stream fields (mask secrets)."""
    sensitive = frozenset(
        {
            "password",
            "account_password",
            "mt5_password",
            "trade_password",
            "token",
            "api_key",
            "secret",
        }
    )
    parts: list[str] = []
    for key in sorted(fields.keys()):
        lk = key.lower()
        if lk in sensitive:
            parts.append(f"{key}=<redacted>")
            continue
        v = fields[key]
        if isinstance(v, bytes):
            v = v.decode("utf-8", errors="replace")
        s = str(v).replace("\r", " ").replace("\n", " ").strip()
        if len(s) > max_each:
            s = s[:max_each] + "..."
        parts.append(f"{key}={s!r}")
    return ", ".join(parts)


def _unwrap_inner_payload(cmd: Any) -> dict[str, Any]:
    """If backend wrapped JSON once more as {\"payload\": \"...\"} or dict, unwrap."""
    if not isinstance(cmd, dict):
        return {}
    if "payload" not in cmd:
        return cmd
    inner = cmd.get("payload")
    if isinstance(inner, dict):
        return inner
    if isinstance(inner, str) and inner.strip():
        try:
            parsed = json.loads(inner)
            return parsed if isinstance(parsed, dict) else {}
        except Exception:
            return {}
    return {k: v for k, v in cmd.items() if k != "payload"}


def _parse_stream_command(fields: dict[str, Any]) -> tuple[dict[str, Any], str, str | None]:
    """
    Parse Linux backend contract: Redis entry has a single field 'payload' (UTF-8 JSON string).

    Returns (cmd_dict, raw_payload_text, error_code).
    error_code: None OK; 'missing_payload' | 'invalid_json' | 'payload_not_object' for malformed.
    """
    norm = _normalize_redis_stream_fields(fields)
    raw = norm.get("payload")
    if raw is None:
        for k, v in norm.items():
            if str(k).lower() == "payload":
                raw = v
                break
    if raw is None:
        return {}, "", "missing_payload"

    if isinstance(raw, bytes):
        raw_text = raw.decode("utf-8", errors="replace")
    elif isinstance(raw, str):
        raw_text = raw
    elif isinstance(raw, dict):
        cmd = _unwrap_inner_payload(raw)
        return (cmd if isinstance(cmd, dict) else {}, json.dumps(raw, ensure_ascii=False), None)
    else:
        raw_text = str(raw)

    raw_text = (raw_text or "").strip()
    if not raw_text:
        return {}, "", "missing_payload"

    try:
        cmd = json.loads(raw_text)
    except json.JSONDecodeError:
        return {}, raw_text, "invalid_json"

    if not isinstance(cmd, dict):
        return {}, raw_text, "payload_not_object"

    cmd = _unwrap_inner_payload(cmd)
    if not isinstance(cmd, dict):
        return {}, raw_text, "payload_not_object"

    return cmd, raw_text, None


def _derive_terminal_path(slot_id: str, instances_dir: str) -> str:
    slot_key = _normalize_slot_id(slot_id) or "slot_01"
    base = (instances_dir or "").strip() or os.getenv("MT5_INSTANCES_DIR", "").strip()
    if not base:
        base = str(Path(__file__).resolve().parents[2] / "engineer" / "slots")
    out = str(Path(base).resolve() / slot_key / "terminal64.exe")
    log.debug("Path translation: slot_id=%s -> terminal_path=%s", slot_id, out)
    return out


def _sync_write_job_file(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_suffix(path.suffix + ".tmp")
    abs_path = str(path.resolve())
    try:
        with tmp_path.open("w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
        tmp_path.replace(path)
    except Exception as e:
        log.exception("Job file write failed path=%s error=%s", abs_path, e)
        raise
    log.debug("[JOB_FILE_WRITE] path=%s ok=yes", abs_path)


def _mask_login(login: Any) -> str:
    s = str(login or "").strip()
    if not s:
        return ""
    if len(s) <= 4:
        return "****"
    return "*" * (len(s) - 2) + s[-2:]


def _compact_payload_for_log(raw: str, limit: int = 200) -> str:
    text = (raw or "").replace("\r", " ").replace("\n", " ").strip()
    if len(text) <= limit:
        return text
    return text[:limit] + "..."


def _normalize_credentials(cmd: dict[str, Any]) -> None:
    mapping = [
        ("account_login", "login"),
        ("account_password", "password"),
        ("account_server", "server"),
    ]
    for canonical, alt in mapping:
        val = cmd.get(canonical)
        if val in (None, ""):
            alt_val = cmd.get(alt)
            if alt_val not in (None, ""):
                cmd[canonical] = alt_val


async def _push_event(redis, cfg: RunnerEnv, payload: dict[str, Any]) -> None:
    payload.setdefault("event_type", payload.get("event", ""))
    r = _live_redis(redis)
    await r.xadd(cfg.event_stream_key, {"payload": json.dumps(payload)}, maxlen=100000)


def _consumer_group(cfg: RunnerEnv, stream_key: str) -> str:
    return cfg.consumer_group_global if stream_key == cfg.command_stream_key else cfg.consumer_group_node


async def _redis_ack(
    redis,
    cfg: RunnerEnv,
    stream_key: str,
    message_id: str,
    *,
    from_idle_pending: bool,
    normalized: str,
    incoming: str,
    profile_id: str,
    slot_id: str,
    target_node: str,
) -> None:
    cg = _consumer_group(cfg, stream_key)
    r = _live_redis(redis)
    try:
        await r.xack(stream_key, cg, message_id)
        log.debug(
            "[REDIS_ACK] stream=%s msg_id=%s acked=yes from_idle_pending=%s incoming_cmd=%s normalized=%s profile_id=%s slot_id=%s target_node=%s",
            stream_key,
            message_id,
            from_idle_pending,
            incoming or "-",
            normalized or "-",
            profile_id or "-",
            slot_id or "-",
            target_node or "-",
        )
    except Exception as e:
        if (
            _writer_ctx
            and redis_asyncio
            and (is_readonly_error(e, _ReadOnlyError) or is_unblocked_role_change(e))
        ):
            ok = await recover_writer_master(
                _writer_ctx,
                cfg,
                log,
                redis_asyncio,
                stream_key=stream_key,
                reason="xack",
                err=e,
                readonly_cls=_ReadOnlyError,
            )
            if ok and not _writer_ctx.get("aborted"):
                try:
                    r2 = _live_redis(redis)
                    await r2.xack(stream_key, cg, message_id)
                    log.debug(
                        "[REDIS_ACK] stream=%s msg_id=%s acked=yes from_idle_pending=%s incoming_cmd=%s normalized=%s profile_id=%s slot_id=%s target_node=%s",
                        stream_key,
                        message_id,
                        from_idle_pending,
                        incoming or "-",
                        normalized or "-",
                        profile_id or "-",
                        slot_id or "-",
                        target_node or "-",
                    )
                    return
                except Exception as e2:
                    log.warning(
                        "[REDIS_ACK] stream=%s msg_id=%s acked=fail_after_reconnect err=%s",
                        stream_key,
                        message_id,
                        e2,
                    )
                    return
        log.warning("[REDIS_ACK] stream=%s msg_id=%s acked=fail err=%s", stream_key, message_id, e)


def _decode_xautoclaim_entries(raw: Any) -> list[tuple[str, dict[str, Any]]]:
    """Parse XAUTOCLAIM response into (id, fields_dict) pairs."""
    out: list[tuple[str, dict[str, Any]]] = []
    if not raw or not isinstance(raw, (list, tuple)) or len(raw) < 2:
        return out
    entries = raw[1]
    if not entries:
        return out
    for ent in entries:
        if not isinstance(ent, (list, tuple)) or len(ent) < 2:
            continue
        mid = str(ent[0])
        flds = ent[1]
        if isinstance(flds, dict):
            out.append((mid, dict(flds)))
        elif isinstance(flds, (list, tuple)):
            it = iter(flds)
            d: dict[str, Any] = {}
            for k in it:
                v = next(it, None)
                sk = k.decode("utf-8", errors="replace") if isinstance(k, bytes) else str(k)
                if isinstance(v, bytes):
                    v = v.decode("utf-8", errors="replace")
                d[sk] = v
            out.append((mid, d))
    return out


async def _dispatch_redis_command(
    redis,
    cfg: RunnerEnv,
    stream_key: str,
    message_id: str,
    fields: dict[str, Any],
    *,
    from_idle_pending: bool,
) -> str:
    """
    Returns 'ack' if the message should be acknowledged (success or intentional discard),
    'no_ack' if processing failed before durable side effects (caller must NOT ack — PEL retry / XAUTOCLAIM).
    """
    redis = _live_redis(redis)

    norm_fields = _normalize_redis_stream_fields(dict(fields or {}))
    field_keys = sorted(norm_fields.keys())
    log.debug(
        "[Gateway] Redis raw_fields stream=%s msg_id=%s keys=%s preview=%s",
        stream_key,
        message_id,
        field_keys,
        _safe_raw_fields_for_log(norm_fields),
    )

    cmd, raw_payload, parse_err = _parse_stream_command(norm_fields)
    incoming_raw = str(cmd.get("cmd_type") or "").strip().lower()
    profile_id = str(cmd.get("profile_id") or "").strip()
    canon, incoming_lc = normalize_command_type(incoming_raw)
    slot_hint = _normalize_slot_id(cmd.get("slot_id"))
    target_node = str(cmd.get("target_node") or cmd.get("target_node_id") or "").strip()

    log.info(
        "[REDIS_ACCEPT] stream=%s msg_id=%s from_idle_pending=%s incoming_cmd=%s normalized=%s profile_id=%s slot_id=%s target_node=%s",
        stream_key,
        message_id,
        from_idle_pending,
        incoming_lc or "-",
        canon or "-",
        profile_id or "-",
        slot_hint or "-",
        target_node or "-",
    )

    # Audit every accepted Redis command to runner.audit.commands.log so we have
    # a 90-day trail of what backend instructed each runner to do — independent
    # of the listener_api HTTP path which has its own audit hook.
    if not parse_err and incoming_lc:
        audit_log.info(
            "command received via redis stream",
            extra={
                "source": "redis_stream",
                "stream_key": stream_key,
                "message_id": message_id,
                "from_idle_pending": from_idle_pending,
                "incoming_cmd_type": incoming_lc,
                "normalized_cmd_type": canon,
                "profile_id": profile_id,
                "slot_id": slot_hint,
                "target_node": target_node,
                "command_id": cmd.get("cmd_id"),
                "trace_id": cmd.get("trace_id"),
                "deployment_id": cmd.get("deployment_id"),
                "payload": redact_for_log(cmd),
            },
        )

    # Bind correlation IDs for every subsequent log line in this dispatch.
    ctx_token = LogContext.set(
        command_id=str(cmd.get("cmd_id") or ""),
        trace_id=str(cmd.get("trace_id") or ""),
        cmd_type=canon or incoming_lc or "",
        account_login=str(cmd.get("account_login") or cmd.get("login") or ""),
        slot_id=slot_hint,
        profile_id=profile_id,
    )
    try:
        return await _dispatch_after_audit(
            redis,
            cfg,
            stream_key,
            message_id,
            from_idle_pending=from_idle_pending,
            cmd=cmd,
            raw_payload=raw_payload,
            parse_err=parse_err,
            field_keys=field_keys,
            incoming_lc=incoming_lc,
            canon=canon,
            profile_id=profile_id,
            slot_hint=slot_hint,
            target_node=target_node,
        )
    finally:
        LogContext.reset(ctx_token)


async def _dispatch_after_audit(
    redis,
    cfg: RunnerEnv,
    stream_key: str,
    message_id: str,
    *,
    from_idle_pending: bool,
    cmd: dict[str, Any],
    raw_payload: str,
    parse_err: str | None,
    field_keys: list[str],
    incoming_lc: str,
    canon: str,
    profile_id: str,
    slot_hint: str,
    target_node: str,
) -> str:

    if parse_err:
        log.warning(
            "[CMD_DROP] reason=malformed_payload stream=%s msg_id=%s parse_err=%s keys=%s payload_preview=%s",
            stream_key,
            message_id,
            parse_err,
            field_keys,
            _compact_payload_for_log(raw_payload),
        )
        return "ack"

    if not incoming_lc:
        log.warning(
            "[CMD_DROP] reason=missing_cmd_type stream=%s msg_id=%s payload=%s",
            stream_key,
            message_id,
            _compact_payload_for_log(raw_payload),
        )
        return "ack"

    log.debug(
        "[CMD_NORMALIZE] stream=%s msg_id=%s incoming_cmd=%s normalized=%s",
        stream_key,
        message_id,
        incoming_lc,
        canon,
    )

    if canon not in SUPPORTED_CANONICAL:
        log.warning(
            "[CMD_UNSUPPORTED] stream=%s msg_id=%s incoming_cmd=%s normalized=%s (not in supported set)",
            stream_key,
            message_id,
            incoming_lc,
            canon,
        )
        return "ack"

    cmd["cmd_type"] = canon
    cmd["_incoming_cmd_type"] = incoming_lc
    cmd["requested_cmd_type"] = incoming_lc or canon
    if cmd.get("created_at") in (None, ""):
        cmd["created_at"] = int(time.time())

    if not profile_id:
        log.warning(
            "[CMD_DROP] reason=missing_profile_id stream=%s msg_id=%s normalized=%s payload=%s",
            stream_key,
            message_id,
            canon,
            _compact_payload_for_log(raw_payload),
        )
        return "ack"

    if target_node and target_node != cfg.node_id and stream_key == cfg.command_stream_key:
        log.info(
            "[CMD_DROP] reason=target_node_mismatch stream=%s msg_id=%s normalized=%s target_node=%s node_id=%s",
            stream_key,
            message_id,
            canon,
            target_node,
            cfg.node_id,
        )
        return "ack"

    pending_dir = cfg.pending_jobs_dir().resolve()

    if canon in {"prepare_account", "start_bot"}:
        _normalize_credentials(cmd)

        if canon == "start_bot":
            strategy_id = str(cmd.get("strategy_id") or "").strip()
            bot_code = str(cmd.get("bot_code") or "").strip()
            if not strategy_id and not bot_code:
                fallback = str(cmd.get("plan_id") or cmd.get("selected_bot_code") or "").strip()
                if fallback:
                    cmd["bot_code"] = fallback
                    cmd["strategy_id"] = fallback
                    log.debug("[Gateway] start_bot missing strategy_id/bot_code -> set from plan_id/selected_bot_code=%s", fallback)

        raw_slot = cmd.get("slot_id")
        slot_id = _normalize_slot_id(raw_slot)

        try:
            if slot_id:
                terminal_path = _derive_terminal_path(slot_id, cfg.mt5_instances_dir)
            else:
                terminal_path = ""
                log.info(
                    "[MINIAPP_LOGIN] no slot_id in command — orchestrator assigns slot/terminal_path profile_id=%s",
                    profile_id,
                )
        except Exception as e:
            log.error("[MINIAPP_LOGIN] ERROR path_translation_failed profile_id=%s slot_id=%s error=%s", profile_id, slot_id, e)
            try:
                await _push_event(
                    redis,
                    cfg,
                    build_event(
                        cmd,
                        "error",
                        node_id=cfg.node_id,
                        slot_id=slot_id,
                        reason="path_translation_failed",
                        error="path_translation_failed",
                        message=str(e),
                    ),
                )
            except Exception as ex:
                log.warning("Push error event failed: %s", ex)
            log.warning(
                "[CMD_DROP] reason=path_translation_failed stream=%s msg_id=%s normalized=%s (no ACK — will retry)",
                stream_key,
                message_id,
                canon,
            )
            return "no_ack"

        cmd.update({
            "cmd_type": canon,
            "profile_id": profile_id,
            "slot_id": slot_id,
            "terminal_path": terminal_path,
            "_message_id": message_id,
            "_stream_key": stream_key,
        })

        job_name = pending_job_filename(canon, profile_id)
        job_path = pending_dir / job_name
        log.debug("[CMD_EXEC] saving normalized=%s profile_id=%s path=%s", canon, profile_id, job_path)

        try:
            await asyncio.to_thread(_sync_write_job_file, job_path, cmd)
            log.info(
                "[JOB_FILE_WRITE] path=%s stream=%s msg_id=%s normalized=%s profile_id=%s ok=yes",
                job_path,
                stream_key,
                message_id,
                canon,
                profile_id,
            )
            login_masked = _mask_login(cmd.get("account_login"))
            server = str(cmd.get("account_server") or "").strip()
            log.info(
                "[MINIAPP_LOGIN] Job file written cmd_type=%s profile_id=%s slot_id=%s login=%s server=%s",
                canon,
                profile_id,
                slot_id,
                login_masked,
                server,
            )
            await _push_event(
                redis,
                cfg,
                build_event(
                    cmd,
                    "connecting",
                    node_id=cfg.node_id,
                    slot_id=slot_id,
                    status="connecting",
                    extra={"terminal_path": terminal_path or None},
                ),
            )
            log.debug("[CMD_EXEC] phase=gateway_enqueue normalized=%s profile_id=%s path=%s", canon, profile_id, job_path)
            log.debug("[CMD_DONE] stream=%s msg_id=%s normalized=%s profile_id=%s stage=pending_jobs_written", stream_key, message_id, canon, profile_id)
            return "ack"
        except Exception as e:
            log.exception("[JOB_FILE_WRITE] path=%s stream=%s msg_id=%s normalized=%s ok=no err=%s", job_path, stream_key, message_id, canon, e)
            try:
                await _push_event(
                    redis,
                    cfg,
                    build_event(
                        cmd,
                        "error",
                        node_id=cfg.node_id,
                        slot_id=slot_id,
                        reason="job_file_write_failed",
                        error="job_file_write_failed",
                        message=str(e),
                    ),
                )
            except Exception as ex:
                log.warning("Push error event failed: %s", ex)
            log.warning(
                "[CMD_DROP] reason=job_file_write_failed stream=%s msg_id=%s normalized=%s (no ACK — will retry)",
                stream_key,
                message_id,
                canon,
            )
            return "no_ack"

    if canon == "soft_detach":
        sd_name = pending_job_filename(canon, profile_id)
        sd_path = pending_dir / sd_name
        sd_payload = {
            "cmd_id": cmd.get("cmd_id"),
            "cmd_type": "soft_detach",
            "requested_cmd_type": incoming_lc or "soft_detach",
            "profile_id": profile_id,
            "slot_id": slot_hint,
            "deployment_id": cmd.get("deployment_id"),
            "telegram_id": cmd.get("telegram_id"),
            "created_at": cmd.get("created_at") or int(time.time()),
            "target_node": target_node,
            "target_node_id": target_node,
            "_message_id": message_id,
            "_stream_key": stream_key,
            "_incoming_cmd_type": incoming_lc,
        }
        try:
            await asyncio.to_thread(_sync_write_job_file, sd_path, sd_payload)
            log.info("[JOB_FILE_WRITE] path=%s stream=%s msg_id=%s normalized=soft_detach ok=yes", sd_path, stream_key, message_id)
            log.debug("[CMD_EXEC] phase=gateway_enqueue normalized=soft_detach incoming=%s profile_id=%s path=%s", incoming_lc, profile_id, sd_path)
            log.debug("[CMD_DONE] stream=%s msg_id=%s normalized=soft_detach profile_id=%s stage=pending_jobs_written", stream_key, message_id, profile_id)
            return "ack"
        except Exception as e:
            log.exception("soft_detach job file write failed path=%s error=%s", sd_path, e)
            try:
                await _push_event(
                    redis,
                    cfg,
                    build_event(
                        sd_payload,
                        "error",
                        node_id=cfg.node_id,
                        slot_id=slot_hint,
                        reason="soft_detach_job_file_write_failed",
                        error="soft_detach_job_file_write_failed",
                        message=str(e),
                    ),
                )
            except Exception as ex:
                log.warning("Push error event failed: %s", ex)
            log.warning("[CMD_DROP] reason=soft_detach_job_file_write_failed stream=%s msg_id=%s (no ACK)", stream_key, message_id)
            return "no_ack"

    if canon == "stop_bot":
        stop_name = pending_job_filename(canon, profile_id)
        stop_path = pending_dir / stop_name
        stop_payload = {
            "cmd_id": cmd.get("cmd_id"),
            "cmd_type": "stop_bot",
            "requested_cmd_type": incoming_lc or "stop_bot",
            "profile_id": profile_id,
            "slot_id": slot_hint,
            "deployment_id": cmd.get("deployment_id"),
            "telegram_id": cmd.get("telegram_id"),
            "created_at": cmd.get("created_at") or int(time.time()),
            "target_node": target_node,
            "target_node_id": target_node,
            "_message_id": message_id,
            "_stream_key": stream_key,
            "_incoming_cmd_type": incoming_lc,
        }
        try:
            await asyncio.to_thread(_sync_write_job_file, stop_path, stop_payload)
            log.info("[JOB_FILE_WRITE] path=%s stream=%s msg_id=%s normalized=stop_bot ok=yes", stop_path, stream_key, message_id)
            log.debug("[CMD_EXEC] phase=gateway_enqueue normalized=stop_bot profile_id=%s path=%s", profile_id, stop_path)
            log.debug("[CMD_DONE] stream=%s msg_id=%s normalized=stop_bot profile_id=%s stage=pending_jobs_written", stream_key, message_id, profile_id)
            return "ack"
        except Exception as e:
            log.exception("Stop job file write failed path=%s error=%s", stop_path, e)
            try:
                await _push_event(
                    redis,
                    cfg,
                    build_event(
                        stop_payload,
                        "error",
                        node_id=cfg.node_id,
                        slot_id=slot_hint,
                        reason="stop_job_file_write_failed",
                        error="stop_job_file_write_failed",
                        message=str(e),
                    ),
                )
            except Exception as ex:
                log.warning("Push error event failed: %s", ex)
            log.warning("[CMD_DROP] reason=stop_job_file_write_failed stream=%s msg_id=%s (no ACK)", stream_key, message_id)
            return "no_ack"

    if canon == "profile_purge":
        purge_name = pending_job_filename(canon, profile_id)
        purge_path = pending_dir / purge_name
        purge_payload = {
            "cmd_id": cmd.get("cmd_id"),
            "cmd_type": "profile_purge",
            "requested_cmd_type": incoming_lc or "profile_purge",
            "profile_id": profile_id,
            "slot_id": slot_hint,
            "deployment_id": cmd.get("deployment_id"),
            "telegram_id": cmd.get("telegram_id"),
            "created_at": cmd.get("created_at") or int(time.time()),
            "target_node": target_node,
            "target_node_id": target_node,
            "_message_id": message_id,
            "_stream_key": stream_key,
            "_incoming_cmd_type": incoming_lc,
        }
        try:
            await asyncio.to_thread(_sync_write_job_file, purge_path, purge_payload)
            log.info("[JOB_FILE_WRITE] path=%s stream=%s msg_id=%s normalized=profile_purge ok=yes", purge_path, stream_key, message_id)
            log.debug("[CMD_EXEC] phase=gateway_enqueue normalized=profile_purge incoming=%s profile_id=%s path=%s", incoming_lc, profile_id, purge_path)
            log.debug("[CMD_DONE] stream=%s msg_id=%s normalized=profile_purge profile_id=%s stage=pending_jobs_written", stream_key, message_id, profile_id)
            return "ack"
        except Exception as e:
            log.exception("purge job file write failed path=%s error=%s", purge_path, e)
            try:
                await _push_event(
                    redis,
                    cfg,
                    build_event(
                        purge_payload,
                        "error",
                        node_id=cfg.node_id,
                        slot_id=slot_hint,
                        reason="purge_job_file_write_failed",
                        error="purge_job_file_write_failed",
                        message=str(e),
                    ),
                )
            except Exception as ex:
                log.warning("Push error event failed: %s", ex)
            log.warning("[CMD_DROP] reason=purge_job_file_write_failed stream=%s msg_id=%s (no ACK)", stream_key, message_id)
            return "no_ack"

    log.warning("[CMD_UNSUPPORTED] stream=%s msg_id=%s normalized=%s (unexpected fallthrough)", stream_key, message_id, canon)
    return "ack"



async def _process_message(
    redis, cfg: RunnerEnv, message_id: str, fields: dict[str, Any], stream_key: str, *, from_idle_pending: bool = False
) -> None:
    decision = await _dispatch_redis_command(
        redis, cfg, stream_key, message_id, fields, from_idle_pending=from_idle_pending
    )
    if decision != "ack":
        log.info(
            "[REDIS_ACK] skipped stream=%s msg_id=%s reason=no_ack_pending_retry from_idle_pending=%s",
            stream_key,
            message_id,
            from_idle_pending,
        )
        return

    norm_fields = _normalize_redis_stream_fields(dict(fields or {}))
    cmd, _, parse_err = _parse_stream_command(norm_fields)
    if parse_err:
        incoming_raw = ""
        profile_id = ""
        canon = ""
        incoming_lc = ""
    else:
        incoming_raw = str(cmd.get("cmd_type") or "").strip().lower()
        profile_id = str(cmd.get("profile_id") or "").strip()
        canon, incoming_lc = normalize_command_type(incoming_raw)
    slot_hint = _normalize_slot_id(cmd.get("slot_id")) if not parse_err else ""
    target_node = (
        str(cmd.get("target_node") or cmd.get("target_node_id") or "").strip() if not parse_err else ""
    )

    await _redis_ack(
        redis,
        cfg,
        stream_key,
        message_id,
        from_idle_pending=from_idle_pending,
        normalized=canon or "-",
        incoming=incoming_lc or incoming_raw or "-",
        profile_id=profile_id or "-",
        slot_id=slot_hint or "-",
        target_node=target_node or "-",
    )


async def run_gateway() -> None:
    if not redis_asyncio:
        log.error("redis not installed")
        return

    cfg = RunnerEnv()
    ctx: dict[str, Any] = {
        "client": redis_asyncio.from_url(cfg.redis_url, decode_responses=True),
        "lock": asyncio.Lock(),
        "reconnect_count": 0,
        "aborted": False,
    }
    _bind_writer_ctx(ctx)
    try:
        if not await startup_master_gate(ctx, cfg, log, redis_asyncio):
            log.critical(
                "[REDIS_STREAM_ABORT] stream=(gateway) node_id=%s listener_resumed=no reason=startup_master_gate",
                cfg.node_id,
            )
            return

        async def ensure_consumer_group(stream_key: str, group_name: str) -> bool:
            """Create stream + consumer group via MKSTREAM only - do not XADD dummy entries that pollute logs with missing_payload."""
            r = ctx["client"]
            for attempt in range(5):
                try:
                    await r.xgroup_create(stream_key, group_name, "0", mkstream=True)
                    log.info("Consumer group ok (mkstream): %s -> %s", stream_key, group_name)
                    return True
                except Exception as eg:
                    err_msg = str(eg).upper()
                    if "BUSYGROUP" in err_msg or "NAME ALREADY EXISTS" in err_msg:
                        log.info("Consumer group already exists: %s -> %s", stream_key, group_name)
                        return True
                    if is_readonly_error(eg, _ReadOnlyError) or is_unblocked_role_change(eg):
                        ok = await recover_writer_master(
                            ctx,
                            cfg,
                            log,
                            redis_asyncio,
                            stream_key=stream_key,
                            reason="xgroup_create",
                            err=eg,
                            readonly_cls=_ReadOnlyError,
                        )
                        if not ok or ctx.get("aborted"):
                            return False
                        r = ctx["client"]
                        continue
                    log.warning("xgroup_create attempt %s for %s: %s", attempt + 1, stream_key, eg)
                await asyncio.sleep(1.5)
            return False

        for stream_key, group_name in [
            (cfg.command_stream_key, cfg.consumer_group_global),
            (cfg.node_command_stream, cfg.consumer_group_node),
        ]:
            ok = await ensure_consumer_group(stream_key, group_name)
            if not ok:
                log.error("Failed to create consumer group for %s", stream_key)

        log.info(
            "[Gateway] listening node_id=%s streams global=%s node=%s redis_writer=ok",
            cfg.node_id,
            cfg.command_stream_key,
            cfg.node_command_stream,
        )

        async def read_stream(stream_key: str, group_name: str) -> None:
            while True:
                if ctx.get("aborted"):
                    log.critical(
                        "[REDIS_STREAM_ABORT] stream=%s node_id=%s reconnect_attempt=%s listener_resumed=no reason=task_stopped",
                        stream_key,
                        cfg.node_id,
                        ctx.get("reconnect_count", 0),
                    )
                    return
                try:
                    r = ctx["client"]
                    rows = await r.xreadgroup(
                        groupname=group_name,
                        consumername=cfg.consumer_name,
                        streams={stream_key: ">"},
                        count=10,
                        block=5000,
                    )
                    if not rows:
                        continue

                    for _, messages in rows:
                        for mid, flds in messages:
                            await _process_message(
                                r, cfg, str(mid), dict(flds or {}), stream_key, from_idle_pending=False
                            )

                except Exception as e:
                    if is_readonly_error(e, _ReadOnlyError) or is_unblocked_role_change(e):
                        ok = await recover_writer_master(
                            ctx,
                            cfg,
                            log,
                            redis_asyncio,
                            stream_key=stream_key,
                            reason="xreadgroup",
                            err=e,
                            readonly_cls=_ReadOnlyError,
                        )
                        if not ok or ctx.get("aborted"):
                            log.critical(
                                "[REDIS_STREAM_ABORT] stream=%s node_id=%s reconnect_attempt=%s listener_resumed=no reason=recover_failed",
                                stream_key,
                                cfg.node_id,
                                ctx.get("reconnect_count", 0),
                            )
                            return
                        continue
                    err_str = str(e).upper()
                    if "NOGROUP" in err_str:
                        log.warning("NOGROUP detected for %s. Recreating...", stream_key)
                        await ensure_consumer_group(stream_key, group_name)
                    else:
                        log.error("Read error %s: %s", stream_key, e)
                        await asyncio.sleep(3)

        async def xautoclaim_idle_pending_loop(stream_key: str, group_name: str) -> None:
            poll = float(getattr(cfg, "redis_xautoclaim_poll_sec", 5) or 5)
            min_idle = int(getattr(cfg, "redis_xautoclaim_min_idle_ms", 60000) or 60000)
            batch = int(getattr(cfg, "redis_xautoclaim_batch", 25) or 25)
            while True:
                if ctx.get("aborted"):
                    log.critical(
                        "[REDIS_STREAM_ABORT] stream=%s node_id=%s reconnect_attempt=%s listener_resumed=no reason=xautoclaim_loop_stopped",
                        stream_key,
                        cfg.node_id,
                        ctx.get("reconnect_count", 0),
                    )
                    return
                try:
                    if not getattr(cfg, "redis_xautoclaim_enabled", True):
                        await asyncio.sleep(poll)
                        continue
                    r = ctx["client"]
                    raw = await r.execute_command(
                        "XAUTOCLAIM",
                        stream_key,
                        group_name,
                        cfg.consumer_name,
                        str(min_idle),
                        "0-0",
                        "COUNT",
                        str(batch),
                    )
                    entries = _decode_xautoclaim_entries(raw)
                    if entries:
                        log.info(
                            "[REDIS_XAUTOCLAIM] stream=%s pending_msgs=%s min_idle_ms=%s",
                            stream_key,
                            len(entries),
                            min_idle,
                        )
                    for mid, flds in entries:
                        log.info(
                            "[REDIS_XAUTOCLAIM] stream=%s msg_id=%s delivering=from_idle_pending",
                            stream_key,
                            mid,
                        )
                        await _process_message(r, cfg, mid, flds, stream_key, from_idle_pending=True)
                except Exception as e:
                    if is_readonly_error(e, _ReadOnlyError) or is_unblocked_role_change(e):
                        ok = await recover_writer_master(
                            ctx,
                            cfg,
                            log,
                            redis_asyncio,
                            stream_key=stream_key,
                            reason="xautoclaim",
                            err=e,
                            readonly_cls=_ReadOnlyError,
                        )
                        if not ok or ctx.get("aborted"):
                            log.critical(
                                "[REDIS_STREAM_ABORT] stream=%s node_id=%s reconnect_attempt=%s listener_resumed=no reason=xautoclaim_recover_failed",
                                stream_key,
                                cfg.node_id,
                                ctx.get("reconnect_count", 0),
                            )
                            return
                    else:
                        log.warning("[REDIS_XAUTOCLAIM] stream=%s error=%s", stream_key, e)
                await asyncio.sleep(poll)

        tasks = [
            read_stream(cfg.command_stream_key, cfg.consumer_group_global),
            read_stream(cfg.node_command_stream, cfg.consumer_group_node),
        ]
        if getattr(cfg, "redis_xautoclaim_enabled", True):
            tasks.extend(
                [
                    xautoclaim_idle_pending_loop(cfg.command_stream_key, cfg.consumer_group_global),
                    xautoclaim_idle_pending_loop(cfg.node_command_stream, cfg.consumer_group_node),
                ]
            )
        await asyncio.gather(*tasks)
    finally:
        _bind_writer_ctx(None)
        try:
            c = ctx.get("client")
            if c is not None:
                await c.aclose()
        except Exception:
            pass


if __name__ == "__main__":
    asyncio.run(run_gateway())
