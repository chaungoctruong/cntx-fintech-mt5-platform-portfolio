from __future__ import annotations

import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from tempfile import TemporaryDirectory

from runner.models.slot_runtime import RunnerProfileClass, SlotBinding, SlotRuntimeRecord, SlotState
from runner.monitoring.mt5_liveness import MT5LivenessReport, MT5LivenessState, MT5RecyclePlan
from runner.services.mt5_recovery_coordinator import MT5RecoveryCoordinator
from runner.slot_manager.manager import SlotManager


class DummyEnv:
    node_id = "runner-win-test"
    mt5_boot_timeout_sec = 45.0
    mt5_recover_fatal_runtime_state = False

    def __init__(self, root: Path, *, recovery_handoff_enabled: bool) -> None:
        self.root = root
        self.mt5_instances_dir = str(root / "slots")
        self.mt5_recovery_interactive_handoff_enabled = recovery_handoff_enabled

    def execution_requests_dir(self, slot_id: str) -> Path:
        path = self.root / "execution_requests" / slot_id
        path.mkdir(parents=True, exist_ok=True)
        return path

    def execution_responses_dir(self, slot_id: str) -> Path:
        path = self.root / "execution_responses" / slot_id
        path.mkdir(parents=True, exist_ok=True)
        return path

    def execution_snapshots_dir(self) -> Path:
        path = self.root / "execution_snapshots"
        path.mkdir(parents=True, exist_ok=True)
        return path


class FakeBackendClient:
    enabled = True

    def fetch_deployment_package(self, deployment_id: str) -> dict:
        return {
            "account": {
                "login": "46340000",
                "password": "test-secret",
                "server": "Exness-MT5Trial17",
                "broker": "exness",
            },
            "deployment": {"desired_state": "running"},
        }


class FakeProcessManager:
    def __init__(self) -> None:
        self.stopped_profiles: list[tuple[str, str]] = []

    def stop_by_profile(self, profile_id: str, *, slot_id_override: str = "", pid_override=None, clear_sticky=False) -> None:
        self.stopped_profiles.append((profile_id, slot_id_override))

    def stop_pid(self, pid: int) -> None:
        pass


class FakePublisher:
    def __init__(self) -> None:
        self.events = []

    def publish(self, event) -> None:
        self.events.append(event)


class FakeRuntimeLauncher:
    def __init__(self, active_job: dict, *, handoff_required: bool = True) -> None:
        self.active_job = dict(active_job)
        self.handoff_required = handoff_required
        self.restart_calls = 0
        self.queue_calls = 0
        self.saved_jobs: list[tuple[str, dict]] = []

    def load_active_job(self, account_id: str) -> dict:
        return dict(self.active_job)

    def save_active_job(self, profile_id: str, payload: dict) -> None:
        self.saved_jobs.append((profile_id, dict(payload)))
        self.active_job = dict(payload)

    def interactive_handoff_decision(self) -> tuple[bool, int | None]:
        return self.handoff_required, 1 if self.handoff_required else None

    def queue_interactive_handoff(self, *args, **kwargs):
        self.queue_calls += 1
        return SimpleNamespace(handoff_pending=True, target_session_id=kwargs.get("target_session_id"))

    def restart_from_active_job(self, *args, **kwargs):
        self.restart_calls += 1
        return SimpleNamespace(worker_pid=1234, adapter_pid=2345)


def _record(root: Path) -> SlotRuntimeRecord:
    slot_root = root / "slots" / "slot_02"
    slot_root.mkdir(parents=True, exist_ok=True)
    terminal_path = str(slot_root / "terminal64.exe")
    return SlotRuntimeRecord(
        slot_id="slot_02",
        runner_id="runner-win-test",
        runner_profile=RunnerProfileClass.NORMAL,
        state=SlotState.BROKEN,
        binding=SlotBinding(
            account_id="132",
            deployment_id="858",
            login="46340000",
            server="Exness-MT5Trial17",
            bot_name="Signal Executor",
            bot_version="1",
            runtime_language="python",
            entrypoint="runner_worker",
            config_path="",
        ),
        worker_pid=4321,
        terminal_path=terminal_path,
    )


def _liveness(record: SlotRuntimeRecord) -> MT5LivenessReport:
    return MT5LivenessReport(
        state=MT5LivenessState.BROKEN,
        reason="mt5_terminal_not_running",
        reasons=("mt5_terminal_not_running",),
        slot_id="slot-02",
        storage_slot_id=record.slot_id,
        account_id=record.account_id,
        deployment_id=record.deployment_id,
        terminal_path=record.terminal_path,
        active_job_present=True,
        worker_alive=False,
        terminal_running=False,
        recycle=MT5RecyclePlan(
            recycle_worker=True,
            recycle_terminal=True,
            reason="mt5_terminal_not_running",
        ),
    )


def _active_job(record: SlotRuntimeRecord) -> dict:
    return {
        "profile_id": record.account_id,
        "account_id": record.account_id,
        "deployment_id": record.deployment_id,
        "slot_id": record.slot_id,
        "runtime_state": "running",
        "worker_pid": record.worker_pid,
        "terminal_path": record.terminal_path,
    }


class MT5RecoveryCoordinatorTests(unittest.TestCase):
    def test_recovery_bypasses_handoff_by_default(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            record = _record(root)
            runtime_launcher = FakeRuntimeLauncher(_active_job(record), handoff_required=True)
            result = MT5RecoveryCoordinator(
                DummyEnv(root, recovery_handoff_enabled=False),
                process_manager=FakeProcessManager(),
                runtime_launcher=runtime_launcher,
                execution_adapter=None,
                publisher=FakePublisher(),
                backend_client=FakeBackendClient(),
                sleeper=lambda _: None,
            ).recover_record(record, _liveness(record))

            self.assertTrue(result.recovered)
            self.assertFalse(result.handoff_pending)
            self.assertEqual(runtime_launcher.restart_calls, 1)
            self.assertEqual(runtime_launcher.queue_calls, 0)
            self.assertTrue(result.plan.payload.get("interactive_handoff_bypassed"))

    def test_recovery_bypasses_handoff_when_direct_restart_is_allowed(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            record = _record(root)
            runtime_launcher = FakeRuntimeLauncher(_active_job(record), handoff_required=False)
            result = MT5RecoveryCoordinator(
                DummyEnv(root, recovery_handoff_enabled=False),
                process_manager=FakeProcessManager(),
                runtime_launcher=runtime_launcher,
                execution_adapter=None,
                publisher=FakePublisher(),
                backend_client=FakeBackendClient(),
                sleeper=lambda _: None,
            ).recover_record(record, _liveness(record))

            self.assertTrue(result.recovered)
            self.assertFalse(result.handoff_pending)
            self.assertEqual(runtime_launcher.restart_calls, 1)
            self.assertEqual(runtime_launcher.queue_calls, 0)
            self.assertTrue(result.plan.payload.get("interactive_handoff_bypassed"))

    def test_recovery_can_still_use_handoff_when_explicitly_enabled(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            record = _record(root)
            runtime_launcher = FakeRuntimeLauncher(_active_job(record), handoff_required=True)
            result = MT5RecoveryCoordinator(
                DummyEnv(root, recovery_handoff_enabled=True),
                process_manager=FakeProcessManager(),
                runtime_launcher=runtime_launcher,
                execution_adapter=None,
                publisher=FakePublisher(),
                backend_client=FakeBackendClient(),
                sleeper=lambda _: None,
            ).recover_record(record, _liveness(record))

            self.assertFalse(result.recovered)
            self.assertTrue(result.handoff_pending)
            self.assertEqual(runtime_launcher.restart_calls, 0)
            self.assertEqual(runtime_launcher.queue_calls, 1)

    def test_recovery_refreshes_consumed_runtime_credentials_from_backend_package(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            record = _record(root)
            active_job = _active_job(record)
            active_job["credential_ref_consumed"] = True
            runtime_launcher = FakeRuntimeLauncher(active_job, handoff_required=False)
            result = MT5RecoveryCoordinator(
                DummyEnv(root, recovery_handoff_enabled=False),
                process_manager=FakeProcessManager(),
                runtime_launcher=runtime_launcher,
                execution_adapter=None,
                publisher=FakePublisher(),
                backend_client=FakeBackendClient(),
                sleeper=lambda _: None,
            ).recover_record(record, _liveness(record))

            self.assertTrue(result.recovered)
            self.assertEqual(runtime_launcher.restart_calls, 1)
            self.assertEqual(runtime_launcher.active_job.get("account_password"), "test-secret")
            self.assertFalse(runtime_launcher.active_job.get("credential_ref_consumed"))
            self.assertTrue(result.plan.payload.get("recovery_credentials_refreshed"))

    def test_stale_cleanup_waits_while_recovery_or_handoff_is_pending(self) -> None:
        with TemporaryDirectory() as tmp:
            record = _record(Path(tmp))
            now = time.time()

            record.metadata["mt5_recovery_status"] = "recovering"
            self.assertTrue(SlotManager._stale_cleanup_blocked_by_recovery(record, now=now))

            record.metadata["mt5_recovery_status"] = ""
            record.metadata["interactive_handoff_pending"] = True
            record.metadata["interactive_handoff_deadline_at"] = now + 30.0
            self.assertTrue(SlotManager._stale_cleanup_blocked_by_recovery(record, now=now))

            record.metadata["interactive_handoff_deadline_at"] = now - 1.0
            self.assertFalse(SlotManager._stale_cleanup_blocked_by_recovery(record, now=now))


if __name__ == "__main__":
    unittest.main()
