"""Redis replication role checks for writer/master-only stream consumers (Windows runner gateway)."""
from __future__ import annotations

import asyncio
import re
from typing import Any
from urllib.parse import urlparse


async def async_replication_role(client: Any) -> str:
    try:
        info = await client.info("replication")
        return str(info.get("role") or "").strip().lower() or "unknown"
    except Exception:
        return "unknown"


def redis_url_label(url: str) -> str:
    raw = (url or "").strip()
    if not raw:
        return "(empty)"
    try:
        p = urlparse(raw)
        host = p.hostname or "?"
        port = f":{p.port}" if p.port else ""
        db = p.path if p.path and p.path not in ("/", "") else ""
        auth = "auth=***" if p.password else ("user=***" if p.username else "")
        scheme = p.scheme or "redis"
        return f"{scheme}://{host}{port}{db} {auth}".strip()
    except Exception:
        return re.sub(r":([^:@/]+)@", r":***@", raw)


def is_readonly_error(exc: BaseException, readonly_cls: type[BaseException] | None) -> bool:
    if readonly_cls is not None and isinstance(exc, readonly_cls):
        return True
    s = str(exc).upper()
    return (
        "READONLY" in s
        or "READ ONLY" in s
        or "READ-ONLY" in s
        or "YOU CAN'T WRITE" in s
        or "CAN'T WRITE AGAINST A READ" in s
    )


def is_unblocked_role_change(exc: BaseException) -> bool:
    s = str(exc).upper()
    return "UNBLOCKED" in s and ("REPLICA" in s or "MASTER" in s)


def _cfg_bool(cfg: Any, name: str, default: bool) -> bool:
    return bool(getattr(cfg, name, default))


def _cfg_float(cfg: Any, name: str, default: float) -> float:
    try:
        return float(getattr(cfg, name, default))
    except Exception:
        return default


def _cfg_int(cfg: Any, name: str, default: int) -> int:
    try:
        return int(getattr(cfg, name, default))
    except Exception:
        return default


async def startup_master_gate(ctx: dict[str, Any], cfg: Any, log: Any, redis_asyncio: Any) -> bool:
    if not _cfg_bool(cfg, "redis_role_enforce_master", True):
        log.info(
            "[REDIS_ROLE_CHECK] stream=(startup) node_id=%s enforcement=off url=%s",
            getattr(cfg, "node_id", "-"),
            redis_url_label(getattr(cfg, "redis_url", "")),
        )
        return True

    lock = ctx["lock"]
    abort_after = _cfg_int(cfg, "redis_reconnect_abort_after", 0)
    initial = max(0.5, _cfg_float(cfg, "redis_role_retry_initial_sec", 2.0))
    max_sec = max(initial, _cfg_float(cfg, "redis_role_retry_max_sec", 60.0))

    async with lock:
        attempt = 0
        cur: Any = ctx["client"]
        while True:
            attempt += 1
            role = await async_replication_role(cur)
            log.info(
                "[REDIS_ROLE_CHECK] stream=(startup) node_id=%s role=%s reconnect_attempt=%s listener_resumed=no url=%s",
                getattr(cfg, "node_id", "-"),
                role,
                attempt,
                redis_url_label(getattr(cfg, "redis_url", "")),
            )
            if role == "master":
                ctx["client"] = cur
                log.info(
                    "[REDIS_STREAM_RESUME] stream=(startup) node_id=%s role=%s reconnect_attempt=%s listener_resumed=yes",
                    getattr(cfg, "node_id", "-"),
                    role,
                    attempt,
                )
                return True

            log.critical(
                "[REDIS_ROLE_INVALID] stream=(startup) node_id=%s role=%s reconnect_attempt=%s listener_resumed=no - REDIS_URL must be the Redis master (writer)",
                getattr(cfg, "node_id", "-"),
                role,
                attempt,
            )
            if abort_after > 0 and attempt > abort_after:
                log.critical(
                    "[REDIS_STREAM_ABORT] stream=(startup) node_id=%s reconnect_attempt=%s listener_resumed=no reason=abort_after_config",
                    getattr(cfg, "node_id", "-"),
                    attempt,
                )
                ctx["aborted"] = True
                return False

            try:
                await cur.aclose()
            except Exception:
                pass
            delay = min(max_sec, initial * (2 ** (attempt - 1)))
            log.warning(
                "[REDIS_RECONNECT] stream=(startup) node_id=%s reason=not_master role=%s sleep_sec=%s reconnect_attempt=%s",
                getattr(cfg, "node_id", "-"),
                role,
                delay,
                attempt,
            )
            await asyncio.sleep(delay)
            cur = redis_asyncio.from_url(getattr(cfg, "redis_url", ""), decode_responses=True)


async def recover_writer_master(
    ctx: dict[str, Any],
    cfg: Any,
    log: Any,
    redis_asyncio: Any,
    *,
    stream_key: str,
    reason: str,
    err: BaseException | None,
    readonly_cls: type[BaseException] | None,
) -> bool:
    if not _cfg_bool(cfg, "redis_role_enforce_master", True):
        log.warning(
            "[REDIS_RECONNECT] stream=%s node_id=%s reason=%s enforcement=off skip_role_wait=yes",
            stream_key,
            getattr(cfg, "node_id", "-"),
            reason,
        )
        return True

    lock = ctx["lock"]
    abort_after = _cfg_int(cfg, "redis_reconnect_abort_after", 0)
    initial = max(0.5, _cfg_float(cfg, "redis_role_retry_initial_sec", 2.0))
    max_sec = max(initial, _cfg_float(cfg, "redis_role_retry_max_sec", 60.0))

    async with lock:
        ctx["reconnect_count"] = int(ctx.get("reconnect_count") or 0) + 1
        n = int(ctx["reconnect_count"])

        if abort_after > 0 and n > abort_after:
            log.critical(
                "[REDIS_STREAM_ABORT] stream=%s node_id=%s reconnect_attempt=%s listener_resumed=no reason=max_reconnects",
                stream_key,
                getattr(cfg, "node_id", "-"),
                n,
            )
            ctx["aborted"] = True
            return False

        if err is not None and is_readonly_error(err, readonly_cls):
            log.error(
                "[REDIS_READONLY_ERROR] stream=%s node_id=%s reconnect_attempt=%s err=%s",
                stream_key,
                getattr(cfg, "node_id", "-"),
                n,
                err,
            )
        elif err is not None and is_unblocked_role_change(err):
            log.error(
                "[REDIS_READONLY_ERROR] stream=%s node_id=%s reconnect_attempt=%s err=%s (blocking op unblocked; likely role change)",
                stream_key,
                getattr(cfg, "node_id", "-"),
                n,
                err,
            )
        else:
            log.error(
                "[REDIS_READONLY_ERROR] stream=%s node_id=%s reconnect_attempt=%s err=%s",
                stream_key,
                getattr(cfg, "node_id", "-"),
                n,
                err,
            )

        log.warning(
            "[REDIS_RECONNECT] stream=%s node_id=%s reason=%s reconnect_attempt=%s url=%s",
            stream_key,
            getattr(cfg, "node_id", "-"),
            reason,
            n,
            redis_url_label(getattr(cfg, "redis_url", "")),
        )

        try:
            old = ctx.get("client")
            if old is not None:
                await old.aclose()
        except Exception:
            pass

        backoff = initial
        inner = 0
        while not ctx.get("aborted"):
            inner += 1
            fresh = redis_asyncio.from_url(getattr(cfg, "redis_url", ""), decode_responses=True)
            role = await async_replication_role(fresh)
            log.info(
                "[REDIS_ROLE_CHECK] stream=%s node_id=%s role=%s reconnect_attempt=%s inner_try=%s listener_resumed=no",
                stream_key,
                getattr(cfg, "node_id", "-"),
                role,
                n,
                inner,
            )
            if role == "master":
                ctx["client"] = fresh
                log.info(
                    "[REDIS_STREAM_RESUME] stream=%s node_id=%s role=%s reconnect_attempt=%s listener_resumed=yes",
                    stream_key,
                    getattr(cfg, "node_id", "-"),
                    role,
                    n,
                )
                return True

            log.error(
                "[REDIS_ROLE_INVALID] stream=%s node_id=%s role=%s reconnect_attempt=%s inner_try=%s listener_resumed=no",
                stream_key,
                getattr(cfg, "node_id", "-"),
                role,
                n,
                inner,
            )
            try:
                await fresh.aclose()
            except Exception:
                pass
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, max_sec)

        return False