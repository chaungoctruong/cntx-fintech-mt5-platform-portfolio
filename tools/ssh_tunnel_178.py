from __future__ import annotations

import select
import socket
import socketserver
import sys
import threading
import time
from pathlib import Path

import paramiko


SSH_HOST = "103.56.161.178"
SSH_PORT = 24700
SSH_USER = "root"
KEY_PATH = Path.home() / ".ssh" / "vps_access"
LOCAL_HOST = "127.0.0.1"
LOCAL_PORT = 6380
REMOTE_HOST = "127.0.0.1"
REMOTE_PORT = 6380

_client: paramiko.SSHClient | None = None
_client_lock = threading.Lock()


def _connect() -> paramiko.SSHClient:
    global _client
    with _client_lock:
        transport = _client.get_transport() if _client is not None else None
        if transport is not None and transport.is_active():
            return _client

        if _client is not None:
            try:
                _client.close()
            except Exception:
                pass

        key = paramiko.Ed25519Key.from_private_key_file(str(KEY_PATH))
        client = paramiko.SSHClient()
        client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
        client.connect(
            SSH_HOST,
            port=SSH_PORT,
            username=SSH_USER,
            pkey=key,
            look_for_keys=False,
            allow_agent=False,
            timeout=15,
            banner_timeout=15,
            auth_timeout=15,
        )
        _client = client
        return client


class ForwardHandler(socketserver.BaseRequestHandler):
    def handle(self) -> None:
        try:
            client = _connect()
            transport = client.get_transport()
            if transport is None:
                return
            channel = transport.open_channel(
                "direct-tcpip",
                (REMOTE_HOST, REMOTE_PORT),
                self.request.getpeername(),
            )
        except Exception as exc:
            print(f"open_channel_failed={exc}", flush=True)
            return

        try:
            while True:
                readable, _, _ = select.select([self.request, channel], [], [], 60)
                if self.request in readable:
                    data = self.request.recv(65535)
                    if not data:
                        break
                    channel.sendall(data)
                if channel in readable:
                    data = channel.recv(65535)
                    if not data:
                        break
                    self.request.sendall(data)
        finally:
            try:
                channel.close()
            except Exception:
                pass


class ThreadingTCPServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


def main() -> int:
    while True:
        try:
            _connect()
            break
        except Exception as exc:
            print(f"ssh_connect_failed={exc}", flush=True)
            time.sleep(5)

    server = ThreadingTCPServer((LOCAL_HOST, LOCAL_PORT), ForwardHandler)
    print(f"tunnel_listening={LOCAL_HOST}:{LOCAL_PORT} remote={SSH_HOST}:{REMOTE_HOST}:{REMOTE_PORT}", flush=True)
    try:
        server.serve_forever()
    finally:
        server.server_close()
        if _client is not None:
            _client.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
