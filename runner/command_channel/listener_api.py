from __future__ import annotations

import http.server
import json
import threading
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
    ) -> None:
        super().__init__(server_address, RequestHandlerClass)
        self.sink = sink
        self.bridge_client = bridge_client


class _CommandRequestHandler(http.server.BaseHTTPRequestHandler):
    server: _CommandHTTPServer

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
            body = json.dumps(result).encode("utf-8")
            self.send_response(202)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        except Exception as exc:
            body = json.dumps({"ok": False, "error": str(exc)}).encode("utf-8")
            self.send_response(400)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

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
    ) -> None:
        self._server = _CommandHTTPServer(
            (host, port),
            _CommandRequestHandler,
            sink=sink,
            bridge_client=bridge_client,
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
