"""One-command bootstrap and readiness check for a Windows runner node.

This tool is intentionally non-invasive:
- it never sends START_BOT or STOP_BOT
- it never clears Redis or backend state
- it never installs, starts, stops, or restarts Windows services
"""

from __future__ import annotations

import argparse
import json
import os
import re
import socket
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib import parse

if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

try:
    import redis as redis_lib
except Exception:  # pragma: no cover - dependency is optional for operator tools.
    redis_lib = None

from runner.app.shared.config import RunnerEnv, load_env
from runner.control_plane.client import LinuxBackendClient
from runner.control_plane.registration import build_runner_registration_payload
from runner.slot_manager.state_store import SlotStateStore


RUNNER_ID_RE = re.compile(r"^[A-Za-z0-9_.:-]+$")
SECRET_KEY_PARTS = (
    "password",
    "passwd",
    "pwd",
    "secret",
    "token",
    "api_key",
    "apikey",
    "authorization",
    "private_key",
    "mt5_password",
)
SENSITIVE_QUERY_KEYS = SECRET_KEY_PARTS + ("key", "auth")


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Bootstrap/register a Windows runner node and fetch Linux runner readiness."
    )
    parser.add_argument("--runner-id", default="", help="Runner id. Defaults to NODE_ID from env/.env.")
    parser.add_argument("--runner-profile", choices=["light", "normal", "heavy"], default="normal")
    parser.add_argument("--expected-bot", default="", help="Expected bot code/name for readiness, e.g. XAU-60.")
    parser.add_argument("--slots", type=int, default=0, help="Slot inventory count to advertise.")
    parser.add_argument("--backend-url", default="", help="Linux backend base URL. Defaults to BACKEND_URL.")
    parser.add_argument("--redis-url", default="", help="Redis URL. Prefer REDIS_URL/BOT_COMMAND_QUEUE_REDIS_URL in env.")
    parser.add_argument("--templates-root", default="", help="MT5 template root. Defaults to TEMPLATES_ROOT.")
    parser.add_argument("--register", action="store_true", help="POST registration payload to /api/v2/runner/register.")
    parser.add_argument("--self-check", action="store_true", help="Run TCP, Redis PING, queue, and readiness checks.")
    parser.add_argument("--pretty", action="store_true", help="Pretty-print the scrubbed CLI summary.")
    return parser.parse_args(argv)


def _project_root() -> Path:
    return Path(__file__).resolve().parents[2]


def _utc_timestamp() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _artifact_stamp() -> str:
    return datetime.now().strftime("%Y%m%d_%H%M%S")


def _string(value: Any) -> str:
    return str(value or "").strip()


def _boolish(value: Any) -> bool | None:
    if isinstance(value, bool):
        return value
    text = _string(value).lower()
    if text in {"1", "true", "yes", "ok", "online"}:
        return True
    if text in {"0", "false", "no", "blocked", "offline"}:
        return False
    return None


def _safe_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except Exception:
        return default


def _is_secret_key(key: Any) -> bool:
    lowered = _string(key).lower()
    return any(part in lowered for part in SECRET_KEY_PARTS)


def _looks_like_url(value: str) -> bool:
    try:
        parts = parse.urlsplit(value)
    except Exception:
        return False
    return bool(parts.scheme and parts.netloc)


def _redact_url(value: Any) -> str:
    text = _string(value)
    if not text:
        return ""
    try:
        parts = parse.urlsplit(text)
    except Exception:
        return text
    if not parts.scheme or not parts.netloc:
        return text
    try:
        hostname = parts.hostname or ""
        if ":" in hostname and not hostname.startswith("["):
            hostname = f"[{hostname}]"
        if parts.port is not None:
            hostname = f"{hostname}:{parts.port}"
    except Exception:
        hostname = parts.netloc.rsplit("@", 1)[-1]

    auth = ""
    try:
        if parts.username is not None:
            auth_user = parse.quote(parse.unquote(parts.username), safe="")
            auth = f"{auth_user}:***@" if parts.password is not None else f"{auth_user}@"
        elif parts.password is not None:
            auth = "***@"
    except Exception:
        auth = "***@"

    query_pairs = []
    for key, item in parse.parse_qsl(parts.query, keep_blank_values=True):
        safe_item = "***" if any(part in key.lower() for part in SENSITIVE_QUERY_KEYS) else item
        query_pairs.append((key, safe_item))
    safe_query = parse.urlencode(query_pairs)
    return parse.urlunsplit((parts.scheme, f"{auth}{hostname}", parts.path, safe_query, ""))


def _redis_password_from_url(value: Any) -> str:
    try:
        parts = parse.urlsplit(_string(value))
        return parse.unquote(parts.password or "")
    except Exception:
        return ""


def _secret_values(env: RunnerEnv | None = None, *, extra: list[str] | None = None) -> list[str]:
    values: list[str] = []
    if env is not None:
        values.extend(
            [
                _string(getattr(env, "backend_api_key", "")),
                _redis_password_from_url(getattr(env, "redis_url", "")),
            ]
        )
    for key, value in os.environ.items():
        if _is_secret_key(key):
            values.append(_string(value))
        if key in {"REDIS_URL", "BOT_COMMAND_QUEUE_REDIS_URL"}:
            values.append(_redis_password_from_url(value))
    values.extend(extra or [])
    deduped: list[str] = []
    seen: set[str] = set()
    for value in values:
        if not value or value in seen:
            continue
        seen.add(value)
        deduped.append(value)
    return deduped


def _mask_known(value: str, secrets: list[str]) -> str:
    text = _string(value)
    for secret in secrets:
        if secret and secret in text:
            text = text.replace(secret, "[REDACTED]")
    return text


def scrub_secrets(value: Any, *, key: str = "", secrets: list[str] | None = None) -> Any:
    known = list(secrets or [])
    if isinstance(value, dict):
        return {
            str(item_key): scrub_secrets(item_value, key=str(item_key), secrets=known)
            for item_key, item_value in value.items()
        }
    if isinstance(value, list):
        return [scrub_secrets(item, secrets=known) for item in value]
    if isinstance(value, tuple):
        return [scrub_secrets(item, secrets=known) for item in value]
    if isinstance(value, str):
        if _is_secret_key(key):
            return "[REDACTED]" if value else ""
        text = _redact_url(value) if _looks_like_url(value) else value
        return _mask_known(text, known)
    if _is_secret_key(key) and value is not None:
        return "[REDACTED]"
    return value


def _safe_error(exc: BaseException, secrets: list[str]) -> str:
    text = _mask_known(str(exc), secrets)
    if _looks_like_url(text):
        return _redact_url(text)
    return text


def _tcp_target(url: str, *, default_port: int) -> tuple[str, int]:
    parts = parse.urlsplit(_string(url))
    if not parts.scheme or not parts.hostname:
        raise ValueError("invalid_url")
    port = parts.port or default_port
    return parts.hostname, int(port)


def check_tcp_url(name: str, url: str, *, default_port: int, timeout_sec: float = 3.0) -> dict[str, Any]:
    result: dict[str, Any] = {
        "name": name,
        "ok": False,
        "target": _redact_url(url),
    }
    try:
        host, port = _tcp_target(url, default_port=default_port)
        result["host"] = host
        result["port"] = port
        started = time.perf_counter()
        with socket.create_connection((host, port), timeout=timeout_sec):
            pass
        result["latency_ms"] = round((time.perf_counter() - started) * 1000, 1)
        result["ok"] = True
    except Exception as exc:
        result["error"] = str(exc)
    return result


def _readline(sock: socket.socket) -> bytes:
    data = bytearray()
    while True:
        chunk = sock.recv(1)
        if not chunk:
            raise RuntimeError("redis_connection_closed")
        data.extend(chunk)
        if data.endswith(b"\r\n"):
            return bytes(data[:-2])


def _read_exact(sock: socket.socket, length: int) -> bytes:
    data = bytearray()
    while len(data) < length:
        chunk = sock.recv(length - len(data))
        if not chunk:
            raise RuntimeError("redis_connection_closed")
        data.extend(chunk)
    return bytes(data)


def _read_resp(sock: socket.socket) -> Any:
    line = _readline(sock)
    prefix = line[:1]
    payload = line[1:]
    if prefix == b"+":
        return payload.decode("utf-8", errors="replace")
    if prefix == b"-":
        raise RuntimeError(payload.decode("utf-8", errors="replace"))
    if prefix == b":":
        return int(payload)
    if prefix == b"$":
        length = int(payload)
        if length < 0:
            return None
        data = _read_exact(sock, length)
        _read_exact(sock, 2)
        return data.decode("utf-8", errors="replace")
    if prefix == b"*":
        count = int(payload)
        return [_read_resp(sock) for _ in range(max(0, count))]
    raise RuntimeError("redis_protocol_error")


def _send_resp(sock: socket.socket, *items: Any) -> Any:
    encoded = [str(item).encode("utf-8") for item in items]
    frame = bytearray(f"*{len(encoded)}\r\n".encode("ascii"))
    for item in encoded:
        frame.extend(f"${len(item)}\r\n".encode("ascii"))
        frame.extend(item)
        frame.extend(b"\r\n")
    sock.sendall(bytes(frame))
    return _read_resp(sock)


class RawRedisClient:
    def __init__(self, redis_url: str, *, timeout_sec: float = 3.0) -> None:
        self._redis_url = redis_url
        self._timeout_sec = timeout_sec
        self._sock: socket.socket | None = None

    def __enter__(self) -> "RawRedisClient":
        parts = parse.urlsplit(self._redis_url)
        if parts.scheme == "rediss":
            raise RuntimeError("rediss_requires_redis_library")
        host = parts.hostname or ""
        port = parts.port or 6379
        self._sock = socket.create_connection((host, port), timeout=self._timeout_sec)
        self._sock.settimeout(self._timeout_sec)
        username = parse.unquote(parts.username or "")
        password = parse.unquote(parts.password or "")
        if password:
            if username:
                _send_resp(self._sock, "AUTH", username, password)
            else:
                _send_resp(self._sock, "AUTH", password)
        db = _safe_int((parts.path or "/0").strip("/").split("/", 1)[0], 0)
        if db:
            _send_resp(self._sock, "SELECT", db)
        return self

    def __exit__(self, *_exc: Any) -> None:
        if self._sock is not None:
            try:
                self._sock.close()
            except Exception:
                pass

    def ping(self) -> bool:
        if self._sock is None:
            raise RuntimeError("redis_not_connected")
        return str(_send_resp(self._sock, "PING")).upper() == "PONG"

    def type(self, key: str) -> str:
        if self._sock is None:
            raise RuntimeError("redis_not_connected")
        return _string(_send_resp(self._sock, "TYPE", key)).lower()

    def length(self, key: str, key_type: str) -> int | None:
        if self._sock is None:
            raise RuntimeError("redis_not_connected")
        if key_type == "list":
            return int(_send_resp(self._sock, "LLEN", key))
        if key_type == "stream":
            return int(_send_resp(self._sock, "XLEN", key))
        if key_type == "set":
            return int(_send_resp(self._sock, "SCARD", key))
        if key_type == "zset":
            return int(_send_resp(self._sock, "ZCARD", key))
        if key_type == "hash":
            return int(_send_resp(self._sock, "HLEN", key))
        if key_type == "string":
            return int(_send_resp(self._sock, "STRLEN", key))
        if key_type == "none":
            return 0
        return None


def _redis_type(value: Any) -> str:
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace").lower()
    return _string(value).lower()


def _queue_length_redis_py(client: Any, key: str, key_type: str) -> int | None:
    if key_type == "list":
        return int(client.llen(key))
    if key_type == "stream":
        return int(client.xlen(key))
    if key_type == "set":
        return int(client.scard(key))
    if key_type == "zset":
        return int(client.zcard(key))
    if key_type == "hash":
        return int(client.hlen(key))
    if key_type == "string":
        return int(client.strlen(key))
    if key_type == "none":
        return 0
    return None


def check_redis(redis_url: str, queue_keys: dict[str, str], *, timeout_sec: float = 3.0, secrets: list[str] | None = None) -> dict[str, Any]:
    result: dict[str, Any] = {
        "ok": False,
        "target": _redact_url(redis_url),
        "ping": {"ok": False},
        "queues": {},
    }
    known = list(secrets or [])
    if redis_lib is not None:
        client = None
        try:
            client = redis_lib.from_url(
                redis_url,
                socket_connect_timeout=timeout_sec,
                socket_timeout=timeout_sec,
                decode_responses=True,
            )
            result["ping"]["ok"] = bool(client.ping())
            for label, key in queue_keys.items():
                key_type = _redis_type(client.type(key))
                result["queues"][label] = {
                    "key": key,
                    "exists": key_type != "none",
                    "type": key_type,
                    "length": _queue_length_redis_py(client, key, key_type),
                }
            result["ok"] = bool(result["ping"]["ok"])
            return result
        except Exception as exc:
            result["error"] = _safe_error(exc, known)
        finally:
            if client is not None:
                try:
                    client.close()
                except Exception:
                    pass

    try:
        with RawRedisClient(redis_url, timeout_sec=timeout_sec) as client:
            result["ping"]["ok"] = client.ping()
            for label, key in queue_keys.items():
                key_type = client.type(key)
                result["queues"][label] = {
                    "key": key,
                    "exists": key_type != "none",
                    "type": key_type,
                    "length": client.length(key, key_type),
                }
            result["ok"] = bool(result["ping"]["ok"])
    except Exception as exc:
        result["error"] = _safe_error(exc, known)
    return result


def _git_commit(root: Path) -> str:
    env_sha = _string(os.getenv("RUNNER_GIT_SHA"))
    if env_sha:
        return env_sha
    try:
        proc = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=str(root),
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=3,
            check=False,
        )
        return _string(proc.stdout) or "unknown"
    except Exception:
        return "unknown"


def _apply_cli_env(args: argparse.Namespace) -> None:
    if _string(args.runner_id):
        os.environ["NODE_ID"] = _string(args.runner_id)
    if _string(args.backend_url):
        os.environ["BACKEND_URL"] = _string(args.backend_url).rstrip("/")
        os.environ["RUNNER_CONTROL_PLANE_URL"] = _string(args.backend_url).rstrip("/")
    if _string(args.redis_url):
        os.environ["REDIS_URL"] = _string(args.redis_url)
        os.environ["BOT_COMMAND_QUEUE_REDIS_URL"] = _string(args.redis_url)
    if _string(args.templates_root):
        os.environ["TEMPLATES_ROOT"] = _string(args.templates_root)
    if int(args.slots or 0) > 0:
        os.environ["MT5_MAX_INSTANCES"] = str(int(args.slots))
        os.environ["MAX_SLOTS"] = str(int(args.slots))
    os.environ["RUNNER_PROFILE_CLASS"] = _string(args.runner_profile) or "normal"


def validate_config(
    *,
    env: RunnerEnv,
    runner_id: str,
    templates_root: Path,
    backend_url: str,
    redis_url: str,
    require_backend_auth: bool,
    slots: int,
) -> dict[str, Any]:
    blockers: list[str] = []
    warnings: list[str] = []

    if not runner_id:
        blockers.append("runner_id_missing")
    elif not RUNNER_ID_RE.match(runner_id):
        blockers.append("runner_id_invalid")
    if slots <= 0:
        blockers.append("slots_must_be_positive")
    if not backend_url:
        blockers.append("backend_url_missing")
    else:
        parts = parse.urlsplit(backend_url)
        if parts.scheme not in {"http", "https"} or not parts.hostname:
            blockers.append("backend_url_invalid")
    if not redis_url:
        blockers.append("redis_url_missing")
    else:
        parts = parse.urlsplit(redis_url)
        if parts.scheme not in {"redis", "rediss"} or not parts.hostname:
            blockers.append("redis_url_invalid")
    if not templates_root.is_dir():
        blockers.append("templates_root_missing")
    elif not (templates_root / "terminal64.exe").is_file():
        blockers.append("templates_root_missing_terminal64")
    if require_backend_auth and not _string(getattr(env, "backend_api_key", "")):
        blockers.append("backend_api_key_missing")
    if not (_string(os.getenv("REDIS_URL")) or _string(os.getenv("BOT_COMMAND_QUEUE_REDIS_URL"))):
        warnings.append("redis_url_defaulted")

    return {
        "ok": not blockers,
        "blockers": blockers,
        "warnings": warnings,
        "templates_root": str(templates_root),
    }


def _slot_state_text(slot: dict[str, Any]) -> str:
    return _string(
        slot.get("status")
        or slot.get("state")
        or slot.get("control_plane_state")
        or (slot.get("metadata") or {}).get("control_plane_state")
        or (slot.get("metadata") or {}).get("runner_state")
    ).lower()


def summarize_slots(slots: Any) -> dict[str, int]:
    summary = {"ready": 0, "degraded": 0, "broken": 0, "available": 0, "total": 0}
    if isinstance(slots, dict):
        for key in ("ready", "ready_count"):
            if key in slots:
                summary["ready"] = _safe_int(slots.get(key))
                break
        for key in ("degraded", "degraded_count"):
            if key in slots:
                summary["degraded"] = _safe_int(slots.get(key))
                break
        for key in ("broken", "broken_count"):
            if key in slots:
                summary["broken"] = _safe_int(slots.get(key))
                break
        for key in ("available", "available_count"):
            if key in slots:
                summary["available"] = _safe_int(slots.get(key))
                break
        for key in ("total", "total_count"):
            if key in slots:
                summary["total"] = _safe_int(slots.get(key))
                break
        for nested_key in ("items", "slots", "inventory", "slot_inventory"):
            nested = slots.get(nested_key)
            if isinstance(nested, list):
                nested_summary = summarize_slots(nested)
                return {**summary, **{k: max(summary.get(k, 0), v) for k, v in nested_summary.items()}}
        return summary
    if not isinstance(slots, list):
        return summary
    summary["total"] = len(slots)
    for slot in slots:
        if not isinstance(slot, dict):
            continue
        state = _slot_state_text(slot)
        metadata = dict(slot.get("metadata") or {})
        available = _boolish(slot.get("available_for_new_account"))
        if available is None:
            available = _boolish(metadata.get("available_for_new_account"))
        if state in {"ready", "warm", "online"}:
            summary["ready"] += 1
        if state == "degraded":
            summary["degraded"] += 1
        if state == "broken":
            summary["broken"] += 1
        if available is True or (available is None and state in {"ready", "warm", "online"}):
            summary["available"] += 1
    return summary


def _extract_readiness_payload(response: dict[str, Any]) -> dict[str, Any]:
    data = response.get("data") if isinstance(response, dict) else {}
    if isinstance(data, dict):
        return {**response, **data}
    return dict(response or {})


def _bot_catalog_summary(source: dict[str, Any], expected_bot: str) -> dict[str, Any]:
    catalog = source.get("bot_catalog")
    available_bots = list(source.get("available_bots") or [])
    available_names = list(source.get("available_bot_names") or [])
    if isinstance(catalog, dict):
        for value in list(catalog.get("bot_codes") or []):
            code = _string(value)
            if code and code not in available_bots:
                available_bots.append(code)
        for item in list(catalog.get("bots") or []):
            if not isinstance(item, dict):
                continue
            for key in ("bot_code", "bot_id"):
                value = _string(item.get(key))
                if value and value not in available_bots:
                    available_bots.append(value)
            name = _string(item.get("bot_name"))
            if name and name not in available_names:
                available_names.append(name)
    expected = _string(expected_bot)
    names_lower = {item.lower() for item in available_bots + available_names}
    expected_available = expected.lower() in names_lower if expected else None
    return {
        "available": bool(available_bots or available_names or catalog),
        "expected_bot": expected or None,
        "expected_bot_available": expected_available,
        "count": len(set(available_bots + available_names)),
    }


def _queue_summary(checks: dict[str, Any], readiness: dict[str, Any] | None = None) -> dict[str, Any]:
    queues = dict((checks.get("redis") or {}).get("queues") or {})
    if readiness and isinstance(readiness.get("queues"), dict):
        for key, value in readiness["queues"].items():
            queues.setdefault(key, value)
    return queues


def write_artifact(report: dict[str, Any], logs_dir: Path, *, secrets: list[str] | None = None) -> tuple[Path, dict[str, Any]]:
    logs_dir.mkdir(parents=True, exist_ok=True)
    path = logs_dir / f"bootstrap_node_{_artifact_stamp()}.json"
    scrubbed = scrub_secrets(report, secrets=list(secrets or []))
    path.write_text(json.dumps(scrubbed, ensure_ascii=False, indent=2), encoding="utf-8")
    return path, scrubbed


def build_summary(report: dict[str, Any]) -> dict[str, Any]:
    readiness = dict(report.get("readiness") or {})
    checks = dict(report.get("checks") or {})
    registration = dict(report.get("registration") or {})
    local_slots = summarize_slots((registration.get("payload") or {}).get("slots"))
    readiness_slots = summarize_slots(readiness.get("slots"))
    slots = readiness_slots if readiness_slots.get("total") else local_slots
    return {
        "runner_id": report.get("runner_id"),
        "windows_commit": report.get("windows_commit"),
        "backend_url": report.get("backend_url"),
        "redis_target": report.get("redis_target"),
        "registered": "yes" if registration.get("posted") else "no",
        "readiness": {
            "ok": readiness.get("ok"),
            "safe_to_accept_users": readiness.get("safe_to_accept_users"),
        },
        "blockers": list(report.get("blockers") or []),
        "slots": {
            "ready": slots.get("ready", 0),
            "degraded": slots.get("degraded", 0),
            "broken": slots.get("broken", 0),
            "available": slots.get("available", 0),
        },
        "queues": _queue_summary(checks, readiness),
        "bot_catalog": report.get("bot_catalog") or {},
        "artifact_path": report.get("artifact_path"),
    }


def run_bootstrap(args: argparse.Namespace) -> tuple[dict[str, Any], dict[str, Any]]:
    load_env()
    _apply_cli_env(args)
    env = RunnerEnv()

    runner_id = _string(args.runner_id) or _string(env.node_id)
    runner_profile = _string(args.runner_profile) or _string(os.getenv("RUNNER_PROFILE_CLASS")) or "normal"
    slots = int(args.slots or env.max_slots)
    templates_root = Path(_string(args.templates_root) or _string(env.templates_root)).expanduser()
    if not templates_root.is_absolute():
        templates_root = (_project_root() / templates_root).resolve()
    backend_url = _string(args.backend_url) or _string(env.backend_url)
    redis_url = _string(args.redis_url) or _string(env.redis_url)
    queue_keys = {
        "verification": f"mt5:runner:{runner_id}:verification",
        "commands": f"mt5:runner:{runner_id}:commands",
    }
    secrets = _secret_values(env)

    validation = validate_config(
        env=env,
        runner_id=runner_id,
        templates_root=templates_root,
        backend_url=backend_url,
        redis_url=redis_url,
        require_backend_auth=bool(args.register or args.self_check),
        slots=slots,
    )
    blockers = list(validation.get("blockers") or [])
    checks: dict[str, Any] = {}

    state_store = SlotStateStore(env.storage_dir / "slot_registry", runner_id, runner_profile)
    records = list(state_store.load_all(slots).values())
    registration_payload = build_runner_registration_payload(
        env=env,
        runner_id=runner_id,
        runner_profile=runner_profile,
        records=records,
    )

    registration: dict[str, Any] = {
        "requested": bool(args.register),
        "posted": False,
        "payload": registration_payload,
        "response": None,
    }
    readiness: dict[str, Any] = {
        "requested": bool(args.register or args.self_check),
        "called": False,
        "ok": None,
        "safe_to_accept_users": None,
        "blockers": [],
    }

    if args.self_check or args.register:
        backend_port = 443 if parse.urlsplit(backend_url).scheme == "https" else 80
        checks["backend_tcp"] = check_tcp_url("backend", backend_url, default_port=backend_port)
        checks["redis_tcp"] = check_tcp_url("redis", redis_url, default_port=6379)
        checks["redis"] = check_redis(redis_url, queue_keys, secrets=secrets)
        if not checks["backend_tcp"].get("ok"):
            blockers.append("backend_tcp_unreachable")
        if not checks["redis_tcp"].get("ok"):
            blockers.append("redis_tcp_unreachable")
        if not checks["redis"].get("ping", {}).get("ok"):
            blockers.append("redis_ping_failed")

    client = LinuxBackendClient(env)
    can_call_backend = bool(backend_url and _string(env.backend_api_key))
    if args.register:
        if validation.get("ok") and can_call_backend:
            try:
                registration["response"] = client.post_runner_registration(registration_payload)
                registration["posted"] = True
            except Exception as exc:
                registration["error"] = _safe_error(exc, secrets)
                blockers.append("runner_registration_failed")
        else:
            registration["skipped_reason"] = "validation_failed_or_backend_auth_missing"
            blockers.append("runner_registration_skipped")

    if args.register or args.self_check:
        if can_call_backend:
            try:
                response = client.fetch_runner_readiness(runner_id, expected_bot=_string(args.expected_bot) or None)
                payload = _extract_readiness_payload(response)
                readiness.update(payload)
                readiness["called"] = True
                readiness["ok"] = _boolish(payload.get("ok"))
                readiness["safe_to_accept_users"] = _boolish(payload.get("safe_to_accept_users"))
                readiness["blockers"] = list(payload.get("blockers") or [])
                for blocker in readiness["blockers"]:
                    blockers.append(_string(blocker))
            except Exception as exc:
                readiness["error"] = _safe_error(exc, secrets)
                blockers.append("runner_readiness_failed")
        else:
            readiness["skipped_reason"] = "backend_auth_missing"

    report: dict[str, Any] = {
        "tool": "runner.tools.bootstrap_node",
        "created_at": _utc_timestamp(),
        "runner_id": runner_id,
        "runner_profile": runner_profile,
        "expected_bot": _string(args.expected_bot),
        "windows_commit": _git_commit(_project_root()),
        "backend_url": _redact_url(backend_url),
        "redis_target": _redact_url(redis_url),
        "templates_root": str(templates_root),
        "self_check_requested": bool(args.self_check),
        "validation": validation,
        "checks": checks,
        "registration": registration,
        "readiness": readiness,
        "blockers": [item for item in blockers if item],
        "bot_catalog": _bot_catalog_summary(
            readiness if readiness.get("called") else registration_payload,
            _string(args.expected_bot),
        ),
        "notes": [
            "no_start_bot",
            "no_stop_bot",
            "no_service_install_or_start",
            "no_redis_or_db_clear",
        ],
    }
    artifact_path, scrubbed = write_artifact(report, env.logs_dir, secrets=secrets)
    scrubbed["artifact_path"] = str(artifact_path)
    artifact_path.write_text(json.dumps(scrubbed, ensure_ascii=False, indent=2), encoding="utf-8")
    return report, scrubbed


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    _raw, report = run_bootstrap(args)
    summary = build_summary(report)
    sys.stdout.write(json.dumps(summary, ensure_ascii=False, indent=2 if args.pretty else None))
    sys.stdout.write("\n")
    return 0 if not summary.get("blockers") else 2


if __name__ == "__main__":
    raise SystemExit(main())
