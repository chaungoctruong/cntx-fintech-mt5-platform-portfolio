from __future__ import annotations

import json
import logging
import threading
import time

from runner.app.shared.logger import LogContext
from runner.mt5_adapter.base import MT5SlotSession
from runner.models.slot_contract import slot_contract_id
from runner.schemas.events import EventType, RunnerEvent


log = logging.getLogger("runner.state_sync")


class StateSyncService:
    def __init__(self, publisher, adapter, *, poll_sec: float = 5.0, runner_id: str = "") -> None:
        self._publisher = publisher
        self._adapter = adapter
        self._poll_sec = max(1.0, float(poll_sec))
        self._runner_id = runner_id
        self._sessions: dict[str, MT5SlotSession] = {}
        self._last_state_hash: dict[str, str] = {}
        self._last_execution_seq: dict[str, int] = {}
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()

    def watch_slot(self, session: MT5SlotSession) -> None:
        with self._lock:
            self._sessions[session.slot_id] = session
        log.info(
            "state_sync watching slot",
            extra={
                "phase": "state_sync_watch",
                "slot_id": session.slot_id,
                "account_id": session.account_id,
                "deployment_id": session.deployment_id,
                "worker_pid": session.worker_pid,
            },
        )

    def unwatch_slot(self, slot_id: str) -> None:
        with self._lock:
            session = self._sessions.pop(slot_id, None)
            self._last_state_hash.pop(slot_id, None)
            self._last_execution_seq.pop(slot_id, None)
        log.info(
            "state_sync unwatching slot",
            extra={
                "phase": "state_sync_unwatch",
                "slot_id": slot_id,
                "account_id": getattr(session, "account_id", "") if session else "",
                "had_session": session is not None,
            },
        )

    def _state_payload(self, snapshot: dict) -> dict:
        payload = dict(snapshot or {})
        payload.pop("last_execution", None)
        payload.pop("updated_at", None)
        return payload

    def _publish_execution_events(self, session: MT5SlotSession, snapshot: dict) -> None:
        execution = dict(snapshot.get("last_execution") or {})
        try:
            seq = int(execution.get("execution_seq") or 0)
        except Exception:
            seq = 0
        if seq <= 0 or self._last_execution_seq.get(session.slot_id) == seq:
            return
        self._last_execution_seq[session.slot_id] = seq

        message = str(execution.get("message") or "").strip()
        reason = str(execution.get("reason") or "").strip()
        payload = dict(execution.get("payload") or {})
        payload.setdefault("runtime_generation", session.runtime_generation)
        payload.setdefault("runtime_owner_token_present", bool(session.runtime_owner_token))
        event_name = str(execution.get("event_type") or "").strip().upper()

        if event_name in {EventType.ORDER_FILLED.value, EventType.ORDER_REJECTED.value}:
            self._publisher.publish(
                RunnerEvent(
                    event_type=EventType(event_name),
                    trace_id=str(execution.get("trace_id") or ""),
                    command_id=str(execution.get("command_id") or ""),
                    account_id=session.account_id,
                    deployment_id=session.deployment_id,
                    runner_id=self._runner_id,
                    slot_id=slot_contract_id(session.slot_id),
                    command_type=str(execution.get("command_type") or ""),
                    reason=reason,
                    message=message,
                    payload=payload,
                )
            )

        self._publisher.publish(
            RunnerEvent(
                event_type=EventType.RUNTIME_LOG,
                trace_id=str(execution.get("trace_id") or ""),
                command_id=str(execution.get("command_id") or ""),
                account_id=session.account_id,
                deployment_id=session.deployment_id,
                runner_id=self._runner_id,
                slot_id=slot_contract_id(session.slot_id),
                command_type=str(execution.get("command_type") or ""),
                reason=reason,
                message=message,
                payload={
                    **dict(execution),
                    "runtime_generation": session.runtime_generation,
                    "runtime_owner_token_present": bool(session.runtime_owner_token),
                },
            )
        )

    def sync_once(
        self,
        session: MT5SlotSession,
        *,
        trace_id: str = "",
        command_id: str = "",
        command_type: str = "",
        force: bool = False,
    ) -> dict:
        snapshot = self._adapter.sync_state(session)
        self._publish_snapshot(
            session,
            snapshot,
            trace_id=trace_id,
            command_id=command_id,
            command_type=command_type,
            force=force,
        )
        return snapshot

    def _publish_snapshot(
        self,
        session: MT5SlotSession,
        snapshot: dict,
        *,
        trace_id: str = "",
        command_id: str = "",
        command_type: str = "",
        force: bool = False,
    ) -> None:
        self._publish_execution_events(session, snapshot)
        snapshot_payload = dict(snapshot or {})
        snapshot_payload.setdefault("runtime_generation", session.runtime_generation)
        snapshot_payload.setdefault("runtime_owner_token_present", bool(session.runtime_owner_token))
        encoded = json.dumps(self._state_payload(snapshot), sort_keys=True, default=str)
        if force or self._last_state_hash.get(session.slot_id) != encoded:
            self._last_state_hash[session.slot_id] = encoded
            self._publisher.publish(
                RunnerEvent(
                    event_type=EventType.POSITION_UPDATED,
                    trace_id=trace_id,
                    command_id=command_id,
                    runner_id=self._runner_id,
                    slot_id=slot_contract_id(session.slot_id),
                    account_id=session.account_id,
                    deployment_id=session.deployment_id,
                    command_type=command_type,
                    payload=snapshot_payload,
                )
            )
        self._publisher.publish(
            RunnerEvent(
                event_type=EventType.HEARTBEAT,
                trace_id=trace_id,
                command_id=command_id,
                runner_id=self._runner_id,
                slot_id=slot_contract_id(session.slot_id),
                account_id=session.account_id,
                deployment_id=session.deployment_id,
                command_type=command_type,
                payload={
                    "state_sync": "ok",
                    "worker_pid": session.worker_pid,
                    "terminal_running": bool(snapshot.get("terminal_running")),
                    "runtime_generation": session.runtime_generation,
                    "runtime_owner_token_present": bool(session.runtime_owner_token),
                },
            )
        )

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._thread = threading.Thread(target=self._run, daemon=True, name="state_sync_service")
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=5)

    def _run(self) -> None:
        log.info(
            "state_sync loop started",
            extra={"phase": "state_sync_run", "poll_sec": self._poll_sec, "runner_id": self._runner_id},
        )
        consecutive_loop_errors = 0
        while not self._stop.is_set():
            with self._lock:
                sessions = list(self._sessions.values())
            for session in sessions:
                with LogContext.bind(
                    slot_id=session.slot_id,
                    account_login=session.account_id,
                ):
                    t0 = time.monotonic()
                    try:
                        snapshot = self._adapter.sync_state(session)
                    except Exception:
                        log.exception(
                            "state_sync adapter.sync_state raised; skipping slot this tick",
                            extra={
                                "phase": "state_sync_run",
                                "reason": "sync_state_error",
                                "slot_id": session.slot_id,
                                "account_id": session.account_id,
                                "hint": "adapter should normally return fallback; an exception here means a bug in the adapter",
                            },
                        )
                        continue
                    try:
                        self._publish_snapshot(session, snapshot)
                    except Exception:
                        log.exception(
                            "state_sync publish_snapshot raised; will retry next tick",
                            extra={
                                "phase": "state_sync_run",
                                "reason": "publish_error",
                                "slot_id": session.slot_id,
                                "account_id": session.account_id,
                                "duration_ms": int((time.monotonic() - t0) * 1000),
                                "hint": "event publisher rejected payload or backend down; check control_plane.client",
                            },
                        )
                        continue
                    log.debug(
                        "state_sync tick ok",
                        extra={
                            "phase": "state_sync_run",
                            "slot_id": session.slot_id,
                            "duration_ms": int((time.monotonic() - t0) * 1000),
                        },
                    )
            try:
                self._stop.wait(self._poll_sec)
                consecutive_loop_errors = 0
            except Exception:
                consecutive_loop_errors += 1
                log.warning(
                    "state_sync wait raised; loop continuing",
                    exc_info=True,
                    extra={"phase": "state_sync_run", "consecutive_loop_errors": consecutive_loop_errors},
                )
        log.info("state_sync loop stopped", extra={"phase": "state_sync_run"})
