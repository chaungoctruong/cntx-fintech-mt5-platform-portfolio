# -*- coding: utf-8 -*-
"""
MANDATORY: Read repository-root AGENTS.md before editing architecture, runner networking, or execution behavior.
Run this on the Windows runner host before enabling live Linux backend integration.
"""
from __future__ import annotations

import argparse
import json
import os
import socket
import sys
from pathlib import Path
from typing import Any
from urllib import error, parse, request

try:
    import redis as redis_lib
except ImportError:
    redis_lib = None

try:
    from runner.app.shared.config import RunnerEnv, ensure_required_env, live_backend_env_missing, load_env
except Exception:
    try:
        from shared.config import RunnerEnv, ensure_required_env, live_backend_env_missing, load_env
    except Exception:
        RunnerEnv = None
        ensure_required_env = None
        live_backend_env_missing = None
        load_env = None


def parse_args() -> argparse.Namespace:
    ap = argparse.ArgumentParser(description="Check Windows runner live connectivity to Linux backend and Redis")
    ap.add_argument("--write-probe", action="store_true", help="POST a probe heartbeat and probe event to backend")
    ap.add_argument("--timeout", type=float, default=8.0, help="TCP and HTTP timeout in seconds")
    return ap.parse_args()


def parse_host_port(url: str, default_port: int) -> tuple[str, int]:
    raw = str(url or "").strip()
    if not raw:
        return "", default_port

    parsed = parse.urlparse(raw if "://" in raw else f"tcp://{raw}")
    host = (parsed.hostname or "").strip()
    if not host:
        return raw, default_port
    if parsed.port:
        return host, int(parsed.port)
    if parsed.scheme == "https":
        return host, 443
    if parsed.scheme == "http":
        return host, 80
    if parsed.scheme == "tcp":
        return host, default_port
    if parsed.scheme == "rediss":
        return host, 6380
    if parsed.scheme == "redis":
        return host, 6379
    return host, default_port


def print_header(title: str) -> None:
    print(f"\n=== {title} ===")


def ok(msg: str) -> None:
    print(f"[OK] {msg}")


def warn(msg: str) -> None:
    print(f"[WARN] {msg}")


def fail(msg: str) -> None:
    print(f"[FAIL] {msg}")


def mask_url_secret(url: str) -> str:
    raw = str(url or "").strip()
    if not raw:
        return raw
    parsed = parse.urlparse(raw if "://" in raw else f"tcp://{raw}")
    if not parsed.username and not parsed.password:
        return raw
    host = parsed.hostname or ""
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    netloc = host
    if parsed.port:
        netloc = f"{netloc}:{parsed.port}"
    if parsed.username:
        netloc = f"{parsed.username}:***@{netloc}"
    return parse.urlunparse((parsed.scheme, netloc, parsed.path, parsed.params, parsed.query, parsed.fragment))


def check_tcp(host: str, port: int, label: str, timeout: float, *, required: bool = True) -> bool:
    report = fail if required else warn
    try:
        with socket.create_connection((host, port), timeout=timeout):
            ok(f"{label}: {host}:{port} reachable")
            return True
    except socket.timeout:
        report(f"{label}: {host}:{port} timeout")
    except socket.gaierror as exc:
        report(f"{label}: {host}:{port} DNS error: {exc}")
    except ConnectionRefusedError:
        report(f"{label}: {host}:{port} connection refused")
    except Exception as exc:
        report(f"{label}: {host}:{port} {exc}")
    return False


def _http_error_detail(exc: error.HTTPError) -> str:
    try:
        body = exc.read().decode("utf-8", errors="ignore").strip()
    except Exception:
        body = ""
    if not body:
        return ""
    try:
        payload = json.loads(body)
    except Exception:
        return body
    detail = payload.get("detail")
    return str(detail).strip() if detail is not None else body


def http_probe(url: str, *, headers: dict[str, str], timeout: float) -> tuple[bool, str]:
    req = request.Request(
        url,
        headers={
            "Accept": "application/json",
            "User-Agent": "curl/8.7.1",
            **headers,
        },
        method="GET",
    )
    try:
        with request.urlopen(req, timeout=timeout) as resp:
            return True, f"HTTP {resp.status}"
    except error.HTTPError as exc:
        detail = _http_error_detail(exc)
        if exc.code in (401, 403):
            return False, f"HTTP {exc.code} ({detail or 'auth_failed'})"
        # Route exists but probe resource is intentionally missing.
        if exc.code == 404 and detail and detail.lower() != "not found":
            return True, f"HTTP 404 ({detail})"
        if exc.code == 422:
            return True, f"HTTP 422 ({detail or 'validation_error'})"
        return False, f"HTTP {exc.code} ({detail or 'error'})"
    except Exception as exc:
        return False, str(exc)


def post_probe(url: str, *, headers: dict[str, str], payload: dict[str, Any], timeout: float) -> tuple[bool, str]:
    req = request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Accept": "application/json",
            "User-Agent": "curl/8.7.1",
            **headers,
            "Content-Type": "application/json",
        },
        method="POST",
    )
    try:
        with request.urlopen(req, timeout=timeout) as resp:
            return True, f"HTTP {resp.status}"
    except error.HTTPError as exc:
        return False, f"HTTP {exc.code}"
    except Exception as exc:
        return False, str(exc)


def main() -> int:
    args = parse_args()
    if callable(load_env):
        load_env()

    print_header("Windows Runner Live Bring-Up Check")
    root = Path(__file__).resolve().parents[2]
    ok(f"repo_root={root}")

    if RunnerEnv is None:
        fail("RunnerEnv import failed")
        return 1

    env = RunnerEnv()
    missing: list[str] = []
    for key, value in {
        "TEMPLATES_ROOT": env.templates_root,
    }.items():
        if not str(value or "").strip():
            missing.append(key)
    if callable(live_backend_env_missing):
        missing.extend([key for key in live_backend_env_missing() if key not in missing])
    else:
        for key, value in {
            "NODE_ID": os.getenv("NODE_ID") or os.getenv("RUNNER_ID"),
            "BACKEND_URL": env.backend_url,
            "BACKEND_API_KEY": env.backend_api_key,
            "REDIS_URL": os.getenv("REDIS_URL") or os.getenv("BOT_COMMAND_QUEUE_REDIS_URL"),
        }.items():
            if not str(value or "").strip():
                missing.append(key)

    print_header("Environment")
    if missing:
        for key in missing:
            fail(f"{key} is empty")
        example = root / "runner" / "config" / "live_backend.env.example"
        warn(f"Set the missing values in .env before attempting live startup. Example: {example}")
        return 1

    ok(f"NODE_ID={env.node_id}")
    ok(f"TEMPLATES_ROOT={env.templates_root}")
    ok(f"BACKEND_URL={env.backend_url}")
    ok(f"BACKEND_RUNNER_API_PREFIX={env.backend_runner_api_prefix}")
    ok(f"RUNNER_TRANSPORT={getattr(env, 'runner_transport', 'redis_queue')}")
    ok(f"REDIS_URL={mask_url_secret(env.redis_url)}")
    ok(f"runner_command_queue={env.runner_command_queue_key}")
    ok(f"runner_verification_queue={env.runner_verification_queue_key}")
    ok(f"execution_command_stream={env.execution_command_stream_key}")
    ok(f"execution_event_stream={env.execution_event_stream_key}")

    templates_root = Path(env.templates_root).resolve()
    if templates_root.is_dir():
        ok(f"TEMPLATES_ROOT exists: {templates_root}")
    else:
        fail(f"TEMPLATES_ROOT missing on disk: {templates_root}")
        return 1

    print_header("TCP Connectivity")
    backend_host, backend_port = parse_host_port(env.backend_url, 8001)
    backend_tcp = check_tcp(backend_host, backend_port, "Linux backend", args.timeout)
    if not backend_tcp:
        return 1

    print_header("Redis")
    redis_host, redis_port = parse_host_port(env.redis_url, 6379)
    redis_tcp = check_tcp(redis_host, redis_port, "Redis", args.timeout, required=True)
    if not redis_tcp:
        return 1
    if redis_lib is None:
        warn("python redis package is unavailable, skipping Redis PING/type checks")
    else:
        try:
            client = redis_lib.from_url(
                env.redis_url,
                decode_responses=True,
                socket_connect_timeout=max(1.0, float(args.timeout)),
                socket_timeout=max(1.0, float(args.timeout)),
            )
            pong = client.ping()
            ok(f"Redis PING={pong}")
            for key in (
                env.runner_command_queue_key,
                env.runner_verification_queue_key,
                env.execution_command_stream_key,
                env.execution_event_stream_key,
            ):
                key_type = str(client.type(key) or "none")
                ok(f"Redis key type {key} => {key_type}")
            client.close()
        except Exception as exc:
            fail(f"Redis protocol check failed: {exc}")
            return 1

    print_header("Backend Routes")
    headers = {}
    if env.backend_api_key:
        headers[getattr(env, "backend_api_header_name", "X-Backend-Api-Key")] = env.backend_api_key
        if bool(getattr(env, "backend_auth_bearer_enabled", True)):
            headers["Authorization"] = f"Bearer {env.backend_api_key}"
        ok("BACKEND_API_KEY configured")
    else:
        warn("BACKEND_API_KEY is empty; authenticated routes may return 401/403")

    probes = [
        (f"{env.backend_url}{env.backend_runner_api_prefix}/bootstrap", "GET runner bootstrap route"),
        (f"{env.backend_url}{env.backend_runner_api_prefix}/commands/probe-command-id", "GET command route"),
        (f"{env.backend_url}{env.backend_runner_api_prefix}/deployments/probe-deployment-id/package", "GET package route"),
        (f"{env.backend_url}{env.backend_runner_api_prefix}/accounts/probe-account-id/bundle", "GET account bundle route"),
    ]
    route_ok = True
    for url, label in probes:
        success, detail = http_probe(url, headers=headers, timeout=args.timeout)
        if success:
            ok(f"{label}: {detail}")
        else:
            fail(f"{label}: {detail}")
            route_ok = False
    if not route_ok:
        return 1

    if args.write_probe:
        print_header("Write Probe")
        probe_heartbeat = {
            "runner_id": env.node_id,
            "payload": {"probe": True},
        }
        heartbeat_ok, heartbeat_detail = post_probe(
            f"{env.backend_url}{env.backend_runner_api_prefix}/heartbeat",
            headers=headers,
            payload=probe_heartbeat,
            timeout=args.timeout,
        )
        if heartbeat_ok:
            ok(f"POST heartbeat probe: {heartbeat_detail}")
        else:
            fail(f"POST heartbeat probe: {heartbeat_detail}")
            return 1

        probe_event = {
            "event_id": "probe-runtime-log",
            "event_type": "RUNTIME_LOG",
            "runner_id": env.node_id,
            "message": "connectivity_probe",
            "payload": {"probe": True},
        }
        event_ok, event_detail = post_probe(
            f"{env.backend_url}{env.backend_runner_api_prefix}/events",
            headers=headers,
            payload=probe_event,
            timeout=args.timeout,
        )
        if event_ok:
            ok(f"POST event probe: {event_detail}")
        else:
            fail(f"POST event probe: {event_detail}")
            return 1
    else:
        warn("Skipping write probes. Re-run with --write-probe to POST heartbeat/events to backend.")

    print_header("Local Startup")
    ok("Start node control with:")
    print(f"  cd {root}")
    print("  python -m runner.services.node_control --runner-profile normal")
    ok("Then watch logs under runner/logs and backend delivery/event records.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
