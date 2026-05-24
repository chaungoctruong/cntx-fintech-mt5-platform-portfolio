from __future__ import annotations

import unittest

from runner.models.slot_runtime import RunnerProfileClass, SlotBinding, SlotRuntimeRecord, SlotState
from runner.monitoring.mt5_liveness import MT5LivenessReport, MT5LivenessState, MT5RecyclePlan
from runner.services.slot_process_pair_guard import SlotProcessPairGuardian


class FakeProcessManager:
    def __init__(self) -> None:
        self.stopped_pids: list[int] = []
        self.stopped_profiles: list[dict] = []

    def stop_pid(self, pid: int) -> None:
        self.stopped_pids.append(int(pid))

    def stop_by_profile(self, profile_id: str, **kwargs) -> None:
        self.stopped_profiles.append({"profile_id": profile_id, **kwargs})


def _record() -> SlotRuntimeRecord:
    return SlotRuntimeRecord(
        slot_id="slot_01",
        runner_id="runner-win-test",
        runner_profile=RunnerProfileClass.NORMAL,
        state=SlotState.ACTIVE,
        binding=SlotBinding(
            account_id="132",
            deployment_id="867",
            login="46340000",
            server="Exness-MT5Trial17",
            bot_name="Signal Executor",
            bot_version="1",
            runtime_language="python",
            entrypoint="runner_worker",
            config_path="",
        ),
        worker_pid=2222,
        terminal_path="C:/slots/slot_01/terminal64.exe",
    )


def _report(
    *,
    reason: str,
    worker_alive: bool,
    terminal_running: bool,
    adapter_alive: bool = False,
) -> MT5LivenessReport:
    reasons = (reason,)
    return MT5LivenessReport(
        state=MT5LivenessState.BROKEN,
        reason=reason,
        reasons=reasons,
        slot_id="slot-01",
        storage_slot_id="slot_01",
        account_id="132",
        deployment_id="867",
        worker_pid=2222,
        adapter_pid=3333,
        terminal_path="C:/slots/slot_01/terminal64.exe",
        worker_alive=worker_alive,
        adapter_alive=adapter_alive,
        terminal_running=terminal_running,
        active_job_present=True,
        recycle=MT5RecyclePlan(
            recycle_worker=True,
            recycle_adapter=True,
            recycle_terminal=True,
            reason=reason,
        ),
    )


class SlotProcessPairGuardianTests(unittest.TestCase):
    def test_worker_missing_kills_exact_terminal_and_adapter(self) -> None:
        killed_paths: list[str] = []
        process_manager = FakeProcessManager()

        guardian = SlotProcessPairGuardian(
            process_manager,
            terminal_killer=lambda path, timeout_sec=0: killed_paths.append(path) or [4444],
            terminal_pids=lambda path: [],
        )

        actions = guardian.enforce(
            _record(),
            _report(reason="worker_process_missing", worker_alive=False, terminal_running=True, adapter_alive=True),
        )

        self.assertEqual(killed_paths, ["C:/slots/slot_01/terminal64.exe"])
        self.assertEqual(process_manager.stopped_pids, [3333])
        self.assertEqual([action.reason for action in actions], [
            "worker_process_missing_adapter_orphan",
            "worker_process_missing_terminal_orphan",
        ])
        self.assertTrue(all(action.success for action in actions))

    def test_terminal_missing_stops_worker_and_adapter(self) -> None:
        process_manager = FakeProcessManager()
        guardian = SlotProcessPairGuardian(process_manager)

        actions = guardian.enforce(
            _record(),
            _report(reason="mt5_terminal_not_running", worker_alive=True, terminal_running=False, adapter_alive=True),
        )

        self.assertEqual(process_manager.stopped_pids, [3333])
        self.assertEqual(len(process_manager.stopped_profiles), 1)
        self.assertEqual(process_manager.stopped_profiles[0]["profile_id"], "132")
        self.assertEqual(process_manager.stopped_profiles[0]["slot_id_override"], "slot_01")
        self.assertEqual(process_manager.stopped_profiles[0]["pid_override"], 2222)
        self.assertFalse(process_manager.stopped_profiles[0]["clear_sticky"])
        self.assertEqual([action.reason for action in actions], [
            "mt5_terminal_missing_adapter_orphan",
            "mt5_terminal_missing_worker_orphan",
        ])
        self.assertTrue(all(action.success for action in actions))

    def test_unbound_or_booting_runtime_is_left_alone(self) -> None:
        process_manager = FakeProcessManager()
        guardian = SlotProcessPairGuardian(process_manager)
        record = _record()
        record.binding = None
        report = _report(reason="worker_process_missing", worker_alive=False, terminal_running=True)

        self.assertEqual(guardian.enforce(record, report), [])
        self.assertEqual(process_manager.stopped_pids, [])
        self.assertEqual(process_manager.stopped_profiles, [])


if __name__ == "__main__":
    unittest.main()
