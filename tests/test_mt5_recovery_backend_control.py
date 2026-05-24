from __future__ import annotations

import threading
import unittest

from runner.models.slot_runtime import RunnerProfileClass, SlotBinding, SlotRuntimeRecord, SlotState
from runner.monitoring.mt5_liveness import MT5LivenessReport, MT5LivenessState, MT5RecyclePlan
from runner.control_plane.client import hydrate_start_command
from runner.schemas.commands import AccountCredentials, BotPackageSpec, CommandType, RunnerCommand
from runner.slot_manager.manager import SlotManager


class FakeEnv:
    max_slots = 1
    mt5_auto_recovery_enabled = False
    mt5_recovery_max_attempts = 2
    mt5_recovery_cooldown_sec = 300.0


class FakeStateStore:
    def __init__(self, record: SlotRuntimeRecord, records: dict[str, SlotRuntimeRecord] | None = None) -> None:
        self.record = record
        self.records = records or {record.slot_id: record}
        self.saved: list[SlotRuntimeRecord] = []

    def load(self, slot_id: str) -> SlotRuntimeRecord | None:
        return self.records.get(slot_id)

    def save(self, record: SlotRuntimeRecord) -> None:
        self.record = record
        self.records[record.slot_id] = record
        self.saved.append(record.clone())


class FakeLiveness:
    def __init__(self, report: MT5LivenessReport) -> None:
        self.report = report

    def inspect_record(self, record: SlotRuntimeRecord) -> MT5LivenessReport:
        return self.report


class FakeRecovery:
    def __init__(self) -> None:
        self.called = False

    def recover_record(self, record: SlotRuntimeRecord, report: MT5LivenessReport):
        self.called = True
        raise AssertionError("auto recovery coordinator must not be called")


class FakePublisher:
    def __init__(self) -> None:
        self.events = []

    def publish(self, event) -> None:
        self.events.append(event)


class FakeStateSync:
    def __init__(self) -> None:
        self.unwatched: list[str] = []

    def unwatch_slot(self, slot_id: str) -> None:
        self.unwatched.append(slot_id)


class FakeSlotProcessGuard:
    def enforce(self, record: SlotRuntimeRecord, report: MT5LivenessReport):
        return []


class FakeRuntimeLauncher:
    def __init__(self) -> None:
        self.cleanup_calls = []

    def cleanup_slot(self, record: SlotRuntimeRecord, *, clear_runtime_snapshot: bool = False) -> None:
        self.cleanup_calls.append((record.slot_id, clear_runtime_snapshot))


def _record() -> SlotRuntimeRecord:
    return SlotRuntimeRecord(
        slot_id="slot_01",
        runner_id="runner-win-test",
        runner_profile=RunnerProfileClass.NORMAL,
        state=SlotState.ACTIVE,
        sticky_account_id="132",
        binding=SlotBinding(
            account_id="132",
            deployment_id="889",
            login="463422165",
            server="Exness-MT5Trial17",
            bot_name="gsalgovip",
            bot_version="1",
            runtime_language="python",
            entrypoint="runner_worker",
            config_path="",
        ),
        worker_pid=8528,
        terminal_path="C:/slots/slot_01/terminal64.exe",
    )


def _broken_report() -> MT5LivenessReport:
    return MT5LivenessReport(
        state=MT5LivenessState.BROKEN,
        reason="worker_process_missing",
        reasons=("worker_process_missing",),
        slot_id="slot-01",
        storage_slot_id="slot_01",
        account_id="132",
        deployment_id="889",
        worker_pid=8528,
        terminal_path="C:/slots/slot_01/terminal64.exe",
        worker_alive=False,
        terminal_running=True,
        active_job_present=True,
        recycle=MT5RecyclePlan(
            recycle_worker=True,
            recycle_adapter=True,
            recycle_terminal=True,
            reason="worker_process_missing",
        ),
    )


def _manager(
    record: SlotRuntimeRecord,
    report: MT5LivenessReport,
    *,
    records: dict[str, SlotRuntimeRecord] | None = None,
):
    manager = SlotManager.__new__(SlotManager)
    records = records or {record.slot_id: record}
    manager._env = FakeEnv()
    manager._runner_id = "runner-win-test"
    manager._state_store = FakeStateStore(record, records)
    manager._records = records
    manager._lock = threading.RLock()
    manager._mt5_liveness = FakeLiveness(report)
    manager._mt5_recovery = FakeRecovery()
    manager._state_sync = FakeStateSync()
    manager._slot_process_guard = FakeSlotProcessGuard()
    manager._runtime_launcher = FakeRuntimeLauncher()
    manager._backend_client = None
    manager._risk_guards = {}
    manager._publisher = FakePublisher()
    manager._publish_state_change_async = lambda *_args, **_kwargs: None
    return manager


def _start_command(*, slot_id: str = "slot-01", deployment_id: str = "889", account_id: str = "132") -> RunnerCommand:
    return RunnerCommand(
        command_type=CommandType.START_BOT,
        account=AccountCredentials(account_id=account_id, login="463422165", server="Exness-MT5Trial17"),
        deployment_id=deployment_id,
        slot_id=slot_id,
        bot=BotPackageSpec(
            bot_name="gsalgovip",
            bot_version="1",
            runtime_language="python",
            entrypoint="runner_worker",
            config_path="",
        ),
    )


class MT5BackendControlledRecoveryTests(unittest.TestCase):
    def test_disabled_auto_recovery_defers_restart_to_backend(self) -> None:
        record = _record()
        manager = _manager(record, _broken_report())

        recovered = manager.recover_mt5_failures()

        self.assertEqual(recovered, [])
        self.assertFalse(manager._mt5_recovery.called)
        self.assertEqual(record.state, SlotState.BROKEN)
        self.assertEqual(record.failure_category, "mt5_failure")
        self.assertEqual(record.metadata["mt5_recovery_status"], "backend_controlled")
        self.assertEqual(record.metadata["last_mt5_recovery_error"], "auto_recovery_disabled")
        self.assertEqual(manager._state_sync.unwatched, ["slot_01"])
        statuses = [event.status for event in manager._publisher.events]
        self.assertIn("mt5_recovery_deferred_to_backend", statuses)

    def test_backend_start_can_claim_backend_controlled_broken_slot(self) -> None:
        record = _record()
        record.state = SlotState.BROKEN
        record.metadata["mt5_recovery_status"] = "backend_controlled"
        manager = _manager(record, _broken_report())
        command = _start_command()

        reason = manager._start_availability_reason(record, "132", command)
        self.assertEqual(reason, "")

        manager._prepare_backend_controlled_broken_slot_for_start(record, command)

        self.assertEqual(record.state, SlotState.READY)
        self.assertIsNone(record.binding)
        self.assertEqual(record.sticky_account_id, "132")
        self.assertEqual(record.worker_pid, None)
        self.assertEqual(record.terminal_path, "")
        self.assertEqual(record.metadata["mt5_recovery_status"], "backend_start_claimed")
        self.assertEqual(manager._runtime_launcher.cleanup_calls, [("slot_01", True)])
        self.assertEqual(manager._state_sync.unwatched, ["slot_01"])
        statuses = [event.status for event in manager._publisher.events]
        self.assertIn("mt5_recovery_backend_start_claimed", statuses)

    def test_backend_start_cannot_claim_other_account_broken_slot(self) -> None:
        record = _record()
        record.state = SlotState.BROKEN
        record.metadata["mt5_recovery_status"] = "backend_controlled"
        manager = _manager(record, _broken_report())
        command = _start_command(account_id="999")

        reason = manager._start_availability_reason(record, "999", command)

        self.assertEqual(reason, "slot_not_available:BROKEN")

    def test_backend_recovery_start_releases_old_broken_slot_when_backend_selects_new_slot(self) -> None:
        old_record = _record()
        old_record.state = SlotState.BROKEN
        old_record.metadata["mt5_recovery_status"] = "backend_controlled"
        new_record = SlotRuntimeRecord(
            slot_id="slot_02",
            runner_id="runner-win-test",
            runner_profile=RunnerProfileClass.NORMAL,
            state=SlotState.READY,
        )
        manager = _manager(
            old_record,
            _broken_report(),
            records={"slot_01": old_record, "slot_02": new_record},
        )
        command = _start_command(slot_id="slot-02", deployment_id="889", account_id="132")

        manager._release_backend_controlled_broken_bindings_for_start(command, keep_slot_id="slot_02")

        self.assertEqual(old_record.state, SlotState.READY)
        self.assertIsNone(old_record.binding)
        self.assertEqual(old_record.sticky_account_id, "132")
        self.assertEqual(old_record.metadata["mt5_recovery_status"], "backend_old_slot_released")
        self.assertEqual(manager._runtime_launcher.cleanup_calls, [("slot_01", True)])
        statuses = [event.status for event in manager._publisher.events]
        self.assertIn("mt5_recovery_backend_old_slot_released", statuses)

    def test_hydrate_start_allows_recovery_command_slot_to_override_stale_package_slot(self) -> None:
        command = _start_command(slot_id="slot-02", deployment_id="893")
        command = command.model_copy(
            update={
                "trace_id": "mt5_recovery:893:runner-win-01:slot-02:mt5_recovery_deferred_to_backend",
            }
        )
        package_payload = {
            "account": {"account_id": "132", "login": "463422165", "password": "secret", "server": "Exness-MT5Trial17"},
            "binding": {"runner_id": "runner-win-test", "slot_id": "slot-03"},
            "deployment": {"deployment_id": "893", "slot_id": "slot-03"},
            "bot": {"bot_id": "gsalgovip", "profile_class": "normal"},
        }

        hydrated = hydrate_start_command(command, package_payload)

        self.assertEqual(hydrated.slot_id, "slot-02")

    def test_hydrate_start_rejects_non_recovery_command_slot_mismatch(self) -> None:
        command = _start_command(slot_id="slot-02", deployment_id="893")
        package_payload = {
            "account": {"account_id": "132", "login": "463422165", "password": "secret", "server": "Exness-MT5Trial17"},
            "binding": {"runner_id": "runner-win-test", "slot_id": "slot-03"},
            "deployment": {"deployment_id": "893", "slot_id": "slot-03"},
            "bot": {"bot_id": "gsalgovip", "profile_class": "normal"},
        }

        with self.assertRaisesRegex(RuntimeError, "command_slot_mismatch"):
            hydrate_start_command(command, package_payload)


if __name__ == "__main__":
    unittest.main()
