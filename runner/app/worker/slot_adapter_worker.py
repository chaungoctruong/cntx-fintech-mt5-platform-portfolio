"""MANDATORY: Read repository-root AGENTS.md before editing architecture, slot adapter flow, or execution behavior."""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path
from typing import Any

_app = Path(__file__).resolve().parents[1]
if str(_app) not in sys.path:
    sys.path.insert(0, str(_app))

try:
    from shared.config import RunnerEnv, ensure_required_env, load_env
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
    from shared.logger import get_slot_logger
    from shared.mt5_credential_state import detect_dirty_mt5_credential_state
    from runner_live_status import _current_process_session_id, _policy_target_session_id, _session_is_allowed
except Exception:
    from runner.app.shared.config import RunnerEnv, ensure_required_env, load_env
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
    from runner.app.shared.logger import get_slot_logger
    from runner.app.shared.mt5_credential_state import detect_dirty_mt5_credential_state
    from runner.app.runner_live_status import _current_process_session_id, _policy_target_session_id, _session_is_allowed

try:
    import MetaTrader5 as mt5
except ImportError:
    mt5 = None


class SlotAdapterWorker:
    def __init__(self, env: RunnerEnv, slot_id: str, account_id: str, terminal_path: str, *, mode: str, log) -> None:
        self.env = env
        self.slot_id = normalize_slot_id(slot_id)
        self.account_id = str(account_id or "").strip()
        self.terminal_path = str(terminal_path or "").strip()
        self.mode = str(mode or "auto").strip().lower()
        self.log = log
        self._attach_existing_terminal = str(os.getenv("RUNNER_ATTACH_EXISTING_TERMINAL") or "").strip().lower() in ("1", "true", "yes", "on")
        self._require_interactive_mt5_session = (
            self._attach_existing_terminal
            or str(os.getenv("RUNNER_REQUIRE_INTERACTIVE_MT5_SESSION") or "").strip().lower() in ("1", "true", "yes", "on")
        )
        self._configured_target_session_id = self._parse_int(os.getenv("RUNNER_MT5_TARGET_SESSION_ID"))
        self.request_dir = self.env.execution_requests_dir(self.slot_id)
        self.response_dir = self.env.execution_responses_dir(self.slot_id)
        self.snapshot_path = self.env.execution_snapshots_dir() / f"{self.slot_id}.json"
        self._state = ExecutionState(self.slot_id, self.account_id, self.mode, "slot adapter")
        self._mock_positions: list[dict[str, Any]] = []
        self._mock_orders: list[dict[str, Any]] = []
        self._mock_ticket = 100000

    @staticmethod
    def _parse_int(value: Any) -> int | None:
        try:
            parsed = int(str(value or "").strip())
        except Exception:
            return None
        return parsed if parsed > 0 else None

    def _write_json(self, path: Path, payload: dict[str, Any]) -> None:
        write_json_atomic(path, payload)

    def _read_request(self, path: Path) -> dict[str, Any]:
        return read_json(path)

    def _write_response(self, request: dict[str, Any], *, accepted: bool, reason: str = "", payload: dict[str, Any] | None = None) -> None:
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

    def _write_snapshot(self, payload: dict[str, Any]) -> None:
        merged = self._snapshot_payload(payload)
        self._write_json(
            self.snapshot_path,
            merged,
        )

    def _snapshot_payload(self, payload: dict[str, Any]) -> dict[str, Any]:
        return self._state.snapshot_payload(payload)

    def _slot_root_candidates(self) -> list[Path]:
        roots: list[Path] = []
        if self.terminal_path:
            try:
                roots.append(Path(self.terminal_path).resolve().parent.parent)
            except Exception:
                pass
        base = str(self.env.mt5_instances_dir or "").strip()
        if base:
            try:
                roots.append(Path(base).resolve())
            except Exception:
                pass
        deduped: list[Path] = []
        seen: set[str] = set()
        for root in roots:
            key = str(root).lower()
            if key in seen:
                continue
            seen.add(key)
            deduped.append(root)
        return deduped

    def _real_mt5_gate(self) -> tuple[bool, str]:
        if self.mode == "mock":
            return False, "mock_mode"
        if mt5 is None:
            return False, "metatrader5_python_missing"
        if not self.terminal_path:
            return False, "terminal_path_missing"
        if not self._require_interactive_mt5_session:
            return True, ""
        current_session_id = _current_process_session_id()
        target_session_id = self._configured_target_session_id
        if target_session_id is None:
            target_session_id = _policy_target_session_id(self._slot_root_candidates() or None)
        if current_session_id is None or int(current_session_id) <= 0:
            return False, "interactive_session_required_for_mt5_adapter"
        if target_session_id is not None and not _session_is_allowed(current_session_id, target_session_id):
            return False, "mt5_adapter_session_mismatch"
        return True, ""

    def _ensure_real_mt5(self) -> tuple[bool, str]:
        allowed, reason = self._real_mt5_gate()
        if not allowed:
            return False, reason
        credential_state = detect_dirty_mt5_credential_state(self.terminal_path)
        if credential_state.is_dirty:
            return False, f"mt5_dirty_credential_state:{credential_state.status}"
        try:
            if bool(mt5.initialize(path=self.terminal_path, portable=True)):
                return True, ""
        except Exception as exc:
            return False, f"mt5_initialize_exception:{exc}"
        last_error = ""
        try:
            last_error = str(mt5.last_error() if mt5 is not None else "").strip()
        except Exception:
            last_error = ""
        return False, f"mt5_initialize_failed:{last_error}" if last_error else "mt5_initialize_failed"

    def _unavailable_snapshot(self, reason: str) -> dict[str, Any]:
        return build_unavailable_snapshot(self.account_id, reason)

    def _mock_sync_state(self) -> dict[str, Any]:
        return {
            "terminal_running": True,
            "account_id": self.account_id,
            "positions": list(self._mock_positions),
            "orders": list(self._mock_orders),
        }

    def _real_sync_state(self) -> dict[str, Any]:
        return sync_state_payload(mt5, self.account_id, bridge_available=True, slot_adapter_ready=True)

    def _mock_place_order(self, payload: dict[str, Any]) -> dict[str, Any]:
        self._mock_ticket += 1
        ticket = self._mock_ticket
        order = {
            "ticket": ticket,
            "symbol": str(payload.get("symbol") or ""),
            "volume": float(payload.get("volume") or 0.0),
            "type": str(payload.get("type") or payload.get("side") or "buy"),
            "price": float(payload.get("price") or 0.0),
            "sl": float(payload.get("sl") or 0.0),
            "tp": float(payload.get("tp") or 0.0),
            "comment": str(payload.get("comment") or ""),
        }
        self._mock_orders.append(order)
        self._mock_positions.append(dict(order, position=ticket))
        return {"ticket": ticket, "retcode": "MOCK_DONE", "request": payload}

    def _mock_close_order(self, payload: dict[str, Any]) -> dict[str, Any]:
        target = 0
        for key in ("ticket", "position", "position_id"):
            raw = payload.get(key)
            if raw is None or not str(raw).strip():
                continue
            try:
                target = int(str(raw).strip())
            except Exception:
                continue
            if target > 0:
                break
        self._mock_orders = [
            item for item in self._mock_orders if int(item.get("ticket") or 0) != target
        ]
        self._mock_positions = [
            item
            for item in self._mock_positions
            if int(item.get("position") or item.get("ticket") or 0) != target
        ]
        return {"ticket": target, "retcode": "MOCK_CLOSED"}

    def handle(self, request: dict[str, Any]) -> tuple[bool, str, dict[str, Any]]:
        command_type = str(request.get("command_type") or "").strip().upper()
        payload = dict(request.get("payload") or {})
        payload.setdefault("command_type", command_type)
        payload.setdefault("command_id", request.get("command_id"))
        payload.setdefault("trace_id", request.get("trace_id"))
        is_mock_mode = self.mode == "mock"
        use_real = False
        real_reason = ""
        if not is_mock_mode:
            use_real, real_reason = self._ensure_real_mt5()

        if command_type == "SYNC_STATE":
            if is_mock_mode:
                snapshot = self._mock_sync_state()
                accepted = True
                reason = ""
            elif use_real:
                snapshot = self._real_sync_state()
                accepted = True
                reason = ""
            else:
                snapshot = self._unavailable_snapshot(real_reason)
                accepted = False
                reason = real_reason
            self._write_snapshot(snapshot)
            return accepted, reason, self._snapshot_payload(snapshot)
        if not is_mock_mode and not use_real:
            self._state.record(request, accepted=False, reason=real_reason, result_payload={})
            self._write_snapshot(self._unavailable_snapshot(real_reason))
            return False, real_reason, {}
        if command_type == "PLACE_ORDER":
            if use_real:
                accepted, reason, result_payload = place_order(mt5, payload)
            else:
                result_payload = self._mock_place_order(payload)
                accepted, reason = True, ""
            self._state.record(request, accepted=accepted, reason=reason, result_payload=result_payload)
            self._write_snapshot(self._real_sync_state() if use_real else self._mock_sync_state())
            return accepted, reason, result_payload
        if command_type == "CLOSE_ORDER":
            if use_real:
                accepted, reason, result_payload = close_order(mt5, payload)
            else:
                result_payload = self._mock_close_order(payload)
                accepted, reason = True, ""
            self._state.record(request, accepted=accepted, reason=reason, result_payload=result_payload)
            self._write_snapshot(self._real_sync_state() if use_real else self._mock_sync_state())
            return accepted, reason, result_payload
        if command_type == "CANCEL_ORDER":
            if use_real:
                accepted, reason, result_payload = cancel_order(mt5, payload)
            else:
                result_payload = {"ticket": payload.get("ticket") or payload.get("order"), "retcode": "MOCK_CANCELLED", "request": payload}
                accepted, reason = True, ""
            self._state.record(request, accepted=accepted, reason=reason, result_payload=result_payload)
            self._write_snapshot(self._real_sync_state() if use_real else self._mock_sync_state())
            return accepted, reason, result_payload
        if command_type in {"CANCEL_ALL_PENDING_BY_MAGIC", "CANCEL_PENDING_BY_SYMBOL_ACCOUNT"}:
            if use_real:
                accepted, reason, result_payload = cancel_pending_orders(mt5, payload)
            else:
                result_payload = {"retcode": "MOCK_CANCELLED", "request": payload, "execution_status": "CANCELLED"}
                accepted, reason = True, ""
            self._state.record(request, accepted=accepted, reason=reason, result_payload=result_payload)
            self._write_snapshot(self._real_sync_state() if use_real else self._mock_sync_state())
            return accepted, reason, result_payload
        return False, "unsupported_command", {}

    def run(self) -> None:
        self.log.info(
            "[SLOT_ADAPTER] start slot_id=%s account_id=%s mode=%s terminal=%s pid=%s attached_terminal=%s require_interactive=%s target_session_id=%s",
            self.slot_id,
            self.account_id,
            self.mode,
            self.terminal_path,
            os.getpid(),
            self._attach_existing_terminal,
            self._require_interactive_mt5_session,
            self._configured_target_session_id,
        )
        while True:
            processed = False
            for processing_path in iter_requests_for_worker(self.request_dir):
                processed = True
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
                    self.log.exception("[SLOT_ADAPTER] request failed slot_id=%s file=%s err=%s", self.slot_id, processing_path.name, exc)
                finally:
                    remove_request_artifact(processing_path)
            if not processed:
                time.sleep(0.1)


def parse_args() -> argparse.Namespace:
    ap = argparse.ArgumentParser(description="Per-slot MT5 adapter worker")
    ap.add_argument("slot_id")
    ap.add_argument("account_id")
    ap.add_argument("terminal_path")
    ap.add_argument("--mode", choices=["auto", "mock"], default="auto")
    return ap.parse_args()


def main() -> None:
    load_env()
    ensure_required_env()
    args = parse_args()
    env = RunnerEnv()
    slot_id = normalize_slot_id(args.slot_id)
    log = get_slot_logger(slot_id, env.logs_dir)
    worker = SlotAdapterWorker(
        env,
        slot_id,
        args.account_id,
        args.terminal_path,
        mode=args.mode,
        log=log,
    )
    worker.run()


if __name__ == "__main__":
    main()
