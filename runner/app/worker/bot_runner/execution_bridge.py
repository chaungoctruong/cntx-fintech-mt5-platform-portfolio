from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from typing import Any

try:
    from shared.config import RunnerEnv
    from shared.execution_bridge_files import iter_claimed_requests, read_json, remove_request_artifact, request_id_from_processing_path, request_is_expired, write_json_atomic
    from shared.execution_bridge_logic import (
        ExecutionState,
        build_unavailable_snapshot,
        close_order,
        modify_order,
        place_order,
        sync_state_payload,
    )
    from shared.event_contract import normalize_slot_id
except Exception:
    from runner.app.shared.config import RunnerEnv
    from runner.app.shared.execution_bridge_files import iter_claimed_requests, read_json, remove_request_artifact, request_id_from_processing_path, request_is_expired, write_json_atomic
    from runner.app.shared.execution_bridge_logic import (
        ExecutionState,
        build_unavailable_snapshot,
        close_order,
        modify_order,
        place_order,
        sync_state_payload,
    )
    from runner.app.shared.event_contract import normalize_slot_id

from ._deps import mt5


class WorkerExecutionBridge:
    def __init__(self, env: RunnerEnv, slot_id: str, account_id: str, log) -> None:
        self.env = env
        self.slot_id = normalize_slot_id(slot_id)
        self.account_id = str(account_id or "").strip()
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
        return self._state.snapshot_payload(payload)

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
        return True, ""

    def _sync_state(self) -> dict[str, Any]:
        return sync_state_payload(mt5, self.account_id)

    def handle(self, request: dict[str, Any]) -> tuple[bool, str, dict[str, Any]]:
        ready, reason = self._ensure_mt5_ready()
        command_type = str(request.get("command_type") or "").strip().upper()
        payload = dict(request.get("payload") or {})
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
        elif command_type == "MODIFY_ORDER":
            accepted, reason, result_payload = modify_order(mt5, payload)
        elif command_type == "CLOSE_ORDER":
            accepted, reason, result_payload = close_order(mt5, payload)
        else:
            return False, "unsupported_command", {}
        self._state.record(request, accepted=accepted, reason=reason, result_payload=result_payload)
        self._write_snapshot(self._sync_state())
        return accepted, reason, result_payload

    def process_once(self) -> int:
        processed = 0
        for claimed in iter_claimed_requests(self.request_dir):
            processed += 1
            try:
                request = self._read_request(claimed)
                if request_is_expired(request):
                    self._state.record(request, accepted=False, reason="bridge_request_expired", result_payload={})
                    self._write_snapshot(self._unavailable_snapshot("bridge_request_expired"))
                    self._write_response(request, accepted=False, reason="bridge_request_expired", payload={})
                    continue
                accepted, reason, payload = self.handle(request)
                self._write_response(request, accepted=accepted, reason=reason, payload=payload)
            except Exception as exc:
                fallback = {"request_id": request_id_from_processing_path(claimed), "command_type": "UNKNOWN"}
                self._write_response(fallback, accepted=False, reason=str(exc), payload={})
                self.log.exception("[WORKER_EXEC_BRIDGE] request failed slot_id=%s file=%s err=%s", self.slot_id, claimed.name, exc)
            finally:
                remove_request_artifact(claimed)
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
) -> tuple[WorkerExecutionBridge, threading.Thread]:
    bridge = WorkerExecutionBridge(env, slot_id, account_id, log)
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
