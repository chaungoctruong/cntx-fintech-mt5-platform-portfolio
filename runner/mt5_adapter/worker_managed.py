from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

try:
    import psutil
except ImportError:
    psutil = None

from runner.app.shared.config import RunnerEnv
from runner.mt5_adapter.base import MT5OrderResult, MT5SlotSession
from runner.mt5_adapter.file_bridge import FileBridgeClient
from runner.models.slot_contract import slot_storage_id
from runner.models.slot_runtime import SlotRuntimeRecord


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
            return json.loads(path.read_text(encoding="utf-8"))
        except Exception:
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

    def start_or_attach(self, record: SlotRuntimeRecord, timeout_sec: float) -> MT5SlotSession:
        profile_id = record.account_id
        path = self._active_job_path(profile_id)
        deadline = time.time() + max(0.5, timeout_sec)
        last_state = ""
        while time.time() < deadline:
            if path.is_file():
                try:
                    data = json.loads(path.read_text(encoding="utf-8"))
                except Exception:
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
                    raise RuntimeError(f"slot_bootstrap_failed:{last_state}")
            time.sleep(0.5)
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
                return dict(bridge.payload)
        except Exception as exc:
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
            return MT5OrderResult(result.accepted, reason=result.reason, payload=dict(result.payload or {}))
        except Exception as exc:
            return self._unsupported(str(exc))

    def modify_order(self, session: MT5SlotSession, request: dict[str, Any]) -> MT5OrderResult:
        try:
            result = self._bridge.request(
                session.slot_id,
                "MODIFY_ORDER",
                session=session,
                request_payload=request,
                trace_id=str(request.get("trace_id") or ""),
                command_id=str(request.get("command_id") or ""),
            )
            return MT5OrderResult(result.accepted, reason=result.reason, payload=dict(result.payload or {}))
        except Exception as exc:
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
            return MT5OrderResult(result.accepted, reason=result.reason, payload=dict(result.payload or {}))
        except Exception as exc:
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

    def modify_order(self, session: MT5SlotSession, request: dict[str, Any]) -> MT5OrderResult:
        return MT5OrderResult(True, payload={"session": session.slot_id, "request": request})

    def close_order(self, session: MT5SlotSession, request: dict[str, Any]) -> MT5OrderResult:
        return MT5OrderResult(True, payload={"session": session.slot_id, "request": request})
