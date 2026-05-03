from __future__ import annotations

import logging
import time
import unittest

from runner.app.interactive_mt5_handoff import write_launch_response
from runner.event_publisher.publisher import InMemoryEventPublisher
from runner.models.slot_runtime import SlotState
from runner.monitoring.mt5_liveness import MT5LivenessReport, MT5LivenessState, MT5RecyclePlan
from runner.mt5_adapter.worker_managed import MockExecutionAdapter
from runner.mt5_adapter.base import MT5SlotSession
from runner.runtime_launcher.launcher import RuntimeLaunchResult
from runner.schemas.commands import CommandType
from runner.schemas.events import EventType
from runner.services.mt5_recovery_coordinator import MT5RecoveryPlan, MT5RecoveryResult
from runner.services.runner_manager import RunnerManager
from runner.slot_manager.state_store import SlotStateStore
from tests.test_support import build_command, runner_test_env


class FakeProcessManager:
    def __init__(self) -> None:
        self.live_pids: set[int] = set()

    def is_process_running(self, pid: int) -> bool:
        return pid in self.live_pids


class FakeRuntimeLauncher:
    def __init__(self, process_manager: FakeProcessManager, *, handoff_pending: bool = False) -> None:
        self._process_manager = process_manager
        self._next_pid = 8000
        self._handoff_pending = handoff_pending
        self._active_jobs: dict[str, dict] = {}

    def _remember_active_job(self, record, *, runtime_state: str, worker_pid: int | None = None, adapter_pid: int | None = None) -> dict:
        payload = dict(self._active_jobs.get(record.account_id) or {})
        payload.update(
            {
                "profile_id": record.account_id,
                "account_id": record.account_id,
                "deployment_id": record.deployment_id,
                "slot_id": record.slot_id,
                "terminal_path": record.terminal_path,
                "runtime_state": runtime_state,
            }
        )
        if worker_pid:
            payload["pid"] = worker_pid
            payload["worker_pid"] = worker_pid
        else:
            payload.pop("pid", None)
            payload.pop("worker_pid", None)
        if adapter_pid:
            payload["adapter_pid"] = adapter_pid
        else:
            payload.pop("adapter_pid", None)
        self._active_jobs[record.account_id] = payload
        return dict(payload)

    def load_active_job(self, profile_id: str) -> dict:
        return dict(self._active_jobs.get(str(profile_id), {}))

    def save_active_job(self, profile_id: str, payload: dict):
        self._active_jobs[str(profile_id)] = dict(payload)
        return record_metadata_path(str(profile_id))

    def interactive_handoff_decision(self) -> tuple[bool, int | None]:
        return bool(self._handoff_pending), 2 if self._handoff_pending else None

    def launch_start(self, command, record):
        if self._handoff_pending:
            self._remember_active_job(record, runtime_state="interactive_mt5_pending")
            return RuntimeLaunchResult(
                slot_id=record.slot_id,
                worker_pid=None,
                terminal_path=record.terminal_path,
                active_job_path=record_metadata_path(record.slot_id),
                handoff_pending=True,
                attach_existing_terminal=True,
                target_session_id=2,
            )
        self._next_pid += 1
        pid = self._next_pid
        self._process_manager.live_pids.add(pid)
        self._remember_active_job(record, runtime_state="running", worker_pid=pid)
        return RuntimeLaunchResult(
            slot_id=record.slot_id,
            worker_pid=pid,
            terminal_path=record.terminal_path,
            active_job_path=record_metadata_path(record.slot_id),
        )

    def resume_interactive_start(self, record):
        self._next_pid += 1
        pid = self._next_pid
        self._process_manager.live_pids.add(pid)
        self._process_manager.live_pids.add(pid + 1000)
        self._remember_active_job(record, runtime_state="running", worker_pid=pid, adapter_pid=pid + 1000)
        return RuntimeLaunchResult(
            slot_id=record.slot_id,
            worker_pid=pid,
            terminal_path=record.terminal_path,
            active_job_path=record_metadata_path(record.slot_id),
            adapter_pid=pid + 1000,
            attach_existing_terminal=True,
        )

    def stop(self, record, *, keep_sticky: bool = True) -> bool:
        if record.worker_pid:
            self._process_manager.live_pids.discard(record.worker_pid)
        self._active_jobs.pop(record.account_id, None)
        return True

    def cleanup_slot(self, record, *, clear_runtime_snapshot: bool = False) -> None:
        return

    def queue_interactive_handoff(
        self,
        record,
        *,
        profile_id: str,
        payload: dict,
        request_type: str,
        command_id: str = "",
        trace_id: str = "",
        reason: str = "",
        source: str = "",
        target_session_id: int | None,
    ) -> RuntimeLaunchResult:
        pending = dict(payload)
        pending["runtime_state"] = "interactive_mt5_pending"
        pending["attach_existing_terminal"] = True
        pending["already_initialized"] = True
        self._active_jobs[str(profile_id)] = pending
        return RuntimeLaunchResult(
            slot_id=record.slot_id,
            worker_pid=None,
            terminal_path=record.terminal_path,
            active_job_path=record_metadata_path(record.slot_id),
            handoff_pending=True,
            attach_existing_terminal=True,
            target_session_id=target_session_id,
        )

    def restart_from_active_job(
        self,
        record,
        *,
        attached_terminal: bool,
        payload_updates: dict | None = None,
    ) -> RuntimeLaunchResult:
        payload = dict(self._active_jobs.get(record.account_id) or {})
        if not payload:
            raise RuntimeError("interactive_handoff_missing_active_job")
        if payload_updates:
            payload.update(dict(payload_updates))
        self._next_pid += 1
        pid = self._next_pid
        self._process_manager.live_pids.add(pid)
        payload["pid"] = pid
        payload["worker_pid"] = pid
        payload["runtime_state"] = "running"
        payload["attach_existing_terminal"] = bool(attached_terminal)
        self._active_jobs[record.account_id] = payload
        return RuntimeLaunchResult(
            slot_id=record.slot_id,
            worker_pid=pid,
            terminal_path=record.terminal_path,
            active_job_path=record_metadata_path(record.slot_id),
            attach_existing_terminal=bool(attached_terminal),
        )


class FakeMT5LivenessWatchdog:
    def __init__(self, report: MT5LivenessReport | list[MT5LivenessReport]) -> None:
        if isinstance(report, list):
            self._reports = list(report)
        else:
            self._reports = [report]

    def inspect_record(self, record):
        if len(self._reports) > 1:
            return self._reports.pop(0)
        return self._reports[0]


def healthy_mt5_liveness_report(record=None) -> MT5LivenessReport:
    return MT5LivenessReport(
        state=MT5LivenessState.HEALTHY,
        reason="mt5_terminal_healthy",
        reasons=(),
        slot_id="slot-01",
        storage_slot_id=getattr(record, "slot_id", "slot_01"),
        account_id=getattr(record, "account_id", ""),
        deployment_id=getattr(record, "deployment_id", ""),
        observed_account_id=getattr(record, "account_id", ""),
        observed_deployment_id=getattr(record, "deployment_id", ""),
        runtime_state="running",
        worker_pid=getattr(record, "worker_pid", 0),
        adapter_pid=0,
        terminal_path=getattr(record, "terminal_path", ""),
        worker_alive=True,
        adapter_alive=False,
        terminal_running=True,
        active_job_present=True,
        snapshot_present=True,
    )


def non_recycling_mt5_liveness_report(record=None) -> MT5LivenessReport:
    return MT5LivenessReport(
        state=MT5LivenessState.DEGRADED,
        reason="mt5_liveness_test_deferred",
        reasons=("mt5_liveness_test_deferred",),
        slot_id="slot-01",
        storage_slot_id=getattr(record, "slot_id", "slot_01"),
        account_id=getattr(record, "account_id", ""),
        deployment_id=getattr(record, "deployment_id", ""),
        observed_account_id=getattr(record, "account_id", ""),
        observed_deployment_id=getattr(record, "deployment_id", ""),
        runtime_state=str(getattr(record, "state", "")),
        worker_pid=getattr(record, "worker_pid", 0),
        adapter_pid=0,
        terminal_path=getattr(record, "terminal_path", ""),
        worker_alive=True,
        adapter_alive=False,
        terminal_running=True,
        active_job_present=True,
        snapshot_present=True,
    )


class PassiveMT5LivenessWatchdog:
    def inspect_record(self, record):
        if record.state == SlotState.ACTIVE:
            return healthy_mt5_liveness_report(record)
        return non_recycling_mt5_liveness_report(record)


class FakeMT5RecoveryCoordinator:
    def __init__(self, *, handoff_pending: bool = True, target_session_id: int = 2) -> None:
        self._handoff_pending = handoff_pending
        self._target_session_id = target_session_id

    def recover_record(self, record, report):
        plan = MT5RecoveryPlan(
            plan_id="plan-rm",
            runner_id=record.runner_id,
            slot_id="slot-01",
            storage_slot_id=record.slot_id,
            account_id=record.account_id,
            deployment_id=record.deployment_id,
            scope="full_stack",
            reason=report.reason,
        )
        if self._handoff_pending:
            return MT5RecoveryResult(
                recovered=False,
                handoff_pending=True,
                target_session_id=self._target_session_id,
                plan=plan,
                reason="interactive_handoff_pending",
            )
        session = MT5SlotSession(
            slot_id=record.slot_id,
            terminal_path=record.terminal_path,
            worker_pid=record.worker_pid,
            account_id=record.account_id,
            deployment_id=record.deployment_id,
            binding_snapshot=record.binding.to_dict() if record.binding else {},
        )
        return MT5RecoveryResult(recovered=True, plan=plan, session=session, worker_pid=record.worker_pid, reason="recovered")


def record_metadata_path(slot_id: str):
    from pathlib import Path

    return Path(f"C:/virtual/{slot_id}.json")


class RunnerManagerTests(unittest.TestCase):
    def test_queue_dispatch_starts_and_stops_slot(self) -> None:
        with runner_test_env(max_slots=2, extra_env={"RUNNER_MT5_AUTO_RECOVERY_ENABLED": "0"}) as (env, root):
            publisher = InMemoryEventPublisher()
            process_manager = FakeProcessManager()
            runtime_launcher = FakeRuntimeLauncher(process_manager)
            state_store = SlotStateStore(root / "slot_registry", env.node_id, "normal")
            manager = RunnerManager(
                env=env,
                publisher=publisher,
                execution_adapter=MockExecutionAdapter(),
                process_manager=process_manager,
                runtime_launcher=runtime_launcher,
                state_store=state_store,
                runner_profile="normal",
            )

            manager.start()
            try:
                manager.submit_command(build_command(account_id="acc-rm", deployment_id="dep-rm"))
                self._wait_for(lambda: any(event.event_type == EventType.BOT_STARTED for event in publisher.events))

                manager.submit_command(
                    build_command(
                        command_type=CommandType.STOP_BOT,
                        account_id="acc-rm",
                        deployment_id="dep-rm",
                    )
                )
                self._wait_for(lambda: any(event.event_type == EventType.BOT_STOPPED for event in publisher.events))
            finally:
                manager.stop()

            event_types = [event.event_type for event in publisher.events]
            self.assertIn(EventType.BOT_STARTED, event_types)
            self.assertIn(EventType.BOT_STOPPED, event_types)
            self.assertIn(EventType.HEARTBEAT, event_types)

    def test_submit_and_wait_returns_real_dispatch_results(self) -> None:
        with runner_test_env(max_slots=2, extra_env={"RUNNER_MT5_AUTO_RECOVERY_ENABLED": "0"}) as (env, root):
            publisher = InMemoryEventPublisher()
            process_manager = FakeProcessManager()
            runtime_launcher = FakeRuntimeLauncher(process_manager)
            state_store = SlotStateStore(root / "slot_registry", env.node_id, "normal")
            manager = RunnerManager(
                env=env,
                publisher=publisher,
                execution_adapter=MockExecutionAdapter(),
                process_manager=process_manager,
                runtime_launcher=runtime_launcher,
                state_store=state_store,
                runner_profile="normal",
            )

            manager.start()
            try:
                started = manager.submit_and_wait(build_command(account_id="acc-return", deployment_id="dep-return"))
                self.assertEqual(started.message, "bot_started")
                self.assertEqual(started.record.state, SlotState.ACTIVE)

                order_result = manager.submit_and_wait(
                    build_command(
                        command_type=CommandType.PLACE_ORDER,
                        account_id="acc-return",
                        deployment_id="dep-return",
                        payload={"symbol": "EURUSD", "volume": 0.1, "type": "buy"},
                    )
                )
                self.assertEqual(order_result["slot_id"], "slot-01")
                self.assertTrue(order_result["accepted"])

                stopped = manager.submit_and_wait(
                    build_command(
                        command_type=CommandType.STOP_BOT,
                        account_id="acc-return",
                        deployment_id="dep-return",
                    )
                )
                self.assertEqual(stopped.message, "bot_stopped")
                self.assertEqual(stopped.record.state, SlotState.READY)
            finally:
                manager.stop()

    def test_command_reject_published_once_for_risk_violation(self) -> None:
        with runner_test_env(max_slots=2, extra_env={"RUNNER_MT5_AUTO_RECOVERY_ENABLED": "0"}) as (env, root):
            publisher = InMemoryEventPublisher()
            process_manager = FakeProcessManager()
            runtime_launcher = FakeRuntimeLauncher(process_manager)
            state_store = SlotStateStore(root / "slot_registry", env.node_id, "normal")
            manager = RunnerManager(
                env=env,
                publisher=publisher,
                execution_adapter=MockExecutionAdapter(),
                process_manager=process_manager,
                runtime_launcher=runtime_launcher,
                state_store=state_store,
                runner_profile="normal",
            )

            manager.start()
            try:
                manager.submit_and_wait(build_command(account_id="acc-risk", deployment_id="dep-risk"))
                with self.assertRaisesRegex(RuntimeError, "basket_limit_exceeded"):
                    manager.submit_and_wait(
                        build_command(
                            command_type=CommandType.PLACE_ORDER,
                            account_id="acc-risk",
                            deployment_id="dep-risk",
                            payload={"symbol": "EURUSD", "volume": 0.1, "type": "buy", "basket_count": 8},
                        )
                    )
            finally:
                manager.stop()

            rejects = [event for event in publisher.events if event.event_type == EventType.COMMAND_REJECTED]
            self.assertEqual(len(rejects), 1)
            self.assertEqual(rejects[0].reason, "basket_limit_exceeded")

    def test_reconcile_loop_completes_interactive_handoff_start(self) -> None:
        with runner_test_env(max_slots=2, extra_env={"RUNNER_MT5_AUTO_RECOVERY_ENABLED": "0"}) as (env, root):
            publisher = InMemoryEventPublisher()
            process_manager = FakeProcessManager()
            runtime_launcher = FakeRuntimeLauncher(process_manager, handoff_pending=True)
            state_store = SlotStateStore(root / "slot_registry", env.node_id, "normal")
            manager = RunnerManager(
                env=env,
                publisher=publisher,
                execution_adapter=MockExecutionAdapter(),
                process_manager=process_manager,
                runtime_launcher=runtime_launcher,
                state_store=state_store,
                runner_profile="normal",
            )

            manager.start()
            try:
                manager.submit_command(build_command(account_id="acc-handoff", deployment_id="dep-handoff"))
                self._wait_for(
                    lambda: any(
                        event.event_type == EventType.RUNTIME_LOG and event.status == "interactive_handoff_pending"
                        for event in publisher.events
                    )
                )
                pending = next(item for item in manager.slot_manager.list_records() if item.account_id == "acc-handoff")
                write_launch_response(
                    env,
                    "slot_01",
                    accepted=True,
                    ready=True,
                    current_session_id=2,
                    target_session_id=2,
                    request={
                        "slot_id": pending.slot_id,
                        "profile_id": pending.account_id,
                        "command_id": pending.binding.command_id,
                        "trace_id": pending.binding.trace_id,
                    },
                    worker_pid=8001,
                )
                self._wait_for(
                    lambda: any(event.event_type == EventType.BOT_STARTED for event in publisher.events),
                    timeout_sec=8.0,
                )
            finally:
                manager.stop()

            event_types = [event.event_type for event in publisher.events]
            self.assertIn(EventType.BOT_STARTED, event_types)

    def test_reconcile_loop_completes_interactive_mt5_recovery_handoff(self) -> None:
        with runner_test_env(max_slots=2) as (env, root):
            publisher = InMemoryEventPublisher()
            process_manager = FakeProcessManager()
            runtime_launcher = FakeRuntimeLauncher(process_manager)
            state_store = SlotStateStore(root / "slot_registry", env.node_id, "normal")
            manager = RunnerManager(
                env=env,
                publisher=publisher,
                execution_adapter=MockExecutionAdapter(),
                process_manager=process_manager,
                runtime_launcher=runtime_launcher,
                state_store=state_store,
                runner_profile="normal",
            )
            manager.slot_manager._mt5_liveness = PassiveMT5LivenessWatchdog()

            manager.start()
            try:
                manager.submit_command(build_command(account_id="acc-rec", deployment_id="dep-rec"))
                self._wait_for(lambda: any(event.event_type == EventType.BOT_STARTED for event in publisher.events))

                active = next(item for item in manager.slot_manager.list_records() if item.account_id == "acc-rec")
                report = MT5LivenessReport(
                    state=MT5LivenessState.BROKEN,
                    reason="mt5_terminal_not_running",
                    reasons=("mt5_terminal_not_running",),
                    slot_id="slot-01",
                    storage_slot_id=active.slot_id,
                    account_id="acc-rec",
                    deployment_id="dep-rec",
                    observed_account_id="acc-rec",
                    observed_deployment_id="dep-rec",
                    runtime_state="running",
                    worker_pid=active.worker_pid,
                    adapter_pid=0,
                    terminal_path=active.terminal_path,
                    worker_alive=False,
                    adapter_alive=False,
                    terminal_running=False,
                    active_job_present=True,
                    snapshot_present=True,
                    recycle=MT5RecyclePlan(
                        recycle_worker=True,
                        recycle_adapter=True,
                        recycle_terminal=True,
                        reason="mt5_terminal_not_running",
                    ),
                )
                healthy_report = MT5LivenessReport(
                    state=MT5LivenessState.HEALTHY,
                    reason="mt5_terminal_healthy",
                    reasons=(),
                    slot_id="slot-01",
                    storage_slot_id=active.slot_id,
                    account_id="acc-rec",
                    deployment_id="dep-rec",
                    observed_account_id="acc-rec",
                    observed_deployment_id="dep-rec",
                    runtime_state="running",
                    worker_pid=active.worker_pid,
                    adapter_pid=0,
                    terminal_path=active.terminal_path,
                    worker_alive=True,
                    adapter_alive=False,
                    terminal_running=True,
                    active_job_present=True,
                    snapshot_present=True,
                )
                manager.slot_manager._mt5_liveness = FakeMT5LivenessWatchdog([report, healthy_report])
                manager.slot_manager._mt5_recovery = FakeMT5RecoveryCoordinator(handoff_pending=True)

                self._wait_for(
                    lambda: any(
                        event.event_type == EventType.RUNTIME_LOG and event.status == "mt5_recovery_interactive_handoff_pending"
                        for event in publisher.events
                    ),
                    timeout_sec=8.0,
                )
                pending = next(item for item in manager.slot_manager.list_records() if item.account_id == "acc-rec")
                write_launch_response(
                    env,
                    active.slot_id,
                    accepted=True,
                    ready=True,
                    current_session_id=2,
                    target_session_id=2,
                    request={
                        "slot_id": pending.slot_id,
                        "profile_id": pending.account_id,
                        "command_id": pending.binding.command_id,
                        "trace_id": pending.binding.trace_id,
                    },
                    worker_pid=8002,
                )
                self._wait_for(
                    lambda: any(
                        event.event_type == EventType.RUNTIME_LOG and event.status == "mt5_recovered"
                        for event in publisher.events
                    )
                    and sum(
                        1
                        for event in publisher.events
                        if event.event_type == EventType.RUNTIME_LOG and event.status == "mt5_recovered"
                    )
                    > recovered_events_before_response,
                    timeout_sec=8.0,
                )
            finally:
                manager.stop()

            refreshed = next(item for item in manager.slot_manager.list_records() if item.account_id == "acc-rec")
            self.assertEqual(refreshed.state, SlotState.ACTIVE)

    def _wait_for(self, predicate, timeout_sec: float = 5.0) -> None:
        deadline = time.time() + timeout_sec
        while time.time() < deadline:
            if predicate():
                return
            time.sleep(0.05)
        self.fail("timed out waiting for runner manager event")


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    unittest.main()
