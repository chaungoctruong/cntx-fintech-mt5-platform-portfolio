from __future__ import annotations

import json
import logging
import time
from pathlib import Path
from typing import Any

try:
    import psutil
except ImportError:
    psutil = None

from runner.app.shared.config import RunnerEnv
from runner.app.shared.execution_bridge_files import read_json
from runner.app.shared.execution_bridge_logic import execution_error_code_from_payload
from runner.app.shared.logger import LogContext
from runner.mt5_adapter.base import MT5OrderResult, MT5SlotSession
from runner.mt5_adapter.file_bridge import FileBridgeClient
from runner.models.slot_contract import slot_storage_id
from runner.models.slot_runtime import SlotRuntimeRecord


log = logging.getLogger("runner.mt5_adapter.worker_managed")

_SNAPSHOT_READ_RETRY_SEC = 0.35
_SNAPSHOT_READ_POLL_SEC = 0.025


def _normalize_rejected_result(result: Any, *, default_reason: str = "execution_rejected") -> MT5OrderResult:
    payload = dict(getattr(result, "payload", None) or {})
    accepted = bool(getattr(result, "accepted", False))
    reason = str(getattr(result, "reason", "") or "").strip()
    if accepted:
        return MT5OrderResult(True, reason=reason, payload=payload)
    error_code = execution_error_code_from_payload(payload, default_reason=reason or default_reason)
    payload["reason"] = error_code
    payload["error_code"] = error_code
    payload.setdefault("error", str(payload.get("retcode_message") or ""))
    return MT5OrderResult(False, reason=error_code, payload=payload)


class WorkerManagedMT5Adapter:
    def __init__(self, env: RunnerEnv) -> None:
        self._env = env
        self._bridge = FileBridgeClient(env)

    def resolve_terminal_path(self, slot_id: str) -> str:
        base = (self._env.mt5_instances_dir or "").strip()
        if not base:
            base = str((Path(__file__).resolve().parents[2] / "engineer" / "slots").resolve())
        return str((Path(base) / slot_storage_id(slot_id) / "terminal64.exe").resolve())

    def _active_job_path(self, profile_id: str) -> Path:
        return self._env.active_jobs_dir().resolve() / f"{profile_id}.json"

    def _terminal_running(self, terminal_path: str) -> bool:
        if not terminal_path or not psutil:
            return False
        target = str(Path(terminal_path).resolve()).lower()
        for proc in psutil.process_iter(attrs=["exe"]):
            try:
                exe = str(proc.info.get("exe") or "").lower()
                if exe and exe == target:
                    return True
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue
        return False

    def _snapshot_path(self, slot_id: str) -> Path:
        return self._env.execution_snapshots_dir() / f"{slot_id}.json"

    def _load_persisted_snapshot(self, slot_id: str) -> dict[str, Any]:
        path = self._snapshot_path(slot_id)
        if not path.is_file():
            return {}
        try:
            payload = read_json(
                path,
                deadline=time.time() + _SNAPSHOT_READ_RETRY_SEC,
                poll_sec=_SNAPSHOT_READ_POLL_SEC,
            )
            return dict(payload or {})
        except Exception:
            log.warning(
                "persisted snapshot unreadable; falling back to empty",
                exc_info=True,
                extra={
                    "phase": "snapshot_load",
                    "reason": "snapshot_read_retry_exhausted",
                    "slot_id": slot_id,
                    "path": str(path),
                    "retry_sec": _SNAPSHOT_READ_RETRY_SEC,
                    "hint": "snapshot stayed locked or invalid after retry; bridge_available will be reported from fallback",
                },
            )
            return {}

    def _fallback_snapshot(self, session: MT5SlotSession, *, bridge_error: str = "") -> dict[str, Any]:
        persisted = dict(self._load_persisted_snapshot(session.slot_id) or {})
        binding = dict(session.binding_snapshot or {})
        payload = {
            **persisted,
            "worker_pid": session.worker_pid,
            "terminal_running": self._terminal_running(session.terminal_path),
            "positions": list(persisted.get("positions") or []),
            "orders": list(persisted.get("orders") or []),
            "account_login": str(persisted.get("account_login") or binding.get("login") or ""),
            "server": str(persisted.get("server") or binding.get("server") or ""),
            "bridge_available": False,
        }
        if bridge_error:
            payload["bridge_error"] = str(bridge_error)
        return payload

    @staticmethod
    def _snapshot_matches_session(snapshot: dict[str, Any], session: MT5SlotSession) -> bool:
        deployment_id = str(snapshot.get("deployment_id") or "").strip()
        if deployment_id and deployment_id != str(session.deployment_id or "").strip():
            return False
        try:
            snapshot_generation = int(snapshot.get("runtime_generation") or 0)
        except Exception:
            snapshot_generation = 0
        if snapshot_generation and session.runtime_generation and snapshot_generation != int(session.runtime_generation):
            return False
        return True

    def _enrich_snapshot(self, session: MT5SlotSession, snapshot: dict[str, Any]) -> dict[str, Any]:
        payload = dict(snapshot or {})
        persisted = dict(self._load_persisted_snapshot(session.slot_id) or {})
        persisted_usable = self._snapshot_matches_session(persisted, session)
        if persisted_usable:
            for key in ("positions", "orders", "account_info", "terminal_info", "bridge_available", "slot_adapter_ready"):
                if key not in payload and key in persisted:
                    payload[key] = persisted[key]
        process_running = self._terminal_running(session.terminal_path)
        if process_running:
            payload["terminal_running"] = True
        elif "terminal_running" not in payload and persisted_usable:
            payload["terminal_running"] = bool(persisted.get("terminal_running"))
        payload.setdefault("terminal_running", False)
        payload.setdefault("worker_pid", session.worker_pid)
        payload.setdefault("runtime_generation", session.runtime_generation)
        return payload

    def start_or_attach(self, record: SlotRuntimeRecord, timeout_sec: float) -> MT5SlotSession:
        profile_id = record.account_id
        path = self._active_job_path(profile_id)
        deadline = time.time() + max(0.5, timeout_sec)
        last_state = ""
        t0 = time.monotonic()
        log_extra = {
            "phase": "slot_start_or_attach",
            "slot_id": record.slot_id,
            "account_id": record.account_id,
            "deployment_id": record.deployment_id,
            "active_job_path": str(path),
            "timeout_sec": float(timeout_sec),
        }
        with LogContext.bind(slot_id=record.slot_id, account_login=record.account_id):
            log.info("slot start_or_attach polling active_job", extra=log_extra)
            while time.time() < deadline:
                if path.is_file():
                    try:
                        data = json.loads(path.read_text(encoding="utf-8"))
                    except Exception:
                        log.warning(
                            "active_job json invalid; treating as empty for this poll",
                            exc_info=True,
                            extra={
                                **log_extra,
                                "reason": "active_job_json_invalid",
                                "hint": "writer crashed or partial write; will retry until timeout",
                            },
                        )
                        data = {}
                    last_state = str(data.get("runtime_state") or "").strip()
                    pid = data.get("pid")
                    pid_int = int(pid) if pid not in (None, "") else record.worker_pid
                    terminal_path = str(data.get("terminal_path") or record.terminal_path or "").strip()
                    if last_state == "running":
                        try:
                            runtime_generation = int(data.get("runtime_generation") or 0)
                        except Exception:
                            runtime_generation = 0
                        log.info(
                            "slot ready (running)",
                            extra={
                                **log_extra,
                                "duration_ms": int((time.monotonic() - t0) * 1000),
                                "worker_pid": pid_int,
                                "runtime_generation": runtime_generation,
                                "terminal_path": terminal_path,
                            },
                        )
                        return MT5SlotSession(
                            slot_id=record.slot_id,
                            terminal_path=terminal_path,
                            worker_pid=pid_int,
                            account_id=record.account_id,
                            deployment_id=record.deployment_id,
                            binding_snapshot=record.binding.to_dict() if record.binding else {},
                            runtime_owner_token=str(data.get("runtime_owner_token") or "").strip(),
                            runtime_generation=runtime_generation,
                        )
                    if last_state.startswith("fatal_"):
                        log.error(
                            "slot bootstrap reported fatal state",
                            extra={
                                **log_extra,
                                "reason": last_state,
                                "duration_ms": int((time.monotonic() - t0) * 1000),
                                "hint": "worker wrote fatal_* state; check resident_slot_worker.log for the underlying cause",
                            },
                        )
                        raise RuntimeError(f"slot_bootstrap_failed:{last_state}")
                time.sleep(0.5)
            log.error(
                "slot start_or_attach timed out",
                extra={
                    **log_extra,
                    "reason": "slot_attach_timeout",
                    "duration_ms": int((time.monotonic() - t0) * 1000),
                    "last_state_seen": last_state,
                    "hint": "worker never wrote runtime_state=running; verify resident_slot_worker is alive and IPC is healthy",
                },
            )
            raise TimeoutError("MT5 worker-managed slot did not become ready slot=%s state=%s" % (record.slot_id, last_state))

    def sync_state(self, session: MT5SlotSession) -> dict[str, Any]:
        try:
            bridge = self._bridge.request(
                session.slot_id,
                "SYNC_STATE",
                session=session,
                request_payload={},
            )
            if bridge.payload is not None:
                return self._enrich_snapshot(session, dict(bridge.payload))
            log.debug(
                "sync_state bridge returned no payload; using fallback snapshot",
                extra={
                    "phase": "sync_state",
                    "slot_id": session.slot_id,
                    "account_id": session.account_id,
                    "reason": "bridge_payload_empty",
                },
            )
        except Exception as exc:
            log.warning(
                "sync_state bridge failed; using fallback snapshot",
                exc_info=True,
                extra={
                    "phase": "sync_state",
                    "reason": "bridge_error",
                    "slot_id": session.slot_id,
                    "account_id": session.account_id,
                    "deployment_id": session.deployment_id,
                    "hint": "MT5 IPC degraded; positions/orders shown will be from last persisted snapshot",
                },
            )
            return self._fallback_snapshot(session, bridge_error=str(exc))
        return self._fallback_snapshot(session)

    def _unsupported(self, reason: str) -> MT5OrderResult:
        return MT5OrderResult(False, reason=reason, payload={})

    def place_order(self, session: MT5SlotSession, request: dict[str, Any]) -> MT5OrderResult:
        try:
            result = self._bridge.request(
                session.slot_id,
                "PLACE_ORDER",
                session=session,
                request_payload=request,
                trace_id=str(request.get("trace_id") or ""),
                command_id=str(request.get("command_id") or ""),
            )
            return _normalize_rejected_result(result, default_reason="order_send_failed")
        except Exception as exc:
            log.error(
                "place_order bridge call failed",
                exc_info=True,
                extra={
                    "phase": "place_order",
                    "reason": "bridge_error",
                    "slot_id": session.slot_id,
                    "account_id": session.account_id,
                    "deployment_id": session.deployment_id,
                    "trace_id": str(request.get("trace_id") or ""),
                    "command_id": str(request.get("command_id") or ""),
                    "symbol": str(request.get("symbol") or ""),
                    "hint": "IPC bridge raised before PLACE_ORDER ack; client receives accepted=False with the exception text as reason",
                },
            )
            return self._unsupported(str(exc))

    def close_order(self, session: MT5SlotSession, request: dict[str, Any]) -> MT5OrderResult:
        try:
            result = self._bridge.request(
                session.slot_id,
                "CLOSE_ORDER",
                session=session,
                request_payload=request,
                trace_id=str(request.get("trace_id") or ""),
                command_id=str(request.get("command_id") or ""),
            )
            return _normalize_rejected_result(result, default_reason="close_failed")
        except Exception as exc:
            log.error(
                "close_order bridge call failed",
                exc_info=True,
                extra={
                    "phase": "close_order",
                    "reason": "bridge_error",
                    "slot_id": session.slot_id,
                    "account_id": session.account_id,
                    "deployment_id": session.deployment_id,
                    "trace_id": str(request.get("trace_id") or ""),
                    "command_id": str(request.get("command_id") or ""),
                    "ticket": request.get("ticket"),
                    "hint": "IPC bridge raised before CLOSE_ORDER ack; position may still be open in MT5",
                },
            )
            return self._unsupported(str(exc))

    def cancel_order(self, session: MT5SlotSession, request: dict[str, Any]) -> MT5OrderResult:
        try:
            result = self._bridge.request(
                session.slot_id,
                "CANCEL_ORDER",
                session=session,
                request_payload=request,
                trace_id=str(request.get("trace_id") or ""),
                command_id=str(request.get("command_id") or ""),
            )
            return _normalize_rejected_result(result, default_reason="cancel_failed")
        except Exception as exc:
            log.error(
                "cancel_order bridge call failed",
                exc_info=True,
                extra={
                    "phase": "cancel_order",
                    "reason": "bridge_error",
                    "slot_id": session.slot_id,
                    "account_id": session.account_id,
                    "deployment_id": session.deployment_id,
                    "trace_id": str(request.get("trace_id") or ""),
                    "command_id": str(request.get("command_id") or ""),
                    "ticket": request.get("ticket") or request.get("order"),
                    "hint": "IPC bridge raised before CANCEL_ORDER ack; pending order may still exist in MT5",
                },
            )
            return self._unsupported(str(exc))

    def cancel_pending_orders(self, session: MT5SlotSession, request: dict[str, Any]) -> MT5OrderResult:
        command_type = str(request.get("command_type") or "CANCEL_ALL_PENDING_BY_MAGIC").strip().upper()
        try:
            result = self._bridge.request(
                session.slot_id,
                command_type,
                session=session,
                request_payload=request,
                trace_id=str(request.get("trace_id") or ""),
                command_id=str(request.get("command_id") or ""),
            )
            return _normalize_rejected_result(result, default_reason="pending_cancel_failed")
        except Exception as exc:
            log.error(
                "cancel_pending_orders bridge call failed",
                exc_info=True,
                extra={
                    "phase": "cancel_pending_orders",
                    "reason": "bridge_error",
                    "slot_id": session.slot_id,
                    "account_id": session.account_id,
                    "deployment_id": session.deployment_id,
                    "trace_id": str(request.get("trace_id") or ""),
                    "command_id": str(request.get("command_id") or ""),
                    "command_type": command_type,
                    "symbol": request.get("symbol"),
                    "magic": request.get("magic"),
                    "hint": "IPC bridge raised before bulk pending cancel ack; verify via orders_get on next sync",
                },
            )
            return self._unsupported(str(exc))


class MockExecutionAdapter:
    def __init__(self) -> None:
        self.sessions: dict[str, MT5SlotSession] = {}
        self.snapshots: dict[str, dict[str, Any]] = {}

    def resolve_terminal_path(self, slot_id: str) -> str:
        return f"C:/mock/{slot_id}/terminal64.exe"

    def start_or_attach(self, record: SlotRuntimeRecord, timeout_sec: float) -> MT5SlotSession:
        session = MT5SlotSession(
            slot_id=record.slot_id,
            terminal_path=record.terminal_path or self.resolve_terminal_path(record.slot_id),
            worker_pid=record.worker_pid,
            account_id=record.account_id,
            deployment_id=record.deployment_id,
            binding_snapshot=record.binding.to_dict() if record.binding else {},
        )
        self.sessions[record.slot_id] = session
        self.snapshots.setdefault(record.slot_id, {"positions": [], "orders": [], "terminal_running": True})
        return session

    def sync_state(self, session: MT5SlotSession) -> dict[str, Any]:
        return dict(self.snapshots.get(session.slot_id, {"positions": [], "orders": [], "terminal_running": True}))

    def place_order(self, session: MT5SlotSession, request: dict[str, Any]) -> MT5OrderResult:
        return MT5OrderResult(True, payload={"session": session.slot_id, "request": request})

    def close_order(self, session: MT5SlotSession, request: dict[str, Any]) -> MT5OrderResult:
        return MT5OrderResult(True, payload={"session": session.slot_id, "request": request})

    def cancel_order(self, session: MT5SlotSession, request: dict[str, Any]) -> MT5OrderResult:
        return MT5OrderResult(True, payload={"session": session.slot_id, "request": request})

    def cancel_pending_orders(self, session: MT5SlotSession, request: dict[str, Any]) -> MT5OrderResult:
        return MT5OrderResult(True, payload={"session": session.slot_id, "request": request})
