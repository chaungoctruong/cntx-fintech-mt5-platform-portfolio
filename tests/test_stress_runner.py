from __future__ import annotations

import logging
import json
import threading
import time
import unittest

from runner.event_publisher.publisher import InMemoryEventPublisher
from runner.models.slot_runtime import SlotState
from runner.mt5_adapter.worker_managed import MockExecutionAdapter
from runner.runtime_launcher.launcher import RuntimeLaunchResult
from runner.schemas.commands import CommandType
from runner.schemas.events import EventType
from runner.services.runner_manager import RunnerManager
from runner.slot_manager.state_store import SlotStateStore
from tests.test_support import build_command, runner_test_env


class FakeProcessManager:
    def __init__(self) -> None:
        self.live_pids: set[int] = set()

    def is_process_running(self, pid: int) -> bool:
        return pid in self.live_pids


class FakeRuntimeLauncher:
    def __init__(self, process_manager: FakeProcessManager, env=None) -> None:
        self._process_manager = process_manager
        self._env = env
        self._next_pid = 12000

    def launch_start(self, command, record):
        self._next_pid += 1
        pid = self._next_pid
        self._process_manager.live_pids.add(pid)
        active_job_path = record_metadata_path(record.slot_id)
        if self._env is not None:
            active_job_path = self._env.active_jobs_dir() / f"{command.account_id}.json"
            active_job_path.write_text(
                json.dumps(
                    {
                        "account_id": command.account_id,
                        "deployment_id": command.deployment_id,
                        "slot_id": record.slot_id,
                        "pid": pid,
                        "runtime_state": "bootstrapping",
                        "terminal_path": record.terminal_path,
                        "updated_at": time.time(),
                    }
                ),
                encoding="utf-8",
            )
        return RuntimeLaunchResult(
            slot_id=record.slot_id,
            worker_pid=pid,
            terminal_path=record.terminal_path,
            active_job_path=active_job_path,
        )

    def stop(self, record, *, keep_sticky: bool = True) -> bool:
        if record.worker_pid:
            self._process_manager.live_pids.discard(record.worker_pid)
        if self._env is not None and record.account_id:
            (self._env.active_jobs_dir() / f"{record.account_id}.json").unlink(missing_ok=True)
        return True

    def cleanup_slot(self, record, *, clear_runtime_snapshot: bool = False) -> None:
        if self._env is not None and record.account_id:
            (self._env.active_jobs_dir() / f"{record.account_id}.json").unlink(missing_ok=True)
        return

    def load_active_job(self, profile_id: str) -> dict:
        if self._env is None:
            return {}
        path = self._env.active_jobs_dir() / f"{profile_id}.json"
        try:
            return dict(json.loads(path.read_text(encoding="utf-8")))
        except Exception:
            return {}


def record_metadata_path(slot_id: str):
    from pathlib import Path

    return Path(f"C:/virtual/{slot_id}.json")


class RunnerStressTests(unittest.TestCase):
    def test_burst_multi_account_command_flow(self) -> None:
        account_count = 24
        with runner_test_env(
            max_slots=account_count + 4,
            extra_env={
                "RUNNER_COMMAND_WORKERS": "8",
                "COLD_START_CONCURRENCY": "8",
                "HEARTBEAT_SEC": "1",
                "WORKER_TELEMETRY_SEC": "1",
                "RUNNER_MT5_AUTO_RECOVERY_ENABLED": "0",
                "RUNNER_SCALE_REDIRECT_AT": str(account_count + 4),
                "RUNNER_SCALE_HARD_LIMIT": str(account_count + 4),
                "RUNNER_MT5_AUTO_RECOVERY_ENABLED": "0",
            },
        ) as (env, root):
            publisher = InMemoryEventPublisher()
            process_manager = FakeProcessManager()
            runtime_launcher = FakeRuntimeLauncher(process_manager, env)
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
            started_at = time.time()
            try:
                producers: list[threading.Thread] = []
                accounts = [f"acc-{idx:02d}" for idx in range(1, account_count + 1)]
                chunk_size = 6
                for offset in range(0, len(accounts), chunk_size):
                    chunk = accounts[offset : offset + chunk_size]
                    thread = threading.Thread(
                        target=self._submit_account_sequences,
                        args=(manager, chunk),
                        daemon=True,
                        name=f"stress-producer-{offset // chunk_size + 1}",
                    )
                    producers.append(thread)
                    thread.start()

                for thread in producers:
                    thread.join(timeout=10)
                    self.assertFalse(thread.is_alive(), f"producer thread hung: {thread.name}")

                self._wait_for(
                    lambda: self._count_events(publisher, EventType.BOT_STOPPED) >= account_count,
                    timeout_sec=20.0,
                )
            finally:
                manager.stop()

            duration = time.time() - started_at
            event_types = [event.event_type for event in publisher.events]
            self.assertEqual(self._count_events(publisher, EventType.BOT_STARTED), account_count)
            self.assertEqual(self._count_events(publisher, EventType.BOT_STOPPED), account_count)
            self.assertEqual(self._count_events(publisher, EventType.COMMAND_REJECTED), 0)
            self.assertGreaterEqual(self._count_events(publisher, EventType.ORDER_SENT), account_count * 2)
            self.assertGreaterEqual(self._count_events(publisher, EventType.ORDER_FILLED), account_count)
            self.assertIn(EventType.HEARTBEAT, event_types)
            self.assertLess(duration, 20.0, f"stress flow too slow: {duration:.2f}s")

            records = manager.slot_manager.list_records()
            active_records = [record for record in records if record.state == SlotState.ACTIVE]
            self.assertEqual(active_records, [])
            ready_records = [record for record in records if record.state == SlotState.READY]
            self.assertGreaterEqual(len(ready_records), account_count)

    def _submit_account_sequences(self, manager: RunnerManager, accounts: list[str]) -> None:
        for account_id in accounts:
            deployment_id = f"dep-{account_id}"
            manager.submit_command(build_command(account_id=account_id, deployment_id=deployment_id))
            manager.submit_command(
                build_command(
                    command_type=CommandType.PLACE_ORDER,
                    account_id=account_id,
                    deployment_id=deployment_id,
                    payload={"symbol": "EURUSD", "volume": 0.1, "type": "buy"},
                )
            )
            manager.submit_command(
                build_command(
                    command_type=CommandType.MODIFY_ORDER,
                    account_id=account_id,
                    deployment_id=deployment_id,
                    payload={"position": 1001, "sl": 1.225, "tp": 1.255},
                )
            )
            manager.submit_command(
                build_command(
                    command_type=CommandType.SYNC_STATE,
                    account_id=account_id,
                    deployment_id=deployment_id,
                )
            )
            manager.submit_command(
                build_command(
                    command_type=CommandType.CLOSE_ORDER,
                    account_id=account_id,
                    deployment_id=deployment_id,
                    payload={"position": 1001},
                )
            )
            manager.submit_command(
                build_command(
                    command_type=CommandType.STOP_BOT,
                    account_id=account_id,
                    deployment_id=deployment_id,
                )
            )

    def _count_events(self, publisher: InMemoryEventPublisher, event_type: EventType) -> int:
        return sum(1 for event in publisher.events if event.event_type == event_type)

    def _wait_for(self, predicate, *, timeout_sec: float) -> None:
        deadline = time.time() + timeout_sec
        while time.time() < deadline:
            if predicate():
                return
            time.sleep(0.05)
        self.fail("timed out waiting for stress flow to complete")


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    unittest.main()
