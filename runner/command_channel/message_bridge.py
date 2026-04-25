from __future__ import annotations

import json
import socket
import socketserver
import threading
from typing import Callable

from runner.schemas.commands import RunnerCommand


class _BridgeTCPServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True

    def __init__(self, server_address, RequestHandlerClass, sink: Callable[[RunnerCommand], None]) -> None:
        super().__init__(server_address, RequestHandlerClass)
        self.sink = sink


class _BridgeRequestHandler(socketserver.StreamRequestHandler):
    def handle(self) -> None:
        raw = self.rfile.readline().decode("utf-8").strip()
        if not raw:
            return
        try:
            payload = json.loads(raw)
            command = RunnerCommand.model_validate(payload)
            self.server.sink(command)  # type: ignore[attr-defined]
            response = {"ok": True, "command_id": command.command_id}
        except Exception as exc:
            response = {"ok": False, "error": str(exc)}
        self.wfile.write((json.dumps(response) + "\n").encode("utf-8"))


class TCPMessageBridgeServer:
    def __init__(self, host: str, port: int, sink: Callable[[RunnerCommand], None]) -> None:
        self._server = _BridgeTCPServer((host, port), _BridgeRequestHandler, sink=sink)
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True, name="tcp_message_bridge")
        self._thread.start()

    def stop(self) -> None:
        self._server.shutdown()
        self._server.server_close()
        if self._thread:
            self._thread.join(timeout=5)

    @property
    def address(self) -> tuple[str, int]:
        host, port = self._server.server_address[:2]
        return str(host), int(port)

    @property
    def port(self) -> int:
        return self.address[1]


class TCPMessageBridgeClient:
    def __init__(self, host: str, port: int, timeout_sec: float = 5.0) -> None:
        self.host = host
        self.port = port
        self.timeout_sec = timeout_sec

    def submit(self, command: RunnerCommand) -> dict[str, object]:
        payload = json.dumps(command.to_payload()).encode("utf-8") + b"\n"
        with socket.create_connection((self.host, self.port), timeout=self.timeout_sec) as sock:
            sock.sendall(payload)
            response = sock.recv(65536).decode("utf-8").strip()
        return json.loads(response or "{}")
