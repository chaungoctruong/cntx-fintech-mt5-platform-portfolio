from __future__ import annotations

import json
import logging
import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import uuid4

from runner.app.shared.config import RunnerEnv
from runner.app.shared.execution_bridge_files import read_json, remove_request_artifact, write_json_atomic
from runner.app.shared.logger import LogContext
from runner.mt5_adapter.base import MT5SlotSession


log = logging.getLogger("runner.mt5_adapter.file_bridge")


def _env_float(name: str, default: float) -> float:
    raw = os.getenv(name)
    if raw in (None, ""):
        return float(default)
    try:
        return float(raw)
    except (TypeError, ValueError):
        return float(default)


@dataclass(slots=True)
class BridgeResponse:
    accepted: bool
    reason: str = ""
    payload: dict[str, Any] | None = None
    raw: dict[str, Any] | None = None


class FileBridgeClient:
    def __init__(self, env: RunnerEnv, *, timeout_sec: float = 10.0, poll_sec: float = 0.1) -> None:
        self._env = env
        self._timeout_sec = max(1.0, _env_float("RUNNER_FILE_BRIDGE_TIMEOUT_SEC", timeout_sec))
        self._poll_sec = max(0.01, _env_float("RUNNER_FILE_BRIDGE_POLL_SEC", poll_sec))

    def _write_json(self, path: Path, payload: dict[str, Any]) -> None:
        write_json_atomic(path, payload)

    def _active_job_path(self, account_id: str) -> Path:
        return self._env.active_jobs_dir().resolve() / f"{str(account_id or '').strip()}.json"

    def _active_runtime_owner(self, account_id: str) -> dict[str, Any]:
        account_id = str(account_id or "").strip()
        if not account_id:
            return {}
        path = self._active_job_path(account_id)
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            log.debug(
                "active_job file absent during ipc owner lookup",
                extra={"phase": "ipc_owner_lookup", "account_id": account_id, "path": str(path)},
            )
            return {}
        except Exception:
            log.warning(
                "active_job file unreadable during ipc owner lookup",
                exc_info=True,
                extra={
                    "phase": "ipc_owner_lookup",
                    "reason": "active_job_unreadable",
                    "account_id": account_id,
                    "path": str(path),
                    "hint": "json corrupt or permission denied; downstream IPC will use session token only",
                },
            )
            return {}
        if not isinstance(data, dict):
            log.warning(
                "active_job content is not a dict",
                extra={
                    "phase": "ipc_owner_lookup",
                    "reason": "active_job_not_dict",
                    "account_id": account_id,
                    "path": str(path),
                    "content_type": type(data).__name__,
                },
            )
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
        cmd_norm = str(command_type or "").upper()
        effective_timeout = float(timeout_sec or self._timeout_sec)
        log_extra_base = {
            "phase": "mt5_ipc_request",
            "slot_id": str(slot_id or "").strip(),
            "command_type": cmd_norm,
            "request_id": request_id,
            "trace_id": str(trace_id or "").strip(),
            "command_id": str(command_id or "").strip(),
            "timeout_sec": effective_timeout,
            "request_path": str(req_path),
            "response_path": str(resp_path),
            "account_id": session.account_id if session else "",
            "deployment_id": session.deployment_id if session else "",
        }
        with LogContext.bind(
            command_id=str(command_id or ""),
            trace_id=str(trace_id or ""),
            slot_id=str(slot_id or ""),
            cmd_type=cmd_norm,
        ):
            log.debug("mt5 ipc request submitted", extra=log_extra_base)
            t0 = time.monotonic()
            deadline = time.time() + effective_timeout
            while time.time() < deadline:
                if resp_path.is_file():
                    duration_ms = int((time.monotonic() - t0) * 1000)
                    try:
                        raw = read_json(resp_path, deadline=deadline, poll_sec=self._poll_sec)
                    except Exception:
                        log.error(
                            "mt5 ipc response unparseable",
                            exc_info=True,
                            extra={
                                **log_extra_base,
                                "reason": "response_json_invalid",
                                "duration_ms": duration_ms,
                                "hint": "responder wrote partial JSON; check responder process for crash mid-write",
                            },
                        )
                        remove_request_artifact(req_path)
                        try:
                            resp_path.unlink(missing_ok=True)
                        except Exception:
                            pass
                        raise
                    try:
                        resp_path.unlink(missing_ok=True)
                    except Exception:
                        log.debug(
                            "mt5 ipc response unlink failed (best-effort)",
                            exc_info=True,
                            extra={**log_extra_base, "duration_ms": duration_ms},
                        )
                    accepted = bool(raw.get("accepted", raw.get("ok", False)))
                    reason = str(raw.get("reason") or "").strip()
                    if accepted:
                        # SYNC_STATE fires every state_sync tick (~5s) per slot;
                        # logging INFO here would dominate the journal. Trade-shape
                        # commands (PLACE_ORDER/CLOSE_ORDER) stay INFO so the audit
                        # trail of every order-touching IPC is visible.
                        accepted_level = (
                            logging.DEBUG if cmd_norm in {"SYNC_STATE", "PING", "HEALTH"} else logging.INFO
                        )
                        log.log(
                            accepted_level,
                            "mt5 ipc request accepted",
                            extra={**log_extra_base, "duration_ms": duration_ms, "reason": reason or "ok"},
                        )
                    else:
                        log.warning(
                            "mt5 ipc request rejected",
                            extra={
                                **log_extra_base,
                                "duration_ms": duration_ms,
                                "reason": reason or "unknown",
                                "hint": "MT5 responder returned accepted=False; check terminal log + risk_guard verdict",
                            },
                        )
                    return BridgeResponse(
                        accepted=accepted,
                        reason=reason,
                        payload=dict(raw.get("payload") or {}),
                        raw=raw,
                    )
                time.sleep(self._poll_sec)
            duration_ms = int((time.monotonic() - t0) * 1000)
            remove_request_artifact(req_path)
            sync_state_timeout = cmd_norm == "SYNC_STATE"
            timeout_log = log.warning if sync_state_timeout else log.error
            timeout_log(
                "mt5 ipc sync_state timeout; using degraded snapshot"
                if sync_state_timeout
                else "mt5 ipc request timed out waiting for responder",
                extra={
                    **log_extra_base,
                    "reason": "sync_state_bridge_timeout" if sync_state_timeout else "ipc_timeout",
                    "duration_ms": duration_ms,
                    "hint": (
                        "SYNC_STATE is degraded only; caller will use the last persisted snapshot"
                        if sync_state_timeout
                        else (
                            "no response file written within timeout; check that MT5 responder/EA is alive,"
                            " terminal not frozen, and watch /Files/<slot>/responses dir for stale entries"
                        )
                    ),
                },
            )
            if sync_state_timeout:
                raise TimeoutError(f"sync_state_bridge_timeout slot={slot_id}")
            raise TimeoutError(f"execution bridge timeout slot={slot_id} command={command_type}")
