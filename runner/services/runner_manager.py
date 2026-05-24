from __future__ import annotations

import logging
import os
import queue
import threading
import time
from dataclasses import dataclass, field
from typing import Any

from runner.app.orchestrator.process_manager import ProcessManager
from runner.app.shared.broker_routing import broker_capabilities_payload, broker_capability_tags
from runner.app.shared.config import RunnerEnv, load_env, ensure_required_env
from runner.app.shared.logger import close_logger_handlers, setup_isolated_logger
from runner.command_channel.local_queue import AccountCommandQueue
from runner.control_plane.client import LinuxBackendClient
from runner.control_plane.bot_catalog import discover_bot_catalogs
from runner.event_publisher.publisher import RedisEventPublisher
from runner.monitoring.heartbeat import HeartbeatAgent
from runner.mt5_adapter.worker_managed import WorkerManagedMT5Adapter
from runner.runtime_launcher.launcher import RuntimeLauncher
from runner.schemas.commands import AccountCredentials, CommandType, RunnerCommand, is_backend_webhook_signal_bot, is_mt5_executor_only_bot
from runner.schemas.events import EventType, RunnerEvent
from runner.slot_manager.manager import SlotCommandResult, SlotManager
from runner.slot_manager.state_store import SlotStateStore
from runner.state_sync.service import StateSyncService
from runner.models.slot_contract import slot_contract_id


@dataclass(slots=True)
class CommandExecutionHandle:
    command: RunnerCommand
    _done: threading.Event = field(default_factory=threading.Event)
    result: Any = None
    error: str = ""

    def succeed(self, result: Any) -> None:
        self.result = result
        self.error = ""
        self._done.set()

    def fail(self, exc: Exception) -> None:
        self.result = None
        self.error = str(exc)
        self._done.set()

    def wait(self, timeout_sec: float | None = None) -> Any:
        if not self._done.wait(timeout=timeout_sec):
            raise TimeoutError(
                "command_execution_timeout command_id=%s account_id=%s"
                % (self.command.command_id, self.command.account_id)
            )
        if self.error:
            raise RuntimeError(self.error)
        return self.result


class RunnerManager:
    def __init__(
        self,
        *,
        env: RunnerEnv | None = None,
        publisher=None,
        execution_adapter=None,
        process_manager: ProcessManager | None = None,
        runtime_launcher: RuntimeLauncher | None = None,
        state_store: SlotStateStore | None = None,
        runner_profile: str | None = None,
    ) -> None:
        load_env()
        ensure_required_env()
        self.env = env or RunnerEnv()
        self.runner_profile = str(runner_profile or os.getenv("RUNNER_PROFILE_CLASS") or "normal").strip().lower()
        try:
            configured_workers = int(os.getenv("RUNNER_COMMAND_WORKERS") or "")
        except Exception:
            configured_workers = 0
        self.command_worker_count = max(
            1,
            configured_workers or max(2, int(self.env.cold_start_concurrency)),
        )
        try:
            reconcile_interval = float(os.getenv("RUNNER_RECONCILE_INTERVAL_SEC") or 1.0)
        except Exception:
            reconcile_interval = 1.0
        self.reconcile_interval_sec = max(0.5, reconcile_interval)
        self.logs_dir = self.env.logs_dir.resolve()
        self.logs_dir.mkdir(parents=True, exist_ok=True)
        self.log = setup_isolated_logger(
            "runner_manager",
            self.logs_dir / "runner_manager.log",
            level=logging.INFO,
            central_errors=True,
            component="runner_manager",
        )
        self.publisher = publisher or RedisEventPublisher(self.env)
        self.backend_client = LinuxBackendClient(self.env)
        self.process_manager = process_manager or ProcessManager(self.env, self.log)
        self.execution_adapter = execution_adapter or WorkerManagedMT5Adapter(self.env)
        self.runtime_launcher = runtime_launcher or RuntimeLauncher(
            self.env,
            self.process_manager,
            self.log,
            publisher=self.publisher,
        )
        self.state_store = state_store or SlotStateStore(
            self.env.storage_dir / "slot_registry",
            self.env.node_id,
            self.runner_profile,
        )
        self.command_queue = AccountCommandQueue()
        self.state_sync = StateSyncService(
            self.publisher,
            self.execution_adapter,
            poll_sec=max(2.0, float(self.env.worker_telemetry_sec)),
            runner_id=self.env.node_id,
        )
        self.slot_manager = SlotManager(
            env=self.env,
            runner_id=self.env.node_id,
            runner_profile=self.runner_profile,
            state_store=self.state_store,
            process_manager=self.process_manager,
            runtime_launcher=self.runtime_launcher,
            execution_adapter=self.execution_adapter,
            publisher=self.publisher,
            log=self.log,
            state_sync=self.state_sync,
            backend_client=self.backend_client,
        )
        self.heartbeat_agent = HeartbeatAgent(
            self.publisher,
            self.slot_manager,
            runner_id=self.env.node_id,
            interval_sec=float(self.env.heartbeat_sec),
            bot_catalog_provider=lambda: discover_bot_catalogs(
                getattr(self.env, "bot_catalog_roots", self.env.bot_trading_root),
                enabled=bool(self.env.runner_bot_catalog_enabled),
                excluded_bots=getattr(self.env, "runner_bot_catalog_excluded_bots", []),
            ),
            capability_provider=lambda: {
                **broker_capabilities_payload(self.env),
                "capability_tags": broker_capability_tags(self.env),
            },
        )
        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []

    def submit_command(self, command: RunnerCommand) -> CommandExecutionHandle:
        handle = CommandExecutionHandle(command=command)
        self.command_queue.put(command, completion=handle)
        return handle

    def submit_and_wait(self, command: RunnerCommand, *, timeout_sec: float | None = None) -> Any:
        handle = self.submit_command(command)
        try:
            return handle.wait(timeout_sec=timeout_sec or float(self.env.command_execution_timeout_sec))
        except TimeoutError:
            recovered = self._recover_start_timeout(command)
            if recovered is not None:
                return recovered
            raise

    @staticmethod
    def _record_matches_start_command(record: Any, command: RunnerCommand) -> bool:
        binding = getattr(record, "binding", None)
        if binding is None:
            return False
        if str(getattr(binding, "account_id", "") or getattr(record, "account_id", "") or "").strip() != str(command.account_id or "").strip():
            return False
        if str(command.deployment_id or "").strip():
            deployment_id = str(getattr(binding, "deployment_id", "") or getattr(record, "deployment_id", "") or "").strip()
            if deployment_id != str(command.deployment_id or "").strip():
                return False
        command_id = str(getattr(binding, "command_id", "") or "").strip()
        return not command_id or command_id == str(command.command_id or "").strip()

    def _recover_start_timeout(self, command: RunnerCommand) -> SlotCommandResult | None:
        if command.command_type != CommandType.START_BOT:
            return None
        try:
            resumed = self.slot_manager.resume_pending_starts()
        except Exception:
            self.log.warning(
                "[RUNNER_MANAGER] start timeout reconcile failed command_id=%s account_id=%s deployment_id=%s",
                command.command_id,
                command.account_id,
                command.deployment_id,
                exc_info=True,
            )
            resumed = []
        for record in resumed:
            if self._record_matches_start_command(record, command):
                self.log.warning(
                    "[RUNNER_MANAGER] start timeout recovered command_id=%s account_id=%s deployment_id=%s slot_id=%s",
                    command.command_id,
                    command.account_id,
                    command.deployment_id,
                    record.slot_id,
                )
                return SlotCommandResult(record=record.clone(), message="bot_started_timeout_recovered")
        return None

    def start(self) -> None:
        self.state_sync.start()
        self.heartbeat_agent.start()
        self._threads = [
            threading.Thread(
                target=self._command_loop,
                daemon=True,
                name=f"runner_command_loop_{idx:02d}",
            )
            for idx in range(1, self.command_worker_count + 1)
        ] + [
            threading.Thread(
                target=self._resume_active_state_sync_loop,
                daemon=True,
                name="runner_resume_active_state_sync",
            ),
            threading.Thread(target=self._reconcile_loop, daemon=True, name="runner_reconcile_loop"),
        ]
        for thread in self._threads:
            thread.start()

    def stop(self) -> None:
        self._stop.set()
        self.state_sync.stop()
        self.heartbeat_agent.stop()
        for thread in self._threads:
            thread.join(timeout=5)
        close_logger_handlers(self.log)

    def _resume_active_state_sync_loop(self) -> None:
        try:
            resumed = self.slot_manager.resume_active_state_sync()
            if resumed:
                self.log.warning("[RUNNER_MANAGER] resumed_active_state_sync_slots=%s", [record.slot_id for record in resumed])
        except Exception:
            self.log.exception("[RUNNER_MANAGER] resume_active_state_sync failed")

    def _publish_reject(self, command: RunnerCommand, reason: str, error: str = "") -> None:
        publish = getattr(self.publisher, "publish_async", None)
        if not callable(publish):
            publish = self.publisher.publish
        if command.command_type == CommandType.RESERVE_OR_LOGIN_SLOT:
            payload = dict(command.payload or {})
            reservation_id = str(
                payload.get("login_reservation_id")
                or payload.get("reservation_id")
                or payload.get("binding_id")
                or ""
            ).strip()
            try:
                elapsed_ms = int(max(0.0, time.time() - float(command.requested_at or 0.0)) * 1000)
            except Exception:
                elapsed_ms = 0
            publish(
                RunnerEvent(
                    event_type=EventType.LOGIN_SLOT_FAILED,
                    event_id=f"login-slot:{reservation_id or command.command_id}:failed",
                    trace_id=command.trace_id,
                    command_id=command.command_id,
                    account_id=command.account_id,
                    deployment_id=command.deployment_id,
                    runner_id=self.env.node_id,
                    slot_id=slot_contract_id(command.slot_id),
                    command_type=command.command_type.value,
                    reason=reason,
                    error=error or reason,
                    payload={
                        "login_reservation_id": reservation_id,
                        "reservation_id": reservation_id,
                        "command_type": command.command_type.value,
                        "status": "failed",
                        "reason": reason,
                        "error": error or reason,
                        "error_code": reason,
                        "retryable": reason not in {"mt5_auth_failed", "invalid_password", "invalid_server"},
                        "user_message": "Không xác minh được tài khoản MT5, vui lòng kiểm tra lại thông tin.",
                        "mt5_login": command.login,
                        "mt5_server": command.server,
                        "account_login": command.login,
                        "account_server": command.server,
                        "elapsed_ms": elapsed_ms,
                        "cleanup_done": True,
                    },
                )
            )
            return
        publish(
            RunnerEvent(
                event_type=EventType.COMMAND_REJECTED,
                trace_id=command.trace_id,
                command_id=command.command_id,
                account_id=command.account_id,
                deployment_id=command.deployment_id,
                runner_id=self.env.node_id,
                slot_id=slot_contract_id(command.slot_id),
                command_type=command.command_type.value,
                reason=reason,
                error=error,
            )
        )

    def _hydrate_account_credentials(self, command: RunnerCommand) -> RunnerCommand:
        if command.login and command.server and command.account.password:
            return command
        if not self.backend_client.enabled or not command.account_id:
            return command
        bundle = self.backend_client.fetch_account_bundle(command.account_id, timeout_sec=5.0)
        data = bundle.get("data") if isinstance(bundle.get("data"), dict) else bundle
        account = dict(data.get("account") or {}) if isinstance(data, dict) else {}
        login = str(account.get("login") or data.get("login") or command.login or "").strip()
        password = str(account.get("password") or data.get("password") or command.account.password or "").strip()
        server = str(account.get("server") or data.get("server") or command.server or "").strip()
        broker = str(account.get("broker") or data.get("broker") or command.account.broker or "").strip()
        if not (login or password or server or broker):
            return command
        return command.model_copy(update={
            "account": AccountCredentials(
                account_id=command.account_id,
                login=login,
                password=password,
                server=server,
                broker=broker,
            )
        })

    def _command_loop(self) -> None:
        while not self._stop.is_set():
            try:
                lease = self.command_queue.get(timeout=1.0)
            except queue.Empty:
                continue
            try:
                result = self._dispatch(lease.command)
                if isinstance(lease.completion, CommandExecutionHandle):
                    lease.completion.succeed(result)
            except Exception as exc:
                self.log.exception("command dispatch failed account_id=%s deployment_id=%s err=%s", lease.command.account_id, lease.command.deployment_id, exc)
                self._publish_reject(lease.command, reason=str(exc), error=str(exc))
                if isinstance(lease.completion, CommandExecutionHandle):
                    lease.completion.fail(exc)
            finally:
                lease.ack()

    def _dispatch(self, command: RunnerCommand) -> None:
        if command.command_type == CommandType.START_BOT:
            if is_backend_webhook_signal_bot(command) and not is_mt5_executor_only_bot(command):
                return self.slot_manager.start_signal_executor(command)
            return self.slot_manager.start_bot(command)
        if command.command_type == CommandType.RESERVE_OR_LOGIN_SLOT:
            command = self._hydrate_account_credentials(command)
            return self.slot_manager.reserve_or_login_slot(command)
        if command.command_type == CommandType.STOP_BOT:
            if self.slot_manager.has_signal_executor_binding(command):
                return self.slot_manager.stop_signal_executor(command)
            if is_backend_webhook_signal_bot(command) and not is_mt5_executor_only_bot(command):
                return self.slot_manager.stop_signal_executor(command)
            return self.slot_manager.stop_bot(command)
        if command.command_type == CommandType.UPDATE_BOT_CONFIG:
            return self.slot_manager.update_bot_config(command)
        if command.command_type in {
            CommandType.PLACE_ORDER,
            CommandType.CLOSE_ORDER,
            CommandType.CANCEL_ORDER,
            CommandType.CANCEL_ALL_PENDING_BY_MAGIC,
            CommandType.CANCEL_PENDING_BY_SYMBOL_ACCOUNT,
            CommandType.SYNC_STATE,
        }:
            return self.slot_manager.route_execution_command(command, request=dict(command.payload))
        raise RuntimeError("unsupported_command")

    def _reconcile_loop(self) -> None:
        while not self._stop.is_set():
            resumed = self.slot_manager.resume_pending_starts()
            if resumed:
                self.log.warning("[RUNNER_MANAGER] resumed_interactive_handoff_slots=%s", [record.slot_id for record in resumed])
            recovered_resumed = self.slot_manager.resume_pending_recoveries()
            if recovered_resumed:
                self.log.warning("[RUNNER_MANAGER] resumed_interactive_recovery_slots=%s", [record.slot_id for record in recovered_resumed])
            released_sticky = self.slot_manager.release_expired_sticky_slots()
            if released_sticky:
                self.log.warning("[RUNNER_MANAGER] released_expired_sticky_slots=%s", [record.slot_id for record in released_sticky])
            degraded = self.slot_manager.reconcile_slots()
            if degraded:
                self.log.warning("[RUNNER_MANAGER] degraded_slots=%s", [record.slot_id for record in degraded])
            recovered = self.slot_manager.recover_mt5_failures()
            if recovered:
                self.log.warning("[RUNNER_MANAGER] recovered_mt5_slots=%s", [record.slot_id for record in recovered])
            rebuilt = self.slot_manager.rebuild_broken_slots()
            if rebuilt:
                self.log.warning("[RUNNER_MANAGER] rebuilt_slots=%s", [record.slot_id for record in rebuilt])
            self._stop.wait(self.reconcile_interval_sec)
