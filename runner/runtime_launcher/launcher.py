from __future__ import annotations

import json
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from runner.app.interactive_mt5_handoff import clear_launch_request, clear_launch_response, write_launch_request
from runner.app.runner_live_status import _current_process_session_id, _policy_target_session_id, _session_is_allowed
from runner.app.orchestrator.process_manager import ProcessManager
from runner.app.shared.config import RunnerEnv
from runner.app.shared.execution_artifacts import clear_slot_execution_artifacts
from runner.models.resource_policy import resolve_runner_resource_policy
from runner.models.slot_runtime import SlotRuntimeRecord
from runner.schemas.commands import RunnerCommand, RuntimeLanguage


@dataclass(slots=True)
class RuntimeLaunchResult:
    slot_id: str
    worker_pid: int | None
    terminal_path: str
    active_job_path: Path | None = None
    adapter_pid: int | None = None
    handoff_pending: bool = False
    attach_existing_terminal: bool = False
    target_session_id: int | None = None


class RuntimeLauncher:
    def __init__(self, env: RunnerEnv, process_manager: ProcessManager, log) -> None:
        self._env = env
        self._process_manager = process_manager
        self._log = log

    def _active_job_path(self, profile_id: str) -> Path:
        return self._env.active_jobs_dir().resolve() / f"{profile_id}.json"

    def load_active_job(self, profile_id: str) -> dict[str, Any]:
        return self._read_json(self._active_job_path(profile_id))

    def save_active_job(self, profile_id: str, payload: dict[str, Any]) -> Path:
        path = self._active_job_path(profile_id)
        self._write_json(path, payload)
        return path

    def _write_json(self, path: Path, payload: dict[str, Any]) -> None:
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(path)

    @staticmethod
    def _read_json(path: Path) -> dict[str, Any]:
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            return {}
        return dict(payload) if isinstance(payload, dict) else {}

    @staticmethod
    def _coerce_symbols(value: Any) -> list[str]:
        if isinstance(value, (list, tuple, set)):
            raw_items = list(value)
        else:
            raw_items = [value]

        symbols: list[str] = []
        for item in raw_items:
            text = str(item or "").strip()
            if text and text not in symbols:
                symbols.append(text)
        return symbols

    def _resolve_job_symbols(self, command: RunnerCommand) -> list[str]:
        strategy_params = dict(command.strategy_params or {})
        payload = dict(command.payload or {})
        broker_metadata = dict(command.broker_metadata or {})

        for source in (
            strategy_params.get("symbols"),
            strategy_params.get("symbol"),
            payload.get("symbols"),
            payload.get("symbol"),
            broker_metadata.get("symbols"),
            broker_metadata.get("symbol"),
        ):
            symbols = self._coerce_symbols(source)
            if symbols:
                return symbols
        return []

    def _spawn_adapter_worker_from_payload(self, payload: dict[str, Any], record: SlotRuntimeRecord) -> int | None:
        spawn = getattr(self._process_manager, "spawn_sidecar_worker", None)
        if not callable(spawn):
            return None
        app_dir = Path(__file__).resolve().parents[1] / "app"
        broker_metadata = dict(payload.get("broker_metadata") or {})
        mode = "auto"
        if broker_metadata.get("adapter_mode"):
            mode = str(broker_metadata.get("adapter_mode") or "auto").strip().lower()
        if str(broker_metadata.get("mock_execution_adapter") or "").strip().lower() in ("1", "true", "yes", "on"):
            mode = "mock"
        attach_existing_terminal = bool(payload.get("attach_existing_terminal") or payload.get("already_initialized"))
        target_session_id = str(payload.get("interactive_mt5_target_session_id") or "").strip()
        cmd = [
            sys.executable,
            "-m",
            "worker.slot_adapter_worker",
            record.slot_id,
            str(payload.get("account_id") or record.account_id or "").strip(),
            record.terminal_path,
            "--mode",
            mode,
        ]
        return spawn(
            record.slot_id,
            "slot_adapter_worker",
            cmd,
            cwd=str(app_dir),
            extra_env={
                "RUNNER_ACCOUNT_ID": str(payload.get("account_id") or record.account_id or "").strip(),
                "RUNNER_DEPLOYMENT_ID": str(payload.get("deployment_id") or record.deployment_id or "").strip(),
                "RUNNER_TRACE_ID": str(payload.get("trace_id") or "").strip(),
                "RUNNER_TERMINAL_PATH": record.terminal_path,
                "RUNNER_ATTACH_EXISTING_TERMINAL": "1" if attach_existing_terminal else "0",
                "RUNNER_REQUIRE_INTERACTIVE_MT5_SESSION": "1" if attach_existing_terminal else "0",
                "RUNNER_MT5_TARGET_SESSION_ID": target_session_id,
            },
        )

    def _spawn_worker_from_payload(self, payload: dict[str, Any], record: SlotRuntimeRecord) -> int | None:
        runtime_language = str(payload.get("runtime_language") or RuntimeLanguage.PYTHON.value).strip().lower()
        profile_id = str(payload.get("profile_id") or record.account_id or "").strip() or record.account_id
        if runtime_language == RuntimeLanguage.CPP.value:
            entry = Path(str(payload.get("entrypoint") or "").strip())
            cmd = [str(entry)]
            config_path = str(payload.get("config_path") or "").strip()
            if config_path:
                cmd.append(config_path)
            return self._process_manager.spawn_external_worker(
                record.slot_id,
                profile_id,
                cmd,
                extra_env={
                    "RUNNER_SLOT_ID": record.slot_id,
                    "RUNNER_ACCOUNT_ID": str(payload.get("account_id") or record.account_id or "").strip(),
                    "RUNNER_DEPLOYMENT_ID": str(payload.get("deployment_id") or record.deployment_id or "").strip(),
                    "RUNNER_TRACE_ID": str(payload.get("trace_id") or "").strip(),
                },
            )
        return self._process_manager.spawn_worker(record.slot_id, profile_id)

    def _mt5_slot_roots(self) -> list[Path]:
        roots: list[Path] = []
        base = str(self._env.mt5_instances_dir or "").strip()
        if base:
            try:
                roots.append(Path(base).resolve())
            except Exception:
                pass
        try:
            roots.append((Path(__file__).resolve().parents[2] / "engineer" / "slots").resolve())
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

    def _interactive_handoff_decision(self) -> tuple[bool, int | None]:
        if not bool(getattr(self._env, "interactive_mt5_handoff_enabled", True)):
            return False, None
        current_session_id = _current_process_session_id()
        target_session_id = _policy_target_session_id(self._mt5_slot_roots())
        if current_session_id is None or int(current_session_id) <= 0:
            return True, target_session_id
        if target_session_id is None:
            return False, None
        return (not _session_is_allowed(current_session_id, target_session_id), target_session_id)

    def interactive_handoff_decision(self) -> tuple[bool, int | None]:
        return self._interactive_handoff_decision()

    def _interactive_request_expiry(self) -> float:
        timeout_sec = max(
            30.0,
            float(getattr(self._env, "mt5_boot_timeout_sec", 30.0) or 30.0),
            float(getattr(self._env, "command_execution_timeout_sec", 30.0) or 30.0),
        )
        return time.time() + timeout_sec

    def _pending_handoff_result(
        self,
        *,
        record: SlotRuntimeRecord,
        path: Path,
        payload: dict[str, Any],
        request_type: str,
        profile_id: str,
        command_id: str,
        trace_id: str,
        reason: str,
        source: str,
        target_session_id: int | None,
    ) -> RuntimeLaunchResult:
        now = time.time()
        payload.pop("pid", None)
        payload.pop("adapter_pid", None)
        payload.update(
            {
                "attach_existing_terminal": True,
                "already_initialized": True,
                "spawn_pending": True,
                "runtime_state": "interactive_mt5_pending",
                "interactive_mt5_requested_at": now,
                "interactive_mt5_target_session_id": target_session_id,
                "execution_bridge_owner": "pending",
            }
        )
        self._write_json(path, payload)
        write_launch_request(
            self._env,
            record.slot_id,
            request_type=request_type,
            profile_id=profile_id,
            command_id=command_id,
            trace_id=trace_id,
            reason=reason,
            source=source,
            target_session_id=target_session_id,
            expires_at=self._interactive_request_expiry(),
        )
        if self._log is not None:
            self._log.info(
                "[RUNTIME_LAUNCH] request=%s account_id=%s deployment_id=%s slot_id=%s queued interactive handoff target_session_id=%s",
                request_type,
                str(payload.get("account_id") or "").strip(),
                str(payload.get("deployment_id") or "").strip(),
                record.slot_id,
                target_session_id,
            )
        return RuntimeLaunchResult(
            slot_id=record.slot_id,
            worker_pid=None,
            adapter_pid=None,
            terminal_path=record.terminal_path,
            active_job_path=path,
            handoff_pending=True,
            attach_existing_terminal=True,
            target_session_id=target_session_id,
        )

    def queue_interactive_handoff(
        self,
        record: SlotRuntimeRecord,
        *,
        profile_id: str,
        payload: dict[str, Any],
        request_type: str,
        command_id: str = "",
        trace_id: str = "",
        reason: str = "",
        source: str = "",
        target_session_id: int | None,
    ) -> RuntimeLaunchResult:
        return self._pending_handoff_result(
            record=record,
            path=self._active_job_path(profile_id),
            payload=dict(payload),
            request_type=request_type,
            profile_id=profile_id,
            command_id=command_id,
            trace_id=trace_id,
            reason=reason,
            source=source,
            target_session_id=target_session_id,
        )

    def _spawn_runtime_from_payload(
        self,
        *,
        payload: dict[str, Any],
        record: SlotRuntimeRecord,
        path: Path,
        attached_terminal: bool,
    ) -> RuntimeLaunchResult:
        worker_pid = self._spawn_worker_from_payload(payload, record)
        if not worker_pid:
            payload["spawn_pending"] = False
            payload["runtime_state"] = (
                "fatal_spawn_worker_failed_attached_terminal"
                if attached_terminal
                else "fatal_spawn_worker_failed"
            )
            self._write_json(path, payload)
            raise RuntimeError(
                "spawn_worker_failed_attached_terminal" if attached_terminal else "spawn_worker_failed"
            )

        payload["pid"] = worker_pid
        payload["spawn_pending"] = False
        payload["runtime_state"] = "bootstrapping_attached_terminal" if attached_terminal else "bootstrapping"
        payload["attach_existing_terminal"] = bool(attached_terminal)
        payload["already_initialized"] = bool(attached_terminal)
        worker_owns_mt5 = bool(getattr(self._env, "slot_worker_owns_mt5", True))
        sidecar_enabled = bool(getattr(self._env, "slot_adapter_sidecar_enabled", False))
        payload["worker_owns_mt5"] = worker_owns_mt5
        adapter_pid = None
        if sidecar_enabled and not attached_terminal and not worker_owns_mt5:
            adapter_pid = self._spawn_adapter_worker_from_payload(payload, record)
        if adapter_pid:
            payload["adapter_pid"] = adapter_pid
            payload["execution_bridge_owner"] = "slot_adapter_worker"
        else:
            payload.pop("adapter_pid", None)
            payload["execution_bridge_owner"] = "worker_inline" if worker_owns_mt5 or attached_terminal else "none"
        self._write_json(path, payload)
        if self._log is not None:
            self._log.info(
                "[RUNTIME_LAUNCH] command=start_bot account_id=%s deployment_id=%s slot_id=%s pid=%s adapter_pid=%s attached_terminal=%s runtime=%s",
                str(payload.get("account_id") or record.account_id or "").strip(),
                str(payload.get("deployment_id") or record.deployment_id or "").strip(),
                record.slot_id,
                worker_pid,
                adapter_pid,
                bool(attached_terminal),
                str(payload.get("runtime_language") or RuntimeLanguage.PYTHON.value).strip().lower(),
            )
        return RuntimeLaunchResult(
            slot_id=record.slot_id,
            worker_pid=worker_pid,
            adapter_pid=adapter_pid,
            terminal_path=record.terminal_path,
            active_job_path=path,
            handoff_pending=False,
            attach_existing_terminal=bool(attached_terminal),
        )

    def build_job_payload(
        self,
        command: RunnerCommand,
        record: SlotRuntimeRecord,
        *,
        attach_existing_terminal: bool = False,
    ) -> dict[str, Any]:
        bot = command.bot
        assert bot is not None
        resource_policy = resolve_runner_resource_policy(record.runner_profile, self._env.max_slots)
        symbols = self._resolve_job_symbols(command)
        bot_name = str(bot.bot_name or "").strip()
        if not symbols and bot_name in {"mt5_runner_canary", "mt5_canary_noop_bot"}:
            symbols = ["XAUUSD"]
        payload = {
            "cmd_id": command.command_id,
            "trace_id": command.trace_id,
            "cmd_type": "start_bot",
            "requested_cmd_type": "start_bot",
            "created_at": int(command.requested_at),
            "profile_id": command.profile_id,
            "account_id": command.account_id,
            "deployment_id": command.deployment_id,
            "node_id": self._env.node_id,
            "runner_id": command.runner_id or self._env.node_id,
            "slot_id": record.slot_id,
            "terminal_path": record.terminal_path,
            "account_login": command.login,
            "account_password": command.account.password,
            "account_server": command.server,
            "login": command.login,
            "password": command.account.password,
            "server": command.server,
            "symbol": symbols[0] if symbols else "",
            "symbols": symbols,
            "strategy_id": bot_name,
            "bot_code": bot_name,
            "bot_name": bot_name,
            "bot_version": bot.bot_version,
            "runtime_language": bot.runtime_language.value,
            "entrypoint": bot.entrypoint,
            "config_path": bot.config_path,
            "profile_class": bot.profile_class.value,
            "strategy_tags": bot.strategy_tags,
            "resource_hints": bot.resource_hints,
            "runner_resource_policy": resource_policy.to_dict(),
            "risk_policy": command.risk_policy.model_dump(mode="json"),
            "payload": command.payload,
            "strategy_params": command.strategy_params,
            "broker_metadata": command.broker_metadata,
            "spawn_pending": True,
            "runtime_state": "queued_by_runner_manager",
            "worker_owns_mt5": bool(getattr(self._env, "slot_worker_owns_mt5", True)),
        }
        if attach_existing_terminal:
            payload["attach_existing_terminal"] = True
            payload["already_initialized"] = True
        return payload

    def launch_start(self, command: RunnerCommand, record: SlotRuntimeRecord) -> RuntimeLaunchResult:
        profile_id = command.profile_id
        path = self._active_job_path(profile_id)
        handoff_required, target_session_id = self._interactive_handoff_decision()
        if handoff_required:
            payload = self.build_job_payload(command, record, attach_existing_terminal=True)
            return self.queue_interactive_handoff(
                record=record,
                profile_id=profile_id,
                payload=payload,
                request_type="start_bot",
                command_id=command.command_id,
                trace_id=command.trace_id,
                reason="cluster_start_bot",
                source="runtime_launcher.launch_start",
                target_session_id=target_session_id,
            )

        payload = self.build_job_payload(command, record)
        self._write_json(path, payload)
        try:
            return self._spawn_runtime_from_payload(
                payload=payload,
                record=record,
                path=path,
                attached_terminal=False,
            )
        except Exception:
            try:
                path.unlink(missing_ok=True)
            except Exception:
                pass
            raise

    def restart_from_active_job(
        self,
        record: SlotRuntimeRecord,
        *,
        attached_terminal: bool,
        payload_updates: dict[str, Any] | None = None,
    ) -> RuntimeLaunchResult:
        path = self._active_job_path(record.account_id)
        payload = self._read_json(path)
        if not payload:
            raise RuntimeError("interactive_handoff_missing_active_job")
        runtime_state = str(payload.get("runtime_state") or "").strip().lower()
        if runtime_state.startswith("fatal_"):
            raise RuntimeError(f"slot_bootstrap_failed:{runtime_state}")
        if payload_updates:
            payload.update(dict(payload_updates))
        payload["attach_existing_terminal"] = bool(attached_terminal)
        payload["already_initialized"] = bool(attached_terminal)
        return self._spawn_runtime_from_payload(
            payload=payload,
            record=record,
            path=path,
            attached_terminal=attached_terminal,
        )

    def resume_interactive_start(self, record: SlotRuntimeRecord) -> RuntimeLaunchResult:
        return self.restart_from_active_job(record, attached_terminal=True)

    def stop(self, record: SlotRuntimeRecord, *, keep_sticky: bool = True) -> bool:
        stopped = self._process_manager.stop_by_profile(
            record.account_id,
            slot_id_override=record.slot_id,
            pid_override=record.worker_pid,
            clear_sticky=not keep_sticky,
        )
        adapter_pid = int(record.metadata.get("adapter_pid") or 0)
        if adapter_pid:
            try:
                self._process_manager.stop_pid(adapter_pid)
            except Exception:
                pass
        self._stop_slot_terminal_if_configured(record)
        self.cleanup_slot(record)
        return stopped

    def _stop_slot_terminal_if_configured(self, record: SlotRuntimeRecord) -> None:
        if not bool(getattr(self._env, "kill_terminal_on_stop", False)):
            return
        terminal_path = str(record.terminal_path or "").strip()
        if not terminal_path:
            return
        try:
            slot_root = Path(terminal_path).resolve().parent
            instances_root = Path(str(self._env.mt5_instances_dir or "")).resolve()
        except Exception:
            return
        slot_root_text = str(slot_root).lower()
        instances_text = str(instances_root).lower()
        if not (slot_root_text == instances_text or slot_root_text.startswith(instances_text + "\\")):
            if self._log is not None:
                self._log.warning(
                    "[RUNTIME_LAUNCH] skip terminal stop outside MT5_INSTANCES_DIR slot_id=%s terminal_path=%s",
                    record.slot_id,
                    terminal_path,
                )
            return
        try:
            from runner.app.worker.mt5_surgeon import kill_existing_terminal

            kill_existing_terminal(slot_root)
            if self._log is not None:
                self._log.info(
                    "[RUNTIME_LAUNCH] killed slot terminal on stop slot_id=%s terminal_path=%s",
                    record.slot_id,
                    terminal_path,
                )
        except Exception as exc:
            if self._log is not None:
                self._log.warning(
                    "[RUNTIME_LAUNCH] kill slot terminal on stop failed slot_id=%s terminal_path=%s err=%s",
                    record.slot_id,
                    terminal_path,
                    exc,
                )

    def cleanup_slot(self, record: SlotRuntimeRecord) -> None:
        clear_launch_request(self._env, record.slot_id)
        clear_launch_response(self._env, record.slot_id)
        try:
            self._active_job_path(record.account_id).unlink(missing_ok=True)
        except Exception:
            pass
        clear_slot_execution_artifacts(self._env, record.slot_id)
