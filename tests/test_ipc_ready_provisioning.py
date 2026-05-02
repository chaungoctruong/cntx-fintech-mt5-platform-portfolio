from __future__ import annotations

import json
import logging
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from runner.app.worker.bot_runner.mt5_core import MT5IPCHealthResult
from runner.app.worker.runtime_provisioning_worker import provision_slot
from runner.event_publisher.publisher import InMemoryEventPublisher
from runner.models.slot_runtime import SlotBinding, SlotRuntimeRecord, SlotState
from runner.mt5_adapter.worker_managed import MockExecutionAdapter
from runner.runtime_launcher.launcher import RuntimeLaunchResult, RuntimeLauncher
from runner.schemas.commands import CommandType
from runner.slot_manager.manager import SlotManager
from runner.slot_manager.state_store import SlotStateStore
from runner.tools import seed_slots
from tests.test_support import build_command, runner_test_env


class FakeProcessManager:
    def __init__(self) -> None:
        self.live_pids: set[int] = set()
        self.spawn_calls: list[tuple[str, str, dict[str, str]]] = []

    def is_process_running(self, pid: int) -> bool:
        return pid in self.live_pids

    def spawn_worker(self, slot_id: str, profile_id: str, *, extra_env=None) -> int:
        self.spawn_calls.append((slot_id, profile_id, dict(extra_env or {})))
        pid = 3101 + len(self.spawn_calls)
        self.live_pids.add(pid)
        return pid


class FakeRuntimeLauncher:
    def __init__(self, process_manager: FakeProcessManager) -> None:
        self._process_manager = process_manager
        self.started: list[str] = []
        self._next_pid = 4200

    def launch_start(self, command, record):
        self.started.append(record.slot_id)
        self._next_pid += 1
        self._process_manager.live_pids.add(self._next_pid)
        return RuntimeLaunchResult(
            slot_id=record.slot_id,
            worker_pid=self._next_pid,
            terminal_path=record.terminal_path,
            active_job_path=Path(f"C:/virtual/{record.slot_id}.json"),
        )

    def stop(self, record, *, keep_sticky: bool = True) -> bool:
        if record.worker_pid:
            self._process_manager.live_pids.discard(record.worker_pid)
        return True

    def cleanup_slot(self, record) -> None:
        return


def _build_manager(*, max_slots: int = 1, freshness_sec: str = "0"):
    ctx = runner_test_env(
        max_slots=max_slots,
        extra_env={
            "RUNNER_REQUIRE_IPC_READY_FOR_START": "1",
            "RUNNER_IPC_READY_FRESHNESS_SEC": freshness_sec,
        },
    )
    env, root = ctx.__enter__()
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
        log=logging.getLogger("ipc-ready-slot-manager-test"),
        state_sync=None,
    )
    return ctx, env, root, manager, runtime_launcher


def _mark_ipc_ready(record, *, broker: str = "Exness", server: str = "Exness-MT5") -> None:
    record.state = SlotState.IPC_READY
    record.metadata["ipc_ready"] = True
    record.metadata["broker"] = broker
    record.metadata["server"] = server
    record.metadata["last_ipc_healthcheck_at"] = time.time()
    record.metadata["last_ipc_healthcheck_result"] = "PASS"


def _mark_bridge_ready(record, *, broker: str = "DBGMarkets", server: str = "DBGMarkets-Live") -> None:
    record.state = SlotState.WARM_IDLE
    record.metadata["runtime_adapter"] = "mt5_side_bridge"
    record.metadata["ipc_ready"] = False
    record.metadata["bridge_ready"] = True
    record.metadata["broker"] = broker
    record.metadata["server"] = server
    record.metadata["last_bridge_healthcheck_at"] = time.time()
    record.metadata["bridge_heartbeat_at"] = time.time()
    record.metadata["bridge_account_login_match"] = True


def _bound_record(command) -> SlotRuntimeRecord:
    record = SlotRuntimeRecord(slot_id="slot_01", runner_id="test-node", runner_profile="normal")
    record.set_binding(
        SlotBinding(
            account_id=command.account_id,
            deployment_id=command.deployment_id,
            login=command.login,
            server=command.server,
            bot_name=command.bot.bot_name,
            bot_version=command.bot.bot_version,
            runtime_language=command.bot.runtime_language.value,
            entrypoint=command.bot.entrypoint,
            config_path=command.bot.config_path,
        ),
        terminal_path="C:/mock/slot_01/terminal64.exe",
    )
    return record


class IPCReadyProvisioningTests(unittest.TestCase):
    def test_seed_slot_manifest_defaults_to_not_ipc_ready(self) -> None:
        with runner_test_env() as (_env, root):
            template = root / "template"
            template.mkdir()
            (template / "terminal64.exe").write_text("terminal", encoding="utf-8")
            slots_root = root / "slots"
            with patch("runner.tools.seed_slots._slot_root", return_value=slots_root):
                result = seed_slots.seed_slot_dir(1, template, dry_run=False)

            self.assertTrue(result["created"])
            manifest = json.loads((slots_root / "slot_01" / "slot_manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(manifest["state"], "SEEDED")
            self.assertFalse(manifest["ipc_ready"])
            self.assertEqual(manifest["last_ipc_healthcheck_result"], "NOT_RUN")

    def test_start_rejects_slot_without_ipc_ready(self) -> None:
        ctx, _env, _root, manager, runtime_launcher = _build_manager(max_slots=1)
        self.addCleanup(ctx.__exit__, None, None, None)

        with self.assertRaisesRegex(RuntimeError, "slot_not_ipc_ready"):
            manager.start_bot(build_command(account_id="acc-01", deployment_id="dep-01"))

        self.assertEqual(runtime_launcher.started, [])

    def test_start_selects_only_ipc_ready_slot(self) -> None:
        ctx, _env, _root, manager, runtime_launcher = _build_manager(max_slots=2)
        self.addCleanup(ctx.__exit__, None, None, None)
        record = manager._records["slot_02"]
        _mark_ipc_ready(record)
        manager._state_store.save(record)

        started = manager.start_bot(build_command(account_id="acc-02", deployment_id="dep-02"))

        self.assertEqual(started.record.slot_id, "slot_02")
        self.assertEqual(runtime_launcher.started, ["slot_02"])

    def test_start_rejects_degraded_slot_even_if_ipc_ready_flag_exists(self) -> None:
        ctx, _env, _root, manager, _runtime_launcher = _build_manager(max_slots=1)
        self.addCleanup(ctx.__exit__, None, None, None)
        record = manager._records["slot_01"]
        _mark_ipc_ready(record)
        record.state = SlotState.DEGRADED
        manager._state_store.save(record)

        with self.assertRaisesRegex(RuntimeError, "slot_degraded"):
            manager.start_bot(build_command(account_id="acc-03", deployment_id="dep-03"))

    def test_start_rejects_broker_mismatch(self) -> None:
        ctx, _env, _root, manager, _runtime_launcher = _build_manager(max_slots=1)
        self.addCleanup(ctx.__exit__, None, None, None)
        record = manager._records["slot_01"]
        _mark_ipc_ready(record, broker="DBGMarkets", server="DBGMarkets-Live")
        manager._state_store.save(record)

        with self.assertRaisesRegex(RuntimeError, "slot_broker_mismatch"):
            manager.start_bot(build_command(account_id="acc-04", deployment_id="dep-04"))

    def test_start_rejects_stale_ipc_ready_healthcheck(self) -> None:
        ctx, _env, _root, manager, _runtime_launcher = _build_manager(max_slots=1, freshness_sec="3600")
        self.addCleanup(ctx.__exit__, None, None, None)
        record = manager._records["slot_01"]
        _mark_ipc_ready(record)
        record.metadata["last_ipc_healthcheck_at"] = time.time() - 7200
        manager._state_store.save(record)

        with self.assertRaisesRegex(RuntimeError, "slot_ipc_ready_stale"):
            manager.start_bot(build_command(account_id="acc-05", deployment_id="dep-05"))

    def test_start_accepts_bridge_ready_slot_for_bridge_adapter(self) -> None:
        ctx, _env, _root, manager, runtime_launcher = _build_manager(max_slots=1)
        self.addCleanup(ctx.__exit__, None, None, None)
        record = manager._records["slot_01"]
        _mark_bridge_ready(record)
        manager._state_store.save(record)
        command = build_command(account_id="acc-bridge", deployment_id="dep-bridge")
        command.broker_metadata["runtime_adapter"] = "mt5_side_bridge"
        command.account.broker = "DBGMarkets"
        command.account.server = "DBGMarkets-Live"

        started = manager.start_bot(command)

        self.assertEqual(started.record.slot_id, "slot_01")
        self.assertEqual(runtime_launcher.started, ["slot_01"])

    def test_start_rejects_bridge_slot_when_adapter_not_requested(self) -> None:
        ctx, _env, _root, manager, _runtime_launcher = _build_manager(max_slots=1)
        self.addCleanup(ctx.__exit__, None, None, None)
        record = manager._records["slot_01"]
        _mark_bridge_ready(record)
        record.metadata.pop("runtime_adapter", None)
        manager._state_store.save(record)

        with self.assertRaisesRegex(RuntimeError, "slot_not_ipc_ready"):
            manager.start_bot(build_command(account_id="acc-no-bridge", deployment_id="dep-no-bridge"))

    def test_runtime_launcher_rejects_direct_launch_for_seeded_slot(self) -> None:
        with runner_test_env(
            extra_env={
                "RUNNER_REQUIRE_IPC_READY_FOR_START": "1",
                "RUNNER_IPC_READY_FRESHNESS_SEC": "0",
                "INTERACTIVE_MT5_HANDOFF_ENABLED": "0",
            }
        ) as (env, _root):
            launcher = RuntimeLauncher(env, FakeProcessManager(), logging.getLogger("ipc-ready-launcher-test"))
            command = build_command(account_id="acc-06", deployment_id="dep-06")
            record = _bound_record(command)
            record.state = SlotState.SEEDED
            record.metadata["ipc_ready"] = True

            with self.assertRaisesRegex(RuntimeError, "slot_not_ipc_ready"):
                launcher.launch_start(command, record)

    def test_runtime_launcher_accepts_ipc_ready_slot(self) -> None:
        with runner_test_env(
            extra_env={
                "RUNNER_REQUIRE_IPC_READY_FOR_START": "1",
                "RUNNER_IPC_READY_FRESHNESS_SEC": "0",
                "INTERACTIVE_MT5_HANDOFF_ENABLED": "0",
            }
        ) as (env, _root):
            process_manager = FakeProcessManager()
            launcher = RuntimeLauncher(env, process_manager, logging.getLogger("ipc-ready-launcher-test"))
            command = build_command(account_id="acc-07", deployment_id="dep-07")
            record = _bound_record(command)
            _mark_ipc_ready(record)

            result = launcher.launch_start(command, record)

            self.assertEqual(result.worker_pid, 3102)
            self.assertEqual(process_manager.spawn_calls[0][0:2], ("slot_01", "acc-07"))

    def test_runtime_launcher_accepts_bridge_ready_slot_for_bridge_adapter(self) -> None:
        with runner_test_env(
            extra_env={
                "RUNNER_REQUIRE_IPC_READY_FOR_START": "1",
                "RUNNER_IPC_READY_FRESHNESS_SEC": "0",
                "INTERACTIVE_MT5_HANDOFF_ENABLED": "0",
            }
        ) as (env, _root):
            process_manager = FakeProcessManager()
            launcher = RuntimeLauncher(env, process_manager, logging.getLogger("bridge-ready-launcher-test"))
            command = build_command(account_id="acc-bridge-launch", deployment_id="dep-bridge-launch")
            command.broker_metadata["runtime_adapter"] = "mt5_side_bridge"
            command.account.broker = "DBGMarkets"
            command.account.server = "DBGMarkets-Live"
            record = _bound_record(command)
            _mark_bridge_ready(record)

            result = launcher.launch_start(command, record)

            self.assertEqual(result.worker_pid, 3102)
            self.assertEqual(process_manager.spawn_calls[0][0:2], ("slot_01", "acc-bridge-launch"))

    def test_provisioning_success_sets_ipc_ready_manifest_and_registry(self) -> None:
        with runner_test_env(
            extra_env={
                "RUNNER_REQUIRE_IPC_READY_FOR_START": "1",
                "RUNNER_IPC_READY_FRESHNESS_SEC": "0",
            }
        ) as (env, _root):
            slot_dir = Path(env.storage_dir).parent / "slots" / "slot_01"
            slot_dir.mkdir(parents=True)
            terminal = slot_dir / "terminal64.exe"
            terminal.write_text("terminal", encoding="utf-8")

            def healthcheck(**_kwargs):
                return MT5IPCHealthResult(
                    status="PASS",
                    ok=True,
                    terminal_info_present=True,
                    account_info_present=True,
                    account_login=123456,
                    expected_login=123456,
                )

            result = provision_slot(
                slot_id="slot_01",
                terminal_path=str(terminal),
                broker="DBGMarkets",
                server="DBGMarkets-Live",
                login="123456",
                password="super-secret-demo-password",
                env=env,
                prelauncher=None,
                healthcheck=healthcheck,
            )

            self.assertTrue(result.ipc_ready)
            manifest_text = (slot_dir / "slot_manifest.json").read_text(encoding="utf-8")
            self.assertNotIn("super-secret-demo-password", manifest_text)
            manifest = json.loads(manifest_text)
            self.assertTrue(manifest["ipc_ready"])
            self.assertEqual(manifest["state"], "IPC_READY")
            store = SlotStateStore(env.storage_dir / "slot_registry", env.node_id, "normal")
            record = store.load("slot_01")
            self.assertIsNotNone(record)
            self.assertEqual(record.state, SlotState.IPC_READY)
            self.assertTrue(record.metadata["ipc_ready"])

    def test_provisioning_ipc_10003_twice_marks_slot_degraded(self) -> None:
        with runner_test_env() as (env, _root):
            slot_dir = Path(env.storage_dir).parent / "slots" / "slot_01"
            slot_dir.mkdir(parents=True)
            terminal = slot_dir / "terminal64.exe"
            terminal.write_text("terminal", encoding="utf-8")
            calls = {"count": 0}

            def healthcheck(**_kwargs):
                calls["count"] += 1
                return MT5IPCHealthResult(status="IPC_10003", ok=False, error_code=-10003, message="IPC initialize failed")

            result = provision_slot(
                slot_id="slot_01",
                terminal_path=str(terminal),
                broker="DBGMarkets",
                server="DBGMarkets-Live",
                login="123456",
                password="super-secret-demo-password",
                max_attempts=2,
                env=env,
                prelauncher=None,
                healthcheck=healthcheck,
            )

            self.assertFalse(result.ipc_ready)
            self.assertEqual(result.attempts, 2)
            self.assertEqual(calls["count"], 2)
            self.assertEqual(result.reason, "BLOCKED_RUNTIME_IPC_10003")
            manifest_text = (slot_dir / "slot_manifest.json").read_text(encoding="utf-8")
            self.assertNotIn("super-secret-demo-password", manifest_text)
            manifest = json.loads(manifest_text)
            self.assertFalse(manifest["ipc_ready"])
            self.assertEqual(manifest["state"], "DEGRADED")
            self.assertEqual(manifest["reason"], "BLOCKED_RUNTIME_IPC_10003")
            store = SlotStateStore(env.storage_dir / "slot_registry", env.node_id, "normal")
            record = store.load("slot_01")
            self.assertIsNotNone(record)
            self.assertEqual(record.state, SlotState.DEGRADED)
            self.assertFalse(record.metadata["ipc_ready"])

    def test_provisioning_runs_prelaunch_before_ipc_healthcheck(self) -> None:
        with runner_test_env() as (env, _root):
            slot_dir = Path(env.storage_dir).parent / "slots" / "slot_01"
            slot_dir.mkdir(parents=True)
            terminal = slot_dir / "terminal64.exe"
            terminal.write_text("terminal", encoding="utf-8")
            calls: list[str] = []

            def prelauncher(**kwargs):
                calls.append("prelaunch")
                self.assertEqual(kwargs["server"], "DBGMarkets-Live")
                self.assertEqual(kwargs["login"], "123456")
                self.assertEqual(kwargs["password"], "super-secret-demo-password")
                return True, "terminal_prelaunched_with_runtime_credentials"

            def healthcheck(**_kwargs):
                calls.append("healthcheck")
                return MT5IPCHealthResult(
                    status="PASS",
                    ok=True,
                    terminal_info_present=True,
                    account_info_present=True,
                    account_login=123456,
                    expected_login=123456,
                )

            result = provision_slot(
                slot_id="slot_01",
                terminal_path=str(terminal),
                broker="DBGMarkets",
                server="DBGMarkets-Live",
                login="123456",
                password="super-secret-demo-password",
                env=env,
                prelauncher=prelauncher,
                healthcheck=healthcheck,
            )

            self.assertTrue(result.ipc_ready)
            self.assertEqual(calls, ["prelaunch", "healthcheck"])
            manifest_text = (slot_dir / "slot_manifest.json").read_text(encoding="utf-8")
            self.assertNotIn("super-secret-demo-password", manifest_text)
            manifest = json.loads(manifest_text)
            self.assertEqual(manifest["last_prelaunch_result"], "terminal_prelaunched_with_runtime_credentials")


if __name__ == "__main__":
    unittest.main()
