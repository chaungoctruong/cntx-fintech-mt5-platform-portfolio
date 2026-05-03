from __future__ import annotations

import http.server
import json
import os
import threading
import time
from typing import Callable

from runner.command_channel.message_bridge import TCPMessageBridgeClient
from runner.schemas.commands import RunnerCommand


class _CommandHTTPServer(http.server.ThreadingHTTPServer):
    def __init__(
        self,
        server_address,
        RequestHandlerClass,
        *,
        sink: Callable[[RunnerCommand], None] | None = None,
        bridge_client: TCPMessageBridgeClient | None = None,
        metrics_provider: Callable[[], dict] | None = None,
    ) -> None:
        super().__init__(server_address, RequestHandlerClass)
        self.sink = sink
        self.bridge_client = bridge_client
        self.metrics_provider = metrics_provider
        self._metrics_cache: dict | None = None
        self._metrics_cache_at = 0.0
        self._metrics_cache_lock = threading.Lock()
        try:
            self.metrics_cache_ttl_sec = max(0.0, float(os.getenv("RUNNER_METRICS_CACHE_TTL_SEC", "5") or 5))
        except Exception:
            self.metrics_cache_ttl_sec = 5.0

    def get_metrics_payload(self) -> dict:
        if self.metrics_provider is None:
            raise RuntimeError("metrics provider not configured")
        now = time.monotonic()
        ttl = float(self.metrics_cache_ttl_sec or 0.0)
        if ttl > 0 and self._metrics_cache is not None and now - self._metrics_cache_at <= ttl:
            return dict(self._metrics_cache)
        with self._metrics_cache_lock:
            now = time.monotonic()
            if ttl > 0 and self._metrics_cache is not None and now - self._metrics_cache_at <= ttl:
                return dict(self._metrics_cache)
            payload = self.metrics_provider()
            if isinstance(payload, dict) and ttl > 0:
                self._metrics_cache = dict(payload)
                self._metrics_cache_at = now
            return payload


class _CommandRequestHandler(http.server.BaseHTTPRequestHandler):
    server: _CommandHTTPServer

    def _send_json(self, status: int, payload: dict) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _safe_send_json(self, status: int, payload: dict) -> None:
        try:
            self._send_json(status, payload)
        except (BrokenPipeError, ConnectionAbortedError, ConnectionResetError, OSError):
            return

    def do_GET(self) -> None:
        if self.path.rstrip("/") not in {"/metrics", "/ops/metrics"}:
            self.send_error(404)
            return
        if self.server.metrics_provider is None:
            self.send_error(404)
            return
        try:
            payload = self.server.get_metrics_payload()
        except Exception as exc:
            self._safe_send_json(500, {"ok": False, "error": str(exc)})
            return
        self._safe_send_json(200, payload)

    def do_POST(self) -> None:
        if self.path.rstrip("/") != "/commands":
            self.send_error(404)
            return
        content_length = int(self.headers.get("Content-Length", "0") or 0)
        raw = self.rfile.read(content_length).decode("utf-8")
        try:
            payload = json.loads(raw or "{}")
            command = RunnerCommand.model_validate(payload)
            if self.server.bridge_client is not None:
                result = self.server.bridge_client.submit(command)
            elif self.server.sink is not None:
                self.server.sink(command)
                result = {"ok": True, "command_id": command.command_id}
            else:
                raise RuntimeError("listener has no sink configured")
            self._send_json(202, result)
        except Exception as exc:
            self._send_json(400, {"ok": False, "error": str(exc)})

    def log_message(self, fmt: str, *args) -> None:
        return


class CommandListenerAPI:
    def __init__(
        self,
        host: str,
        port: int,
        *,
        sink: Callable[[RunnerCommand], None] | None = None,
        bridge_client: TCPMessageBridgeClient | None = None,
        metrics_provider: Callable[[], dict] | None = None,
    ) -> None:
        self._server = _CommandHTTPServer(
            (host, port),
            _CommandRequestHandler,
            sink=sink,
            bridge_client=bridge_client,
            metrics_provider=metrics_provider,
        )
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True, name="command_listener_api")
        self._thread.start()

    @property
    def address(self) -> tuple[str, int]:
        host, port = self._server.server_address[:2]
        return str(host), int(port)

    @property
    def port(self) -> int:
        return self.address[1]

    def stop(self) -> None:
        self._server.shutdown()
        self._server.server_close()
        if self._thread:
            self._thread.join(timeout=5)
