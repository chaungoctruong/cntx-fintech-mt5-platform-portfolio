from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from typing import Any

try:
    from shared.config import RunnerEnv
    from shared.execution_bridge_files import iter_requests_for_worker, read_json, remove_request_artifact, request_id_from_processing_path, request_is_expired, write_json_atomic
    from shared.execution_bridge_logic import (
        ExecutionState,
        build_unavailable_snapshot,
        cancel_order,
        cancel_pending_orders,
        close_order,
        place_order,
        sync_state_payload,
    )
    from shared.event_contract import normalize_slot_id
except Exception:
    from runner.app.shared.config import RunnerEnv
    from runner.app.shared.execution_bridge_files import iter_requests_for_worker, read_json, remove_request_artifact, request_id_from_processing_path, request_is_expired, write_json_atomic
    from runner.app.shared.execution_bridge_logic import (
        ExecutionState,
        build_unavailable_snapshot,
        cancel_order,
        cancel_pending_orders,
        close_order,
        place_order,
        sync_state_payload,
    )
    from runner.app.shared.event_contract import normalize_slot_id

from ._deps import mt5


class WorkerExecutionBridge:
    def __init__(
        self,
        env: RunnerEnv,
        slot_id: str,
        account_id: str,
        log,
        *,
        deployment_id: str = "",
        expected_login: str = "",
        expected_server: str = "",
        runtime_owner_token: str = "",
        runtime_generation: object = None,
    ) -> None:
        self.env = env
        self.slot_id = normalize_slot_id(slot_id)
        self.account_id = str(account_id or "").strip()
        self.deployment_id = str(deployment_id or "").strip()
        self.expected_login = str(expected_login or "").strip()
        self.expected_server = str(expected_server or "").strip()
        self.runtime_owner_token = str(runtime_owner_token or "").strip()
        try:
            self.runtime_generation = int(runtime_generation or 0)
        except Exception:
            self.runtime_generation = 0
        self.log = log
        self.request_dir = self.env.execution_requests_dir(self.slot_id)
        self.response_dir = self.env.execution_responses_dir(self.slot_id)
        self.snapshot_path = self.env.execution_snapshots_dir() / f"{self.slot_id}.json"
        self._state = ExecutionState(self.slot_id, self.account_id, "worker_inline", "worker bridge")

    def _write_json(self, path: Path, payload: dict[str, Any]) -> None:
        write_json_atomic(path, payload)

    def _read_request(self, path: Path) -> dict[str, Any]:
        return read_json(path)

    def _write_response(
        self,
        request: dict[str, Any],
        *,
        accepted: bool,
        reason: str = "",
        payload: dict[str, Any] | None = None,
    ) -> None:
        response = {
            "request_id": request.get("request_id"),
            "slot_id": self.slot_id,
            "account_id": self.account_id,
            "accepted": bool(accepted),
            "reason": str(reason or "").strip(),
            "payload": dict(payload or {}),
            "created_at": time.time(),
        }
        self._write_json(self.response_dir / f"{request.get('request_id')}.json", response)

    def _snapshot_payload(self, payload: dict[str, Any]) -> dict[str, Any]:
        snapshot = self._state.snapshot_payload(payload)
        snapshot.setdefault("deployment_id", self.deployment_id)
        snapshot.setdefault("runtime_owner_token", self.runtime_owner_token)
        snapshot.setdefault("runtime_generation", self.runtime_generation)
        return snapshot

    def _write_snapshot(self, payload: dict[str, Any]) -> None:
        self._write_json(self.snapshot_path, self._snapshot_payload(payload))

    def _unavailable_snapshot(self, reason: str) -> dict[str, Any]:
        return build_unavailable_snapshot(self.account_id, reason)

    def refresh_snapshot(self) -> bool:
        ready, reason = self._ensure_mt5_ready()
        snapshot = self._sync_state() if ready else self._unavailable_snapshot(reason)
        self._write_snapshot(snapshot)
        return ready

    def _ensure_mt5_ready(self) -> tuple[bool, str]:
        if mt5 is None:
            return False, "metatrader5_python_missing"
        try:
            terminal = mt5.terminal_info()
        except Exception as exc:
            return False, f"terminal_info_failed:{exc}"
        if terminal is None:
            return False, "terminal_info_unavailable"
        try:
            account = mt5.account_info()
        except Exception as exc:
            return False, f"account_info_failed:{exc}"
        if self.expected_login:
            try:
                current_login = str(int(getattr(account, "login", 0) or 0)) if account else ""
            except Exception:
                current_login = str(getattr(account, "login", "") or "") if account else ""
            if current_login != self.expected_login:
                return False, "account_login_mismatch"
        if self.expected_server:
            current_server = str(getattr(account, "server", "") or "").strip() if account else ""
            if current_server.lower() != self.expected_server.lower():
                return False, "account_server_mismatch"
        return True, ""

    def _sync_state(self) -> dict[str, Any]:
        return sync_state_payload(mt5, self.account_id)

    @staticmethod
    def _runtime_generation(value: Any) -> int:
        try:
            return int(value or 0)
        except Exception:
            return 0

    def _validate_request_owner(self, request: dict[str, Any]) -> tuple[bool, str]:
        session = dict(request.get("session") or {})
        request_slot = normalize_slot_id(request.get("slot_id") or session.get("slot_id"))
        if self.slot_id and request_slot != self.slot_id:
            return False, "stale_runtime_owner"
        request_account = str(session.get("account_id") or "").strip()
        if self.account_id and request_account != self.account_id:
            return False, "stale_runtime_owner"
        request_deployment = str(session.get("deployment_id") or "").strip()
        if self.deployment_id and request_deployment != self.deployment_id:
            return False, "stale_runtime_owner"
        request_token = str(
            request.get("runtime_owner_token")
            or session.get("runtime_owner_token")
            or ""
        ).strip()
        if self.runtime_owner_token and (not request_token or request_token != self.runtime_owner_token):
            return False, "stale_runtime_owner"
        request_generation = self._runtime_generation(
            request.get("runtime_generation") or session.get("runtime_generation")
        )
        if self.runtime_generation > 0 and request_generation <= 0:
            return False, "stale_runtime_owner"
        if self.runtime_generation > 0 and request_generation != self.runtime_generation:
            return False, "stale_runtime_owner"
        return True, ""

    def handle(self, request: dict[str, Any]) -> tuple[bool, str, dict[str, Any]]:
        owner_ok, owner_reason = self._validate_request_owner(request)
        if not owner_ok:
            return False, owner_reason, {
                "slot_id": self.slot_id,
                "account_id": self.account_id,
                "deployment_id": self.deployment_id,
                "runtime_generation": self.runtime_generation,
            }
        ready, reason = self._ensure_mt5_ready()
        command_type = str(request.get("command_type") or "").strip().upper()
        payload = dict(request.get("payload") or {})
        payload.setdefault("command_type", command_type)
        payload.setdefault("command_id", request.get("command_id"))
        payload.setdefault("trace_id", request.get("trace_id"))
        if command_type == "SYNC_STATE":
            snapshot = self._sync_state() if ready else self._unavailable_snapshot(reason)
            self._write_snapshot(snapshot)
            return ready, reason, self._snapshot_payload(snapshot)
        if not ready:
            self._state.record(request, accepted=False, reason=reason, result_payload={})
            self._write_snapshot(self._unavailable_snapshot(reason))
            return False, reason, {}
        if command_type == "PLACE_ORDER":
            accepted, reason, result_payload = place_order(mt5, payload)
        elif command_type == "CLOSE_ORDER":
            accepted, reason, result_payload = close_order(mt5, payload)
        elif command_type == "CANCEL_ORDER":
            accepted, reason, result_payload = cancel_order(mt5, payload)
        elif command_type in {"CANCEL_ALL_PENDING_BY_MAGIC", "CANCEL_PENDING_BY_SYMBOL_ACCOUNT"}:
            accepted, reason, result_payload = cancel_pending_orders(mt5, payload)
        else:
            return False, "unsupported_command", {}
        self._state.record(request, accepted=accepted, reason=reason, result_payload=result_payload)
        self._write_snapshot(self._sync_state())
        return accepted, reason, result_payload

    def process_once(self) -> int:
        processed = 0
        for processing_path in iter_requests_for_worker(self.request_dir):
            processed += 1
            try:
                request = self._read_request(processing_path)
                if request_is_expired(request):
                    self._state.record(request, accepted=False, reason="bridge_request_expired", result_payload={})
                    self._write_snapshot(self._unavailable_snapshot("bridge_request_expired"))
                    self._write_response(request, accepted=False, reason="bridge_request_expired", payload={})
                    continue
                accepted, reason, payload = self.handle(request)
                self._write_response(request, accepted=accepted, reason=reason, payload=payload)
            except Exception as exc:
                fallback = {"request_id": request_id_from_processing_path(processing_path), "command_type": "UNKNOWN"}
                self._write_response(fallback, accepted=False, reason=str(exc), payload={})
                self.log.exception("[WORKER_EXEC_BRIDGE] request failed slot_id=%s file=%s err=%s", self.slot_id, processing_path.name, exc)
            finally:
                remove_request_artifact(processing_path)
        return processed

    def run(self, stop_event: threading.Event) -> None:
        self.log.info("[WORKER_EXEC_BRIDGE] start slot_id=%s account_id=%s", self.slot_id, self.account_id)
        try:
            snapshot_interval = float(getattr(self.env, "worker_telemetry_sec", 15.0) or 15.0)
        except Exception:
            snapshot_interval = 15.0
        snapshot_interval = max(5.0, snapshot_interval)
        last_snapshot_at = 0.0
        while not stop_event.is_set():
            processed = self.process_once()
            now = time.time()
            if processed > 0:
                last_snapshot_at = now
            elif now - last_snapshot_at >= snapshot_interval:
                try:
                    self.refresh_snapshot()
                    last_snapshot_at = now
                except Exception as exc:
                    self.log.debug("[WORKER_EXEC_BRIDGE] heartbeat snapshot failed slot_id=%s err=%s", self.slot_id, exc)
            if processed <= 0:
                stop_event.wait(0.1)
        self.log.info("[WORKER_EXEC_BRIDGE] stop slot_id=%s account_id=%s", self.slot_id, self.account_id)


def start_worker_execution_bridge(
    env: RunnerEnv,
    *,
    slot_id: str,
    account_id: str,
    log,
    stop_event: threading.Event,
    deployment_id: str = "",
    expected_login: str = "",
    expected_server: str = "",
    runtime_owner_token: str = "",
    runtime_generation: object = None,
) -> tuple[WorkerExecutionBridge, threading.Thread]:
    bridge = WorkerExecutionBridge(
        env,
        slot_id,
        account_id,
        log,
        deployment_id=deployment_id,
        expected_login=expected_login,
        expected_server=expected_server,
        runtime_owner_token=runtime_owner_token,
        runtime_generation=runtime_generation,
    )
    try:
        bridge.refresh_snapshot()
    except Exception as exc:
        log.debug("[WORKER_EXEC_BRIDGE] initial snapshot skipped slot_id=%s err=%s", slot_id, exc)
    thread = threading.Thread(
        target=bridge.run,
        args=(stop_event,),
        name=f"worker_exec_bridge_{normalize_slot_id(slot_id)}",
        daemon=True,
    )
    thread.start()
    return bridge, thread
