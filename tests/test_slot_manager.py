from __future__ import annotations

import logging
import json
import time
import unittest
from unittest.mock import patch

from runner.app.interactive_mt5_handoff import write_launch_response
from runner.event_publisher.publisher import InMemoryEventPublisher
from runner.models.slot_contract import slot_inventory_entry
from runner.models.slot_runtime import SlotFailureCategory, SlotRuntimeRecord, SlotState, SlotStateMachine
from runner.monitoring.mt5_liveness import MT5LivenessReport, MT5LivenessState, MT5RecyclePlan
from runner.mt5_adapter.worker_managed import MockExecutionAdapter
from runner.mt5_adapter.base import MT5SlotSession
from runner.schemas.commands import CommandType
from runner.runtime_launcher.launcher import RuntimeLaunchResult
from runner.schemas.events import EventType
from runner.services.mt5_recovery_coordinator import MT5RecoveryPlan, MT5RecoveryResult
from runner.slot_manager.manager import SlotManager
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
        self._next_pid = 2000
        self._handoff_pending = handoff_pending
        self.started: list[tuple[str, str]] = []
        self.resumed: list[str] = []
        self.stopped: list[tuple[str, str, bool]] = []

    def launch_start(self, command, record):
        self.started.append((command.account_id, record.slot_id))
        if self._handoff_pending:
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
        self.resumed.append(record.slot_id)
        return RuntimeLaunchResult(
            slot_id=record.slot_id,
            worker_pid=pid,
            terminal_path=record.terminal_path,
            active_job_path=record_metadata_path(record.slot_id),
            attach_existing_terminal=True,
            adapter_pid=pid + 1000,
        )

    def stop(self, record, *, keep_sticky: bool = True) -> bool:
        if record.worker_pid:
            self._process_manager.live_pids.discard(record.worker_pid)
        self.stopped.append((record.account_id, record.slot_id, keep_sticky))
        return True

    def cleanup_slot(self, record) -> None:
        return


class FatalResumeRuntimeLauncher(FakeRuntimeLauncher):
    def __init__(self, process_manager: FakeProcessManager) -> None:
        super().__init__(process_manager, handoff_pending=True)
        self.cleaned: list[str] = []

    def resume_interactive_start(self, record):
        self.resumed.append(record.slot_id)
        raise RuntimeError("slot_bootstrap_failed:fatal_strategy_load_failed")

    def cleanup_slot(self, record) -> None:
        self.cleaned.append(record.slot_id)


def record_metadata_path(slot_id: str):
    from pathlib import Path

    return Path(f"C:/virtual/{slot_id}.json")


class FakeMT5LivenessWatchdog:
    def __init__(self, report: MT5LivenessReport) -> None:
        self._report = report

    def inspect_record(self, record):
        return self._report


class FakeMT5RecoveryCoordinator:
    def __init__(
        self,
        *,
        recovered: bool = True,
        handoff_pending: bool = False,
        include_session: bool = True,
        target_session_id: int = 2,
        worker_pid: int = 9001,
        adapter_pid: int = 9002,
    ) -> None:
        self._recovered = recovered
        self._handoff_pending = handoff_pending
        self._include_session = include_session
        self._target_session_id = target_session_id
        self._worker_pid = worker_pid
        self._adapter_pid = adapter_pid
        self.calls = []

    def recover_record(self, record, report):
        self.calls.append((record.slot_id, report.reason))
        plan = MT5RecoveryPlan(
            plan_id="plan-1",
            runner_id=record.runner_id,
            slot_id="slot-01",
            storage_slot_id=record.slot_id,
            account_id=record.account_id,
            deployment_id=record.deployment_id,
            scope="full_stack",
            reason=report.reason,
        )
        if not self._recovered:
            return MT5RecoveryResult(recovered=False, plan=plan, reason="recovery_failed")
        if self._handoff_pending:
            return MT5RecoveryResult(
                recovered=False,
                handoff_pending=True,
                target_session_id=self._target_session_id,
                plan=plan,
                reason="interactive_handoff_pending",
            )
        session = None
        if self._include_session:
            session = MT5SlotSession(
                slot_id=record.slot_id,
                terminal_path=record.terminal_path,
                worker_pid=self._worker_pid,
                account_id=record.account_id,
                deployment_id=record.deployment_id,
                binding_snapshot=record.binding.to_dict() if record.binding else {},
            )
        return MT5RecoveryResult(
            recovered=True,
            plan=plan,
            session=session,
            worker_pid=self._worker_pid,
            adapter_pid=self._adapter_pid,
            reason="recovered",
        )


class FakeStateSync:
    def __init__(self) -> None:
        self.watched: list[str] = []
        self.unwatched: list[str] = []

    def watch_slot(self, session) -> None:
        self.watched.append(str(getattr(session, "slot_id", "")))

    def sync_once(self, session, **kwargs):
        return {"slot_id": getattr(session, "slot_id", ""), "terminal_running": True, "positions": [], "orders": []}

    def unwatch_slot(self, slot_id: str) -> None:
        self.unwatched.append(str(slot_id))


class TrackingExecutionAdapter(MockExecutionAdapter):
    def __init__(self) -> None:
        super().__init__()
        self.start_calls: list[tuple[str, int | None]] = []

    def start_or_attach(self, record: SlotRuntimeRecord, timeout_sec: float) -> MT5SlotSession:
        self.start_calls.append((record.slot_id, record.worker_pid))
        return super().start_or_attach(record, timeout_sec)


class SlotManagerTests(unittest.TestCase):
    def _build_manager(self, *, runtime_launcher=None, execution_adapter=None):
        ctx = runner_test_env(max_slots=3)
        env, root = ctx.__enter__()
        self.addCleanup(ctx.__exit__, None, None, None)

        publisher = InMemoryEventPublisher()
        process_manager = FakeProcessManager()
        runtime_launcher = runtime_launcher or FakeRuntimeLauncher(process_manager)
        state_store = SlotStateStore(root / "slot_registry", env.node_id, "normal")
        manager = SlotManager(
            env=env,
            runner_id=env.node_id,
            runner_profile="normal",
            state_store=state_store,
            process_manager=process_manager,
            runtime_launcher=runtime_launcher,
            execution_adapter=execution_adapter or MockExecutionAdapter(),
            publisher=publisher,
            log=logging.getLogger("slot-manager-test"),
            state_sync=None,
        )
        return manager, publisher, process_manager

    def test_sticky_slot_reuse_and_foreign_account_avoidance(self) -> None:
        manager, publisher, _proc = self._build_manager()
        cmd_a = build_command(account_id="acc-01", deployment_id="dep-01")
        started_a = manager.start_bot(cmd_a)
        self.assertEqual(started_a.record.slot_id, "slot_01")
        self.assertEqual(started_a.record.state, SlotState.ACTIVE)

        stopped_a = manager.stop_bot(
            build_command(command_type=CommandType.STOP_BOT, account_id="acc-01", deployment_id="dep-01")
        )
        self.assertEqual(stopped_a.record.state, SlotState.READY)
        self.assertEqual(stopped_a.record.sticky_account_id, "acc-01")

        cmd_b = build_command(account_id="acc-02", deployment_id="dep-02")
        started_b = manager.start_bot(cmd_b)
        self.assertEqual(started_b.record.slot_id, "slot_02")

        restarted_a = manager.start_bot(build_command(account_id="acc-01", deployment_id="dep-03"))
        self.assertEqual(restarted_a.record.slot_id, "slot_01")
        self.assertEqual(restarted_a.record.state, SlotState.ACTIVE)
        self.assertEqual(restarted_a.message, "bot_started")
        self.assertEqual(
            len([event for event in publisher.events if event.event_type == EventType.BOT_STARTED]),
            3,
        )

    def test_same_account_id_with_changed_mt5_login_uses_new_slot(self) -> None:
        manager, _publisher, _proc = self._build_manager()
        cmd_a = build_command(account_id="acc-01", deployment_id="dep-01")
        started_a = manager.start_bot(cmd_a)
        self.assertEqual(started_a.record.slot_id, "slot_01")

        stopped_a = manager.stop_bot(
            build_command(command_type=CommandType.STOP_BOT, account_id="acc-01", deployment_id="dep-01")
        )
        self.assertEqual(stopped_a.record.sticky_account_id, "acc-01")
        self.assertEqual(stopped_a.record.metadata.get("sticky_account_login"), cmd_a.login)
        self.assertNotIn("password", json.dumps(stopped_a.record.metadata).lower())

        cmd_changed = build_command(account_id="acc-01", deployment_id="dep-02")
        cmd_changed.account.login = "999001"
        cmd_changed.account.server = "Exness-MT5Trial17"
        started_changed = manager.start_bot(cmd_changed)

        self.assertEqual(started_changed.record.slot_id, "slot_02")
        self.assertEqual(started_changed.record.metadata.get("sticky_account_login"), "999001")

    def test_rejects_double_bind_same_account(self) -> None:
        manager, _publisher, _proc = self._build_manager()
        manager.start_bot(build_command(account_id="acc-01", deployment_id="dep-01"))

        with self.assertRaisesRegex(RuntimeError, "account_has_active_deployment"):
            manager.start_bot(build_command(account_id="acc-01", deployment_id="dep-02"))

    def test_start_bot_is_idempotent_for_same_deployment(self) -> None:
        manager, publisher, _proc = self._build_manager()
        first = manager.start_bot(build_command(account_id="acc-01", deployment_id="dep-01"))
        replay = manager.start_bot(build_command(account_id="acc-01", deployment_id="dep-01"))

        self.assertEqual(first.record.slot_id, "slot_01")
        self.assertEqual(replay.record.slot_id, "slot_01")
        self.assertEqual(replay.message, "deployment_already_active")
        self.assertEqual(
            len([event for event in publisher.events if event.event_type == EventType.BOT_STARTED]),
            1,
        )

    def test_start_bot_returns_handoff_pending_until_interactive_slot_is_ready(self) -> None:
        execution_adapter = TrackingExecutionAdapter()
        process_manager = FakeProcessManager()
        runtime_launcher = FakeRuntimeLauncher(process_manager, handoff_pending=True)
        manager, publisher, _proc = self._build_manager(
            runtime_launcher=runtime_launcher,
            execution_adapter=execution_adapter,
        )

        started = manager.start_bot(build_command(account_id="acc-pending", deployment_id="dep-pending"))

        self.assertEqual(started.message, "interactive_handoff_pending")
        self.assertEqual(started.record.state, SlotState.PREPARING)
        self.assertEqual(execution_adapter.start_calls, [])
        self.assertFalse(any(event.event_type == EventType.BOT_STARTED for event in publisher.events))

    def test_start_bot_can_prepare_existing_ready_warm_slot(self) -> None:
        manager, publisher, _proc = self._build_manager()
        record = next(item for item in manager._candidate_slots() if item.slot_id == "slot_01")
        record.state = SlotState.READY
        record.last_reason = "warm_slot_ready"
        manager._state_store.save(record)

        started = manager.start_bot(build_command(account_id="acc-ready-start", deployment_id="dep-ready-start"))

        self.assertEqual(started.record.slot_id, "slot_01")
        self.assertEqual(started.record.state, SlotState.ACTIVE)
        transitions = [
            event.payload
            for event in publisher.events
            if event.event_type == EventType.SLOT_STATE_CHANGED
        ]
        self.assertTrue(
            any(
                payload.get("previous_runner_state") == "READY"
                and payload.get("current_runner_state") == "PREPARING"
                for payload in transitions
            )
        )

    def test_start_preparation_failure_rolls_back_without_broken_slot(self) -> None:
        manager, publisher, _proc = self._build_manager()
        record = next(item for item in manager._candidate_slots() if item.slot_id == "slot_01")
        record.state = SlotState.READY
        record.last_reason = "warm_slot_ready"
        manager._state_store.save(record)
        original_transition = SlotStateMachine.transition

        def fail_preparing(self, new_state, **kwargs):
            if new_state == SlotState.PREPARING:
                raise ValueError("synthetic transition policy failure")
            return original_transition(self, new_state, **kwargs)

        with patch("runner.slot_manager.manager.SlotStateMachine.transition", fail_preparing):
            with self.assertRaisesRegex(ValueError, "synthetic transition policy failure"):
                manager.start_bot(build_command(account_id="acc-rollback", deployment_id="dep-rollback"))

        refreshed = next(item for item in manager.list_records() if item.slot_id == "slot_01")
        persisted = manager._state_store.load("slot_01")
        self.assertEqual(refreshed.state, SlotState.READY)
        self.assertFalse(refreshed.binding)
        self.assertEqual(refreshed.sticky_account_id, "")
        self.assertIsNotNone(persisted)
        self.assertEqual(persisted.state, SlotState.READY)
        self.assertFalse(persisted.binding)
        self.assertNotIn(EventType.SLOT_BROKEN, [event.event_type for event in publisher.events])

    def test_resume_pending_starts_promotes_slot_to_active_after_interactive_ready(self) -> None:
        execution_adapter = TrackingExecutionAdapter()
        process_manager = FakeProcessManager()
        runtime_launcher = FakeRuntimeLauncher(process_manager, handoff_pending=True)
        manager, publisher, _proc = self._build_manager(
            runtime_launcher=runtime_launcher,
            execution_adapter=execution_adapter,
        )

        started = manager.start_bot(build_command(account_id="acc-ready", deployment_id="dep-ready"))
        self.assertEqual(started.message, "interactive_handoff_pending")

        write_launch_response(
            manager._env,
            started.record.slot_id,
            accepted=True,
            ready=True,
            current_session_id=2,
            target_session_id=2,
        )

        resumed = manager.resume_pending_starts()

        self.assertEqual(len(resumed), 1)
        self.assertEqual(resumed[0].state, SlotState.ACTIVE)
        self.assertEqual(runtime_launcher.resumed, ["slot_01"])
        self.assertEqual(execution_adapter.start_calls, [("slot_01", 2001)])
        self.assertTrue(any(event.event_type == EventType.BOT_STARTED for event in publisher.events))

    def test_resume_command_bootstrap_failure_returns_slot_ready_without_broken(self) -> None:
        execution_adapter = TrackingExecutionAdapter()
        process_manager = FakeProcessManager()
        runtime_launcher = FatalResumeRuntimeLauncher(process_manager)
        manager, publisher, _proc = self._build_manager(
            runtime_launcher=runtime_launcher,
            execution_adapter=execution_adapter,
        )

        started = manager.start_bot(build_command(account_id="acc-canary", deployment_id="dep-canary"))
        write_launch_response(
            manager._env,
            started.record.slot_id,
            accepted=True,
            ready=True,
            current_session_id=2,
            target_session_id=2,
        )

        resumed = manager.resume_pending_starts()

        self.assertEqual(resumed, [])
        refreshed = next(item for item in manager.list_records() if item.slot_id == started.record.slot_id)
        self.assertEqual(refreshed.state, SlotState.READY)
        self.assertEqual(refreshed.sticky_account_id, "acc-canary")
        self.assertFalse(refreshed.binding)
        self.assertFalse(refreshed.metadata.get("interactive_handoff_pending"))
        self.assertEqual(runtime_launcher.cleaned, [started.record.slot_id])
        self.assertFalse(any(event.event_type == EventType.SLOT_BROKEN for event in publisher.events))
        self.assertTrue(
            any(
                event.event_type == EventType.RUNTIME_LOG
                and event.status == "interactive_handoff_resume_failed"
                for event in publisher.events
            )
        )

    def test_state_change_events_use_contract_slot_id_and_state_mapping(self) -> None:
        manager, publisher, _proc = self._build_manager()
        manager.start_bot(build_command(account_id="acc-11", deployment_id="dep-11"))

        state_events = [event for event in publisher.events if event.event_type == EventType.SLOT_STATE_CHANGED]
        self.assertTrue(state_events)
        self.assertTrue(all(event.slot_id == "slot-01" for event in state_events))
        self.assertTrue(all(event.state in {"ready", "allocated"} for event in state_events))
        self.assertTrue(all("current_runner_state" in event.payload for event in state_events))

    def test_route_execution_command_publishes_order_event(self) -> None:
        manager, publisher, _proc = self._build_manager()
        manager.start_bot(build_command(account_id="acc-order", deployment_id="dep-order"))

        result = manager.route_execution_command(
            build_command(
                command_type=CommandType.PLACE_ORDER,
                account_id="acc-order",
                deployment_id="dep-order",
                payload={"symbol": "EURUSD", "volume": 0.1, "type": "buy"},
            ),
            request={"symbol": "EURUSD", "volume": 0.1, "type": "buy"},
        )

        self.assertEqual(result["request"]["symbol"], "EURUSD")
        self.assertIn(EventType.ORDER_SENT, [event.event_type for event in publisher.events])

    def test_reconcile_marks_slot_degraded_then_broken(self) -> None:
        manager, publisher, proc = self._build_manager()
        started = manager.start_bot(build_command(account_id="acc-09", deployment_id="dep-09"))
        proc.live_pids.discard(started.record.worker_pid)

        degraded = manager.reconcile_slots()
        manager.reconcile_slots()
        record = next(item for item in manager.list_records() if item.account_id == "acc-09")

        self.assertEqual(degraded[0].state, SlotState.DEGRADED)
        self.assertEqual(record.state, SlotState.BROKEN)
        self.assertEqual(record.failure_category, SlotFailureCategory.PROCESS)
        event_types = [event.event_type for event in publisher.events]
        self.assertIn(EventType.SLOT_DEGRADED, event_types)
        self.assertIn(EventType.SLOT_BROKEN, event_types)

    def test_mt5_recovery_returns_broken_slot_to_active(self) -> None:
        manager, publisher, _proc = self._build_manager()
        started = manager.start_bot(build_command(account_id="acc-mt5", deployment_id="dep-mt5"))
        report = MT5LivenessReport(
            state=MT5LivenessState.BROKEN,
            reason="mt5_terminal_not_running",
            reasons=("mt5_terminal_not_running",),
            slot_id="slot-01",
            storage_slot_id=started.record.slot_id,
            account_id="acc-mt5",
            deployment_id="dep-mt5",
            observed_account_id="acc-mt5",
            observed_deployment_id="dep-mt5",
            runtime_state="running",
            worker_pid=started.record.worker_pid,
            adapter_pid=0,
            terminal_path=started.record.terminal_path,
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
        manager._mt5_liveness = FakeMT5LivenessWatchdog(report)
        manager._mt5_recovery = FakeMT5RecoveryCoordinator()

        recovered = manager.recover_mt5_failures()

        self.assertEqual(len(recovered), 1)
        record = next(item for item in manager.list_records() if item.account_id == "acc-mt5")
        self.assertEqual(record.state, SlotState.ACTIVE)
        self.assertEqual(record.worker_pid, 9001)
        self.assertEqual(int(record.metadata.get("adapter_pid") or 0), 9002)
        self.assertIn(EventType.RUNTIME_LOG, [event.event_type for event in publisher.events])

    def test_mt5_recovery_returns_broken_slot_to_active_without_pre_attached_session(self) -> None:
        manager, _publisher, _proc = self._build_manager()
        started = manager.start_bot(build_command(account_id="acc-mt5-inline", deployment_id="dep-mt5-inline"))
        report = MT5LivenessReport(
            state=MT5LivenessState.BROKEN,
            reason="mt5_terminal_not_running",
            reasons=("mt5_terminal_not_running",),
            slot_id="slot-01",
            storage_slot_id=started.record.slot_id,
            account_id="acc-mt5-inline",
            deployment_id="dep-mt5-inline",
            observed_account_id="acc-mt5-inline",
            observed_deployment_id="dep-mt5-inline",
            runtime_state="running",
            worker_pid=started.record.worker_pid,
            adapter_pid=0,
            terminal_path=started.record.terminal_path,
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
        manager._mt5_liveness = FakeMT5LivenessWatchdog(report)
        manager._mt5_recovery = FakeMT5RecoveryCoordinator(include_session=False)

        recovered = manager.recover_mt5_failures()

        self.assertEqual(len(recovered), 1)
        record = next(item for item in manager.list_records() if item.account_id == "acc-mt5-inline")
        self.assertEqual(record.state, SlotState.ACTIVE)
        self.assertEqual(record.worker_pid, 9001)

    def test_resume_pending_recoveries_promotes_slot_to_active_after_interactive_ready(self) -> None:
        execution_adapter = TrackingExecutionAdapter()
        process_manager = FakeProcessManager()
        runtime_launcher = FakeRuntimeLauncher(process_manager)
        manager, publisher, _proc = self._build_manager(
            runtime_launcher=runtime_launcher,
            execution_adapter=execution_adapter,
        )

        started = manager.start_bot(build_command(account_id="acc-mt5-handoff", deployment_id="dep-mt5-handoff"))
        report = MT5LivenessReport(
            state=MT5LivenessState.BROKEN,
            reason="mt5_terminal_not_running",
            reasons=("mt5_terminal_not_running",),
            slot_id="slot-01",
            storage_slot_id=started.record.slot_id,
            account_id="acc-mt5-handoff",
            deployment_id="dep-mt5-handoff",
            observed_account_id="acc-mt5-handoff",
            observed_deployment_id="dep-mt5-handoff",
            runtime_state="running",
            worker_pid=started.record.worker_pid,
            adapter_pid=0,
            terminal_path=started.record.terminal_path,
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
        manager._mt5_liveness = FakeMT5LivenessWatchdog(report)
        manager._mt5_recovery = FakeMT5RecoveryCoordinator(handoff_pending=True)

        recovered = manager.recover_mt5_failures()

        self.assertEqual(recovered, [])
        pending = next(item for item in manager.list_records() if item.account_id == "acc-mt5-handoff")
        self.assertEqual(pending.state, SlotState.REBUILDING)
        self.assertEqual(pending.metadata.get("mt5_recovery_status"), "handoff_pending")
        self.assertTrue(pending.metadata.get("interactive_handoff_pending"))

        write_launch_response(
            manager._env,
            started.record.slot_id,
            accepted=True,
            ready=True,
            current_session_id=2,
            target_session_id=2,
        )
        resumed = manager.resume_pending_recoveries()

        self.assertEqual(len(resumed), 1)
        self.assertEqual(resumed[0].state, SlotState.ACTIVE)
        refreshed = next(item for item in manager.list_records() if item.slot_id == started.record.slot_id)
        self.assertEqual(refreshed.state, SlotState.ACTIVE)
        self.assertEqual(refreshed.metadata.get("mt5_recovery_status"), "recovered")
        self.assertEqual(runtime_launcher.resumed, ["slot_01"])
        self.assertEqual(execution_adapter.start_calls[-1], ("slot_01", 2002))
        runtime_logs = [event for event in publisher.events if event.event_type == EventType.RUNTIME_LOG]
        self.assertTrue(any(event.status == "mt5_recovery_interactive_handoff_pending" for event in runtime_logs))
        self.assertTrue(any(event.status == "mt5_recovered" for event in runtime_logs))

    def test_mt5_recovery_budget_marks_slot_broken_and_stops_retries(self) -> None:
        ctx = runner_test_env(max_slots=3, extra_env={"RUNNER_MT5_RECOVERY_MAX_ATTEMPTS": "2"})
        env, root = ctx.__enter__()
        self.addCleanup(ctx.__exit__, None, None, None)

        publisher = InMemoryEventPublisher()
        process_manager = FakeProcessManager()
        runtime_launcher = FakeRuntimeLauncher(process_manager)
        state_store = SlotStateStore(root / "slot_registry", env.node_id, "normal")
        manager = SlotManager(
            env=env,
            runner_id=env.node_id,
            runner_profile="normal",
            state_store=state_store,
            process_manager=process_manager,
            runtime_launcher=runtime_launcher,
            execution_adapter=MockExecutionAdapter(),
            publisher=publisher,
            log=logging.getLogger("slot-manager-test"),
            state_sync=None,
        )

        started = manager.start_bot(build_command(account_id="acc-budget", deployment_id="dep-budget"))
        record = next(item for item in manager._candidate_slots() if item.slot_id == started.record.slot_id)
        record.metadata["mt5_recovery_attempts"] = 2

        report = MT5LivenessReport(
            state=MT5LivenessState.BROKEN,
            reason="mt5_terminal_not_running",
            reasons=("mt5_terminal_not_running",),
            slot_id="slot-01",
            storage_slot_id=record.slot_id,
            account_id="acc-budget",
            deployment_id="dep-budget",
            observed_account_id="acc-budget",
            observed_deployment_id="dep-budget",
            runtime_state="running",
            worker_pid=started.record.worker_pid,
            adapter_pid=0,
            terminal_path=started.record.terminal_path,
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
        recovery = FakeMT5RecoveryCoordinator()
        manager._mt5_liveness = FakeMT5LivenessWatchdog(report)
        manager._mt5_recovery = recovery

        recovered = manager.recover_mt5_failures()

        self.assertEqual(recovered, [])
        refreshed = next(item for item in manager.list_records() if item.slot_id == record.slot_id)
        self.assertEqual(refreshed.state, SlotState.BROKEN)
        self.assertEqual(refreshed.metadata.get("mt5_recovery_status"), "failed")
        self.assertEqual(refreshed.metadata.get("last_mt5_recovery_error"), "recovery_budget_exhausted")
        self.assertEqual(recovery.calls, [])
        runtime_logs = [event for event in publisher.events if event.event_type == EventType.RUNTIME_LOG]
        self.assertTrue(any(event.status == "mt5_recovery_budget_exhausted" for event in runtime_logs))

    def test_metrics_snapshot_includes_mt5_recovery_summary(self) -> None:
        manager, _publisher, _proc = self._build_manager()
        started = manager.start_bot(build_command(account_id="acc-mt5", deployment_id="dep-mt5"))
        record = next(item for item in manager._candidate_slots() if item.slot_id == started.record.slot_id)
        record.metadata["mt5_liveness"] = {
            "state": "broken",
            "reason": "mt5_terminal_not_running",
            "recycle": {"required": True, "scope": "deployment"},
        }
        record.metadata["mt5_recovery_status"] = "recovering"
        record.metadata["mt5_recovery_attempts"] = 2
        record.metadata["mt5_recovery_retry_after"] = time.time() + 30.0
        record.metadata["last_mt5_recovery_reason"] = "mt5_terminal_not_running"

        snapshot = manager.metrics_snapshot()

        self.assertEqual(snapshot["mt5_recovery"]["observed_slots"], 1)
        self.assertEqual(snapshot["mt5_recovery"]["broken_slots"], 1)
        self.assertEqual(snapshot["mt5_recovery"]["recovering_slots"], 1)
        self.assertEqual(snapshot["mt5_recovery"]["retry_pending_slots"], 1)
        inventory = next(item for item in snapshot["slot_inventory"] if item["slot_id"] == "slot-01")
        self.assertEqual(inventory["mt5_liveness_state"], "broken")
        self.assertEqual(inventory["mt5_recovery_status"], "recovering")
        self.assertTrue(inventory["mt5_recovery_retry_pending"])

    def test_metrics_snapshot_stops_accepting_when_no_ipc_ready_start_slots(self) -> None:
        manager, _publisher, _proc = self._build_manager()
        manager._env.require_ipc_ready_for_start = True

        snapshot = manager.metrics_snapshot()

        self.assertEqual(snapshot["slots_start_eligible"], 0)
        self.assertEqual(snapshot["slots_ipc_ready"], 0)
        self.assertFalse(snapshot["accepting_new_accounts"])
        self.assertFalse(snapshot["scale_vps"]["allow_start_on_this_runner"])
        self.assertEqual(snapshot["scale_vps"]["reason"], "no_ipc_ready_start_slots")

    def test_scale_vps_redirects_new_accounts_when_active_users_hit_soft_limit(self) -> None:
        ctx = runner_test_env(
            max_slots=15,
            extra_env={
                "RUNNER_SCALE_REDIRECT_AT": "13",
                "RUNNER_SCALE_HARD_LIMIT": "15",
            },
        )
        env, root = ctx.__enter__()
        self.addCleanup(ctx.__exit__, None, None, None)

        publisher = InMemoryEventPublisher()
        process_manager = FakeProcessManager()
        runtime_launcher = FakeRuntimeLauncher(process_manager)
        state_store = SlotStateStore(root / "slot_registry", env.node_id, "normal")
        manager = SlotManager(
            env=env,
            runner_id=env.node_id,
            runner_profile="normal",
            state_store=state_store,
            process_manager=process_manager,
            runtime_launcher=runtime_launcher,
            execution_adapter=MockExecutionAdapter(),
            publisher=publisher,
            log=logging.getLogger("slot-manager-test"),
            state_sync=None,
        )

        for idx in range(1, 14):
            account_id = f"acc-{idx:02d}"
            deployment_id = f"dep-{idx:02d}"
            manager.start_bot(build_command(account_id=account_id, deployment_id=deployment_id))

        snapshot = manager.metrics_snapshot()
        self.assertEqual(snapshot["slots_active"], 13)
        self.assertTrue(snapshot["shift_to_other_vps"])
        self.assertFalse(snapshot["accepting_new_accounts"])
        self.assertEqual(snapshot["scale_vps"]["reason"], "scale_vps_redirect_required")

        with self.assertRaisesRegex(RuntimeError, "scale_vps_redirect_required"):
            manager.start_bot(build_command(account_id="acc-14", deployment_id="dep-14"))

    def test_scale_vps_allows_sticky_reuse_while_redirecting_new_accounts(self) -> None:
        ctx = runner_test_env(
            max_slots=3,
            extra_env={
                "RUNNER_SCALE_REDIRECT_AT": "1",
                "RUNNER_SCALE_HARD_LIMIT": "3",
            },
        )
        env, root = ctx.__enter__()
        self.addCleanup(ctx.__exit__, None, None, None)

        publisher = InMemoryEventPublisher()
        process_manager = FakeProcessManager()
        runtime_launcher = FakeRuntimeLauncher(process_manager)
        state_store = SlotStateStore(root / "slot_registry", env.node_id, "normal")
        manager = SlotManager(
            env=env,
            runner_id=env.node_id,
            runner_profile="normal",
            state_store=state_store,
            process_manager=process_manager,
            runtime_launcher=runtime_launcher,
            execution_adapter=MockExecutionAdapter(),
            publisher=publisher,
            log=logging.getLogger("slot-manager-test"),
            state_sync=None,
        )

        manager.start_bot(build_command(account_id="acc-01", deployment_id="dep-01"))
        manager.stop_bot(build_command(command_type=CommandType.STOP_BOT, account_id="acc-01", deployment_id="dep-01"))
        manager.start_bot(build_command(account_id="acc-02", deployment_id="dep-02"))

        sticky_restart = manager.start_bot(build_command(account_id="acc-01", deployment_id="dep-03"))
        self.assertEqual(sticky_restart.record.slot_id, "slot_01")

        with self.assertRaisesRegex(RuntimeError, "scale_vps_redirect_required"):
            manager.start_bot(build_command(account_id="acc-03", deployment_id="dep-04"))

    def test_slot_inventory_hides_account_when_slot_has_only_sticky_state(self) -> None:
        manager, _publisher, _proc = self._build_manager()
        manager.start_bot(build_command(account_id="acc-sticky", deployment_id="dep-sticky"))
        manager.stop_bot(
            build_command(
                command_type=CommandType.STOP_BOT,
                account_id="acc-sticky",
                deployment_id="dep-sticky",
            )
        )

        record = next(item for item in manager.list_records() if item.slot_id == "slot_01")
        inventory = slot_inventory_entry(record)

        self.assertEqual(inventory["control_plane_state"], "ready")
        self.assertEqual(inventory["sticky_account_id"], "acc-sticky")
        self.assertEqual(inventory["account_id"], "")
        self.assertEqual(inventory["deployment_id"], "")
        self.assertFalse(inventory["available_for_new_account"])

    def test_slot_inventory_marks_unreserved_ready_slot_available_for_new_account(self) -> None:
        manager, _publisher, _proc = self._build_manager()
        record = next(item for item in manager.list_records() if item.slot_id == "slot_01")
        record.metadata["ipc_ready"] = True

        inventory = slot_inventory_entry(record)

        self.assertEqual(inventory["control_plane_state"], "ready")
        self.assertEqual(inventory["sticky_account_id"], "")
        self.assertEqual(inventory["active_account_id"], "")
        self.assertFalse(inventory["has_binding"])
        self.assertTrue(inventory["available_for_new_account"])
        self.assertTrue(inventory["start_eligible"])
        self.assertIn("python_mt5_ipc", inventory["supported_runtime_adapters"])

    def test_slot_inventory_blocks_unprovisioned_clean_slot_from_start_pool(self) -> None:
        manager, _publisher, _proc = self._build_manager()
        record = next(item for item in manager.list_records() if item.slot_id == "slot_01")

        inventory = slot_inventory_entry(record)

        self.assertFalse(inventory["available_for_new_account"])
        self.assertFalse(inventory["start_eligible"])
        self.assertEqual(inventory["start_block_reason"], "slot_not_ipc_ready")
        self.assertEqual(inventory["supported_runtime_adapters"], [])

    def test_slot_inventory_keeps_parking_separate_from_sticky_and_active_account(self) -> None:
        record = SlotRuntimeRecord(
            slot_id="slot_01",
            runner_id="runner-win-01",
            runner_profile="normal",
            state=SlotState.READY,
            metadata={
                "parking_state": "logged_in",
                "parking_login": "415572012",
                "parking_server": "Exness-MT5Trial14",
                "parking_is_sticky_owner": False,
                "parking_allow_trading": False,
                "ipc_ready": True,
            },
        )

        inventory = slot_inventory_entry(record)

        self.assertEqual(inventory["sticky_account_id"], "")
        self.assertEqual(inventory["active_account_id"], "")
        self.assertEqual(inventory["account_id"], "")
        self.assertEqual(inventory["parking_state"], "logged_in")
        self.assertEqual(inventory["parking_login"], "415572012")
        self.assertFalse(inventory["parking_is_sticky_owner"])
        self.assertTrue(inventory["available_for_new_account"])

    def test_begin_and_finish_verification_updates_slot_state_and_inventory(self) -> None:
        manager, _publisher, _proc = self._build_manager()

        started = manager.begin_verification(
            slot_id="slot-01",
            account_id="acc-verify",
            trace_id="trace-verify",
            job_id="501",
            attempt=2,
            terminal_path="C:/mock/slot-01/terminal64.exe",
        )
        inventory_during = slot_inventory_entry(started)

        self.assertEqual(started.state, SlotState.VERIFYING)
        self.assertEqual(inventory_during["control_plane_state"], "allocated")
        self.assertEqual(inventory_during["account_id"], "acc-verify")
        self.assertEqual(inventory_during["verification_job_id"], "501")
        self.assertEqual(inventory_during["verification_attempt"], 2)

        finished = manager.finish_verification(
            slot_id="slot-01",
            success=False,
            reason="verification_failed",
            error="terminal_initialize_failed:-10001:IPC send failed",
            failure_category=SlotFailureCategory.MT5.value,
        )
        inventory_after = slot_inventory_entry(finished)

        self.assertEqual(finished.state, SlotState.DEGRADED)
        self.assertEqual(inventory_after["control_plane_state"], "degraded")
        self.assertEqual(inventory_after["verification_status"], "failed")
        self.assertEqual(inventory_after["verification_failure_count"], 1)
        self.assertEqual(inventory_after["account_id"], "")
        self.assertGreater(float(inventory_after["verification_retry_after"] or 0.0), time.time())
        self.assertTrue(inventory_after["verification_retry_pending"])
        self.assertEqual(inventory_after["verification_quarantine_reason"], "mt5_failure")
        self.assertFalse(inventory_after["verification_attach_ready"])
        self.assertFalse(inventory_after["available_for_new_account"])
        refreshed = next(item for item in manager.list_records() if item.slot_id == "slot_01")
        self.assertGreater(float(refreshed.metadata.get("verification_retry_after") or 0.0), time.time())
        self.assertEqual(refreshed.metadata.get("verification_quarantine_reason"), "mt5_failure")

    def test_finish_verification_auth_failure_returns_ready_without_degrading_slot(self) -> None:
        manager, _publisher, _proc = self._build_manager()

        manager.begin_verification(
            slot_id="slot-01",
            account_id="acc-verify",
            trace_id="trace-verify",
            job_id="502",
            attempt=1,
            terminal_path="C:/mock/slot-01/terminal64.exe",
        )
        finished = manager.finish_verification(
            slot_id="slot-01",
            success=False,
            reason="verification_credential_failed",
            error="login_returned_false",
            failure_category=SlotFailureCategory.CREDENTIAL.value,
        )
        inventory_after = slot_inventory_entry(finished)

        self.assertEqual(finished.state, SlotState.READY)
        self.assertEqual(finished.last_error, "")
        self.assertEqual(finished.failure_category, "")
        self.assertEqual(inventory_after["control_plane_state"], "ready")
        self.assertEqual(inventory_after["verification_status"], "credential_failed")
        self.assertEqual(inventory_after["verification_failure_count"], 0)
        refreshed = next(item for item in manager.list_records() if item.slot_id == "slot_01")
        self.assertEqual(float(refreshed.metadata.get("verification_retry_after") or 0.0), 0.0)
        self.assertEqual(refreshed.metadata.get("verification_quarantine_reason"), "")

    def test_recover_verification_releases_stuck_slot_without_incrementing_failure_count(self) -> None:
        manager, _publisher, _proc = self._build_manager()

        manager.begin_verification(
            slot_id="slot-01",
            account_id="acc-verify",
            trace_id="trace-verify",
            job_id="501",
            attempt=2,
            terminal_path="C:/mock/slot-01/terminal64.exe",
        )
        recovered = manager.recover_verification(
            slot_id="slot-01",
            job_id="501",
            reason="verification_restored_after_restart",
        )
        inventory_after = slot_inventory_entry(recovered)

        self.assertIsNotNone(recovered)
        self.assertEqual(recovered.state, SlotState.READY)
        self.assertEqual(inventory_after["verification_status"], "abandoned")
        self.assertEqual(inventory_after["verification_failure_count"], 0)
        self.assertEqual(inventory_after["account_id"], "")

    def test_request_verification_recovery_writes_targeted_launch_request(self) -> None:
        manager, _publisher, _proc = self._build_manager()
        record = next(item for item in manager._candidate_slots() if item.slot_id == "slot_01")
        record.state = SlotState.DEGRADED
        record.last_reason = "verification_subprocess_timeout"
        manager._state_store.save(record)

        recovered = manager.request_verification_recovery(
            slot_id="slot-01",
            job_id="50",
            account_id="29",
            trace_id="trace-50",
            reason="verification_subprocess_timeout",
            error="verification_subprocess_timeout",
        )

        self.assertIsNotNone(recovered)
        request_path = manager._env.interactive_launch_requests_dir() / "slot_01.json"
        self.assertTrue(request_path.is_file())
        payload = json.loads(request_path.read_text(encoding="utf-8"))
        self.assertEqual(payload["slot_id"], "slot_01")
        self.assertEqual(payload["request_type"], "recover_verification_slot")
        self.assertTrue(payload["relaunch_slot"])
        self.assertEqual(payload["command_id"], "50")
        self.assertEqual(payload["trace_id"], "trace-50")

    def test_can_run_verification_rejects_foreign_sticky_slot_and_mt5_cooldown(self) -> None:
        manager, _publisher, _proc = self._build_manager()
        record = next(item for item in manager._candidate_slots() if item.slot_id == "slot_01")
        record.state = SlotState.READY
        record.sticky_account_id = "acc-sticky"
        record.metadata["verification_retry_after"] = time.time() + 60.0

        allowed_foreign, reason_foreign = manager.can_run_verification("slot-01", account_id="acc-other")
        allowed_same, reason_same = manager.can_run_verification("slot-01", account_id="acc-sticky")

        self.assertFalse(allowed_foreign)
        self.assertEqual(reason_foreign, "slot_reserved_for_sticky_account")
        self.assertFalse(allowed_same)
        self.assertEqual(reason_same, "slot_verification_cooldown")

    def test_can_run_verification_refreshes_newer_slot_registry_state(self) -> None:
        manager, _publisher, _proc = self._build_manager()
        record = next(item for item in manager._candidate_slots() if item.slot_id == "slot_01")
        record.state = SlotState.DEGRADED
        record.last_reason = "stale_in_memory"
        record.last_error = "interactive_verification_timeout"
        record.updated_at = time.time()
        record.state_version = 1

        persisted = record.clone()
        persisted.state = SlotState.READY
        persisted.last_reason = "attach_probe_passed_after_job31"
        persisted.last_error = ""
        persisted.updated_at = record.updated_at + 30.0
        persisted.state_version = 2
        manager._state_store.save(persisted)

        allowed, reason = manager.can_run_verification("slot-01", account_id="acc-verify")

        self.assertTrue(allowed)
        self.assertEqual(reason, "ok")
        refreshed = next(item for item in manager.list_records() if item.slot_id == "slot_01")
        self.assertEqual(refreshed.state, SlotState.READY)
        self.assertEqual(refreshed.last_reason, "attach_probe_passed_after_job31")
        self.assertEqual(refreshed.last_error, "")

    def test_metrics_snapshot_refreshes_newer_ipc_ready_registry_state(self) -> None:
        manager, _publisher, _proc = self._build_manager()
        record = next(item for item in manager._candidate_slots() if item.slot_id == "slot_01")
        record.state = SlotState.WARM_IDLE
        record.last_reason = "stale_warm_idle"
        record.metadata["ipc_ready"] = False
        record.updated_at = time.time()
        record.state_version = 1

        persisted = record.clone()
        persisted.state = SlotState.IPC_READY
        persisted.last_reason = "resident_ipc_ready"
        persisted.metadata["ipc_ready"] = True
        persisted.metadata["last_ipc_healthcheck_result"] = "PASS"
        persisted.updated_at = record.updated_at + 30.0
        persisted.state_version = 2
        manager._state_store.save(persisted)

        snapshot = manager.metrics_snapshot()

        self.assertEqual(snapshot["slots_ipc_ready"], 1)
        self.assertEqual(snapshot["slots_start_eligible"], 1)
        refreshed = next(item for item in manager.list_records() if item.slot_id == "slot_01")
        self.assertEqual(refreshed.state, SlotState.IPC_READY)
        self.assertTrue(refreshed.metadata["ipc_ready"])

    def test_start_selection_skips_slot_in_verification_cooldown(self) -> None:
        manager, _publisher, _proc = self._build_manager()
        record = next(item for item in manager._candidate_slots() if item.slot_id == "slot_01")
        record.state = SlotState.READY
        record.metadata["verification_retry_after"] = time.time() + 60.0

        started = manager.start_bot(build_command(account_id="acc-01", deployment_id="dep-01"))

        self.assertEqual(started.record.slot_id, "slot_02")

    def test_reconcile_ignores_ready_slot_without_live_runtime(self) -> None:
        manager, _publisher, _proc = self._build_manager()
        record = next(item for item in manager._candidate_slots() if item.slot_id == "slot_01")
        record.state = SlotState.READY
        record.sticky_account_id = "acc-sticky"
        record.worker_pid = None

        degraded = manager.reconcile_slots()
        refreshed = next(item for item in manager.list_records() if item.slot_id == "slot_01")

        self.assertEqual(degraded, [])
        self.assertEqual(refreshed.state, SlotState.READY)

    def test_rebuild_broken_slots_clears_risk_guard_and_state_sync_watch(self) -> None:
        ctx = runner_test_env(max_slots=3)
        env, root = ctx.__enter__()
        self.addCleanup(ctx.__exit__, None, None, None)

        publisher = InMemoryEventPublisher()
        process_manager = FakeProcessManager()
        runtime_launcher = FakeRuntimeLauncher(process_manager)
        state_store = SlotStateStore(root / "slot_registry", env.node_id, "normal")
        state_sync = FakeStateSync()
        manager = SlotManager(
            env=env,
            runner_id=env.node_id,
            runner_profile="normal",
            state_store=state_store,
            process_manager=process_manager,
            runtime_launcher=runtime_launcher,
            execution_adapter=MockExecutionAdapter(),
            publisher=publisher,
            log=logging.getLogger("slot-manager-test"),
            state_sync=state_sync,
        )

        started = manager.start_bot(build_command(account_id="acc-broken", deployment_id="dep-broken"))
        record = next(item for item in manager._candidate_slots() if item.slot_id == started.record.slot_id)
        record.state = SlotState.BROKEN
        record.failure_category = SlotFailureCategory.PROCESS
        manager._risk_guards[record.slot_id] = object()  # type: ignore[assignment]

        rebuilt = manager.rebuild_broken_slots()

        self.assertEqual(len(rebuilt), 1)
        self.assertNotIn(record.slot_id, manager._risk_guards)
        self.assertEqual(state_sync.unwatched, [record.slot_id])


if __name__ == "__main__":
    unittest.main()
