from __future__ import annotations

import json
import logging
import time
import unittest
from pathlib import Path

from runner.app.worker.bot_runner.mt5_core import MT5IPCHealthResult
from runner.app.worker.resident_slot_worker import ResidentSlotWorker
from runner.event_publisher.publisher import InMemoryEventPublisher
from runner.models.slot_runtime import SlotRuntimeRecord, SlotState, SlotStateMachine
from runner.mt5_adapter.worker_managed import MockExecutionAdapter
from runner.runtime_launcher.launcher import RuntimeLaunchResult
from runner.slot_manager.manager import SlotManager
from runner.slot_manager.state_store import SlotStateStore
from tests.test_support import build_command, runner_test_env


class FakeProcessManager:
    def __init__(self) -> None:
        self.live_pids: set[int] = set()

    def is_process_running(self, pid: int) -> bool:
        return pid in self.live_pids


class FakeRuntimeLauncher:
    def __init__(self) -> None:
        self.started: list[str] = []

    def launch_start(self, command, record):
        self.started.append(record.slot_id)
        return RuntimeLaunchResult(
            slot_id=record.slot_id,
            worker_pid=5001,
            terminal_path=record.terminal_path,
            active_job_path=Path(f"C:/virtual/{record.slot_id}.json"),
        )

    def stop(self, record, *, keep_sticky: bool = True) -> bool:
        return True

    def cleanup_slot(self, record) -> None:
        return


def _build_manager(*, require_resident: bool = True):
    ctx = runner_test_env(
        max_slots=1,
        extra_env={
            "RUNNER_REQUIRE_IPC_READY_FOR_START": "1",
            "RUNNER_REQUIRE_RESIDENT_WORKER_FOR_START": "1" if require_resident else "0",
            "RUNNER_IPC_READY_FRESHNESS_SEC": "0",
            "RUNNER_RESIDENT_WORKER_FRESHNESS_SEC": "0",
        },
    )
    env, root = ctx.__enter__()
    state_store = SlotStateStore(root / "slot_registry", env.node_id, "normal")
    launcher = FakeRuntimeLauncher()
    manager = SlotManager(
        env=env,
        runner_id=env.node_id,
        runner_profile="normal",
        state_store=state_store,
        process_manager=FakeProcessManager(),
        runtime_launcher=launcher,
        execution_adapter=MockExecutionAdapter(),
        publisher=InMemoryEventPublisher(),
        log=logging.getLogger("resident-slot-manager-test"),
        state_sync=None,
    )
    return ctx, env, root, manager, launcher


class ResidentSlotWorkerTests(unittest.TestCase):
    def test_resident_slot_state_machine_happy_path(self) -> None:
        record = SlotRuntimeRecord(slot_id="slot_01", runner_id="test-node", runner_profile="normal")
        machine = SlotStateMachine(record)
        for state in (
            SlotState.CREATED,
            SlotState.SEEDED,
            SlotState.RESIDENT_STARTING,
            SlotState.TERMINAL_LAUNCHED,
            SlotState.IPC_CHECKING,
            SlotState.IPC_READY,
            SlotState.WARM_IDLE,
            SlotState.RESERVED,
            SlotState.RUNNING,
            SlotState.STOPPING,
            SlotState.WARM_IDLE,
        ):
            machine.transition(state, reason=f"to_{state.value.lower()}")
        self.assertEqual(record.state, SlotState.WARM_IDLE)

    def test_start_rejects_ipc_ready_slot_without_resident_owner(self) -> None:
        ctx, _env, _root, manager, launcher = _build_manager(require_resident=True)
        self.addCleanup(ctx.__exit__, None, None, None)
        record = manager._records["slot_01"]
        record.state = SlotState.IPC_READY
        record.metadata.update(
            {
                "ipc_ready": True,
                "broker": "Exness",
                "server": "Exness-MT5",
                "last_ipc_healthcheck_at": time.time(),
            }
        )
        manager._state_store.save(record)

        with self.assertRaisesRegex(RuntimeError, "slot_resident_worker_missing"):
            manager.start_bot(build_command(account_id="acc-01", deployment_id="dep-01"))
        self.assertEqual(launcher.started, [])

    def test_start_accepts_resident_owned_ipc_ready_slot(self) -> None:
        ctx, _env, _root, manager, launcher = _build_manager(require_resident=True)
        self.addCleanup(ctx.__exit__, None, None, None)
        record = manager._records["slot_01"]
        record.state = SlotState.IPC_READY
        record.metadata.update(
            {
                "ipc_ready": True,
                "broker": "Exness",
                "server": "Exness-MT5",
                "last_ipc_healthcheck_at": time.time(),
                "resident_worker_owner": True,
                "resident_worker_pid": 1234,
                "resident_worker_heartbeat_at": time.time(),
            }
        )
        manager._state_store.save(record)

        result = manager.start_bot(build_command(account_id="acc-02", deployment_id="dep-02"))

        self.assertEqual(result.record.slot_id, "slot_01")
        self.assertEqual(launcher.started, ["slot_01"])

    def test_resident_worker_marks_degraded_after_two_ipc_10003(self) -> None:
        with runner_test_env() as (env, root):
            slot_dir = root / "slots" / "slot_01"
            slot_dir.mkdir(parents=True)
            terminal = slot_dir / "terminal64.exe"
            terminal.write_text("terminal", encoding="utf-8")
            calls = {"health": 0}

            def prelauncher(**_kwargs):
                return True, "terminal_prelaunched_with_runtime_credentials"

            def healthcheck(**_kwargs):
                calls["health"] += 1
                return MT5IPCHealthResult(status="IPC_10003", ok=False, error_code=-10003, message="IPC initialize failed")

            worker = ResidentSlotWorker(
                env=env,
                slot_id="slot_01",
                terminal_path=str(terminal),
                broker="DBGMarkets",
                server="DBGMarkets-Live",
                login="123456",
                password="super-secret-demo-password",
                max_attempts=2,
                prelauncher=prelauncher,
                healthcheck=healthcheck,
            )

            result = worker.run_once()

            self.assertFalse(result.ipc_ready)
            self.assertEqual(result.state, "DEGRADED")
            self.assertEqual(result.reason, "BLOCKED_RUNTIME_IPC_10003")
            self.assertEqual(calls["health"], 2)
            manifest_text = (slot_dir / "slot_manifest.json").read_text(encoding="utf-8")
            self.assertNotIn("super-secret-demo-password", manifest_text)
            manifest = json.loads(manifest_text)
            self.assertFalse(manifest["ipc_ready"])
            self.assertFalse(manifest["resident_worker_owner"])

    def test_resident_worker_success_marks_ipc_ready_owner_without_secret(self) -> None:
        with runner_test_env() as (env, root):
            slot_dir = root / "slots" / "slot_01"
            slot_dir.mkdir(parents=True)
            terminal = slot_dir / "terminal64.exe"
            terminal.write_text("terminal", encoding="utf-8")

            def prelauncher(**_kwargs):
                return True, "terminal_prelaunched_with_runtime_credentials"

            def healthcheck(**_kwargs):
                return MT5IPCHealthResult(
                    status="PASS",
                    ok=True,
                    terminal_info_present=True,
                    account_info_present=True,
                    account_login=123456,
                    expected_login=123456,
                )

            worker = ResidentSlotWorker(
                env=env,
                slot_id="slot_01",
                terminal_path=str(terminal),
                broker="DBGMarkets",
                server="DBGMarkets-Live",
                login="123456",
                password="super-secret-demo-password",
                prelauncher=prelauncher,
                healthcheck=healthcheck,
            )

            result = worker.run_once()

            self.assertTrue(result.ipc_ready)
            manifest_text = (slot_dir / "slot_manifest.json").read_text(encoding="utf-8")
            self.assertNotIn("super-secret-demo-password", manifest_text)
            manifest = json.loads(manifest_text)
            self.assertTrue(manifest["ipc_ready"])
            self.assertTrue(manifest["resident_worker_owner"])
            store = SlotStateStore(env.storage_dir / "slot_registry", env.node_id, "normal")
            record = store.load("slot_01")
            self.assertIsNotNone(record)
            self.assertEqual(record.state, SlotState.IPC_READY)
            self.assertTrue(record.metadata["resident_worker_owner"])

    def test_resident_worker_refresh_keeps_ready_slot_start_eligible(self) -> None:
        with runner_test_env() as (env, root):
            slot_dir = root / "slots" / "slot_01"
            slot_dir.mkdir(parents=True)
            terminal = slot_dir / "terminal64.exe"
            terminal.write_text("terminal", encoding="utf-8")
            store = SlotStateStore(env.storage_dir / "slot_registry", env.node_id, "normal")
            seed = SlotRuntimeRecord(
                slot_id="slot_01",
                runner_id=env.node_id,
                runner_profile="normal",
                state=SlotState.IPC_READY,
                terminal_path=str(terminal),
            )
            seed.mark_ipc_ready(broker="DBGMarkets", server="DBGMarkets-Live", reason="seed_ready")
            seed.mark_resident_owner(worker_pid=1111, status="resident_ipc_ready")
            store.save(seed)
            observed_states: list[SlotState] = []

            def prelauncher(**_kwargs):
                return True, "prelaunch_skipped"

            def healthcheck(**_kwargs):
                current = store.load("slot_01")
                self.assertIsNotNone(current)
                observed_states.append(current.state)
                return MT5IPCHealthResult(
                    status="PASS",
                    ok=True,
                    terminal_info_present=True,
                    account_info_present=True,
                    account_login=123456,
                    expected_login=123456,
                )

            worker = ResidentSlotWorker(
                env=env,
                slot_id="slot_01",
                terminal_path=str(terminal),
                broker="DBGMarkets",
                server="DBGMarkets-Live",
                login="123456",
                password="super-secret-demo-password",
                prelauncher=prelauncher,
                healthcheck=healthcheck,
            )

            result = worker.run_once()

            self.assertTrue(result.ipc_ready)
            self.assertEqual(observed_states, [SlotState.IPC_READY])
            record = store.load("slot_01")
            self.assertIsNotNone(record)
            self.assertEqual(record.state, SlotState.IPC_READY)


if __name__ == "__main__":
    unittest.main()
