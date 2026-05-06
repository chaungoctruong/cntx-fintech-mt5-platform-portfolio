from __future__ import annotations

import json
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import uuid4

from runner.app.shared.config import RunnerEnv
from runner.app.shared.execution_bridge_files import remove_request_artifact, write_json_atomic
from runner.mt5_adapter.base import MT5SlotSession


@dataclass(slots=True)
class BridgeResponse:
    accepted: bool
    reason: str = ""
    payload: dict[str, Any] | None = None
    raw: dict[str, Any] | None = None


class FileBridgeClient:
    def __init__(self, env: RunnerEnv, *, timeout_sec: float = 10.0, poll_sec: float = 0.1) -> None:
        self._env = env
        self._timeout_sec = max(1.0, float(timeout_sec))
        self._poll_sec = max(0.05, float(poll_sec))

    def _write_json(self, path: Path, payload: dict[str, Any]) -> None:
        write_json_atomic(path, payload)

    def _active_job_path(self, account_id: str) -> Path:
        return self._env.active_jobs_dir().resolve() / f"{str(account_id or '').strip()}.json"

    def _active_runtime_owner(self, account_id: str) -> dict[str, Any]:
        account_id = str(account_id or "").strip()
        if not account_id:
            return {}
        try:
            data = json.loads(self._active_job_path(account_id).read_text(encoding="utf-8"))
        except Exception:
            return {}
        if not isinstance(data, dict):
            return {}
        return {
            "runtime_owner_token": str(data.get("runtime_owner_token") or "").strip(),
            "runtime_generation": data.get("runtime_generation") or 0,
            "deployment_id": str(data.get("deployment_id") or "").strip(),
            "slot_id": str(data.get("slot_id") or "").strip(),
        }

    def request(
        self,
        slot_id: str,
        command_type: str,
        *,
        session: MT5SlotSession | None = None,
        request_payload: dict[str, Any] | None = None,
        trace_id: str = "",
        command_id: str = "",
        timeout_sec: float | None = None,
    ) -> BridgeResponse:
        request_id = uuid4().hex
        req_dir = self._env.execution_requests_dir(slot_id)
        resp_dir = self._env.execution_responses_dir(slot_id)
        req_path = req_dir / f"{request_id}.json"
        resp_path = resp_dir / f"{request_id}.json"
        active_owner = self._active_runtime_owner(session.account_id if session else "")
        runtime_owner_token = str(
            active_owner.get("runtime_owner_token")
            or (session.runtime_owner_token if session else "")
            or ""
        ).strip()
        runtime_generation = active_owner.get("runtime_generation") or (session.runtime_generation if session else 0)
        payload = {
            "request_id": request_id,
            "command_type": str(command_type or "").upper(),
            "slot_id": str(slot_id or "").strip(),
            "trace_id": str(trace_id or "").strip(),
            "command_id": str(command_id or "").strip(),
            "runtime_owner_token": runtime_owner_token,
            "runtime_generation": runtime_generation,
            "created_at": time.time(),
            "expires_at": time.time() + float(timeout_sec or self._timeout_sec),
            "payload": dict(request_payload or {}),
            "session": {
                "slot_id": session.slot_id if session else str(slot_id or "").strip(),
                "terminal_path": session.terminal_path if session else "",
                "worker_pid": session.worker_pid if session else None,
                "account_id": session.account_id if session else "",
                "deployment_id": session.deployment_id if session else "",
                "binding_snapshot": dict(session.binding_snapshot or {}) if session else {},
                "runtime_owner_token": runtime_owner_token,
                "runtime_generation": runtime_generation,
            },
        }
        self._write_json(req_path, payload)
        deadline = time.time() + float(timeout_sec or self._timeout_sec)
        while time.time() < deadline:
            if resp_path.is_file():
                raw = json.loads(resp_path.read_text(encoding="utf-8"))
                try:
                    resp_path.unlink(missing_ok=True)
                except Exception:
                    pass
                return BridgeResponse(
                    accepted=bool(raw.get("accepted", raw.get("ok", False))),
                    reason=str(raw.get("reason") or "").strip(),
                    payload=dict(raw.get("payload") or {}),
                    raw=raw,
                )
            time.sleep(self._poll_sec)
        remove_request_artifact(req_path)
        raise TimeoutError(f"execution bridge timeout slot={slot_id} command={command_type}")
