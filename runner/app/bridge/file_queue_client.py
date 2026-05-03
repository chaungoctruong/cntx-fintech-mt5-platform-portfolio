from __future__ import annotations

"""File-queue client for the locked fallback MT5 Bridge track.

TRACK STATUS: LOCKED_FALLBACK.

This module is adapter plumbing only. It must not be treated as production-active
or as permission to bypass the primary Python worker path. It intentionally does
not attach to MT5 through Python IPC and must not carry passwords.
"""

import hashlib
import json
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from runner.app.bridge.protocol import BridgeCommand, BridgeHeartbeat, BridgeResponse, now_ms
from runner.app.shared.execution_bridge_files import write_json_atomic


@dataclass(frozen=True, slots=True)
class BridgeFolders:
    root: Path
    inbox: Path
    outbox: Path
    heartbeat: Path
    processed: Path
    failed: Path


def default_bridge_root(slot_path: str | Path) -> Path:
    return Path(slot_path).expanduser().resolve() / "bridge"


class FileQueueBridgeClient:
    """File-queue client for the MT5-side Bridge EA.

    This client only writes JSON commands and waits for JSON responses from the
    EA bridge. It does not attach to the terminal through Python IPC.
    Bridge promotion still requires heartbeat/account/dry-run/no-secret gates and
    explicit user approval.
    """

    def __init__(self, bridge_root: str | Path, *, poll_sec: float = 0.1) -> None:
        self.folders = self._folders(Path(bridge_root).expanduser().resolve())
        self.poll_sec = max(0.02, float(poll_sec or 0.1))

    @staticmethod
    def _folders(root: Path) -> BridgeFolders:
        return BridgeFolders(
            root=root,
            inbox=root / "inbox",
            outbox=root / "outbox",
            heartbeat=root / "heartbeat",
            processed=root / "processed",
            failed=root / "failed",
        )

    def ensure_folders(self) -> BridgeFolders:
        for path in (
            self.folders.inbox,
            self.folders.outbox,
            self.folders.heartbeat,
            self.folders.processed,
            self.folders.failed,
        ):
            path.mkdir(parents=True, exist_ok=True)
        return self.folders

    @staticmethod
    def _read_json(path: Path) -> dict[str, Any]:
        try:
            loaded = json.loads(path.read_text(encoding="utf-8-sig"))
        except Exception:
            return {}
        return dict(loaded) if isinstance(loaded, dict) else {}

    @staticmethod
    def _safe_name(value: str) -> str:
        digest = hashlib.sha256(str(value or "").encode("utf-8")).hexdigest()[:24]
        return digest

    def _request_path(self, command: BridgeCommand) -> Path:
        created = int(command.timestamp_ms or now_ms())
        return self.folders.inbox / f"{created}_{command.command_id}.json"

    def _response_path(self, command_id: str) -> Path:
        return self.folders.outbox / f"{command_id}.json"

    def _idempotency_path(self, key: str) -> Path:
        return self.folders.processed / f"idempotency_{self._safe_name(key)}.json"

    def cached_response(self, idempotency_key: str) -> BridgeResponse | None:
        if not idempotency_key:
            return None
        path = self._idempotency_path(idempotency_key)
        if not path.is_file():
            return None
        payload = self._read_json(path)
        if not payload:
            return None
        payload["duplicate"] = True
        return BridgeResponse.from_dict(payload)

    def submit(self, command: BridgeCommand) -> Path:
        self.ensure_folders()
        payload = command.to_dict()
        path = self._request_path(command)
        write_json_atomic(path, payload)
        return path

    def wait_response(self, command_id: str, *, timeout_ms: int = 5000) -> BridgeResponse:
        self.ensure_folders()
        deadline = time.monotonic() + max(0.1, float(timeout_ms or 5000) / 1000.0)
        path = self._response_path(command_id)
        while time.monotonic() < deadline:
            if path.is_file():
                raw = self._read_json(path)
                try:
                    path.unlink(missing_ok=True)
                except Exception:
                    pass
                response = BridgeResponse.from_dict(raw)
                if response.raw.get("idempotency_key"):
                    write_json_atomic(self._idempotency_path(str(response.raw["idempotency_key"])), response.to_dict())
                return response
            time.sleep(self.poll_sec)
        raise TimeoutError(f"bridge_response_timeout:{command_id}")

    def request(self, command: BridgeCommand) -> BridgeResponse:
        cached = self.cached_response(command.idempotency_key)
        if cached is not None:
            return cached
        request_path = self.submit(command)
        try:
            response = self.wait_response(command.command_id, timeout_ms=command.timeout_ms)
            if command.idempotency_key:
                response_payload = response.to_dict()
                response_payload["idempotency_key"] = command.idempotency_key
                write_json_atomic(self._idempotency_path(command.idempotency_key), response_payload)
            return response
        except TimeoutError:
            try:
                failed_path = self.folders.failed / request_path.name
                if request_path.exists():
                    request_path.replace(failed_path)
            except Exception:
                pass
            raise

    def read_heartbeat(self) -> BridgeHeartbeat | None:
        path = self.folders.heartbeat / "bridge_status.json"
        if not path.is_file():
            return None
        payload = self._read_json(path)
        if not payload:
            return None
        return BridgeHeartbeat.from_dict(payload)

    def heartbeat_is_fresh(self, *, max_age_ms: int = 5000) -> bool:
        heartbeat = self.read_heartbeat()
        if heartbeat is None:
            return False
        return (now_ms() - int(heartbeat.last_seen_ms or 0)) <= max(1, int(max_age_ms or 5000))
