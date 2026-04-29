from __future__ import annotations

import json
import logging
import unittest
from unittest.mock import patch

import runner.runtime_launcher.launcher as launcher_module
from runner.models.slot_runtime import SlotBinding, SlotRuntimeRecord
from runner.runtime_launcher.launcher import RuntimeLauncher
from runner.schemas.commands import RuntimeLanguage
from tests.test_support import build_command, runner_test_env


class FakeProcessManager:
    def __init__(self) -> None:
        self.spawn_calls: list[tuple[str, str]] = []
        self.spawn_external_calls: list[tuple[str, str, list[str], dict[str, str]]] = []
        self.sidecar_calls: list[tuple[str, str, list[str], str | None, dict[str, str]]] = []
        self.stop_calls: list[tuple[str, str | None, int | None, bool]] = []

    def spawn_worker(self, slot_id: str, profile_id: str) -> int:
        self.spawn_calls.append((slot_id, profile_id))
        return 4101

    def spawn_external_worker(self, slot_id: str, profile_id: str, command: list[str], *, extra_env=None) -> int:
        self.spawn_external_calls.append((slot_id, profile_id, list(command), dict(extra_env or {})))
        return 5101

    def spawn_sidecar_worker(
        self,
        slot_id: str,
        sidecar_name: str,
        command: list[str],
        *,
        cwd: str | None = None,
        extra_env=None,
    ) -> int:
        self.sidecar_calls.append((slot_id, sidecar_name, list(command), cwd, dict(extra_env or {})))
        return 6101

    def stop_by_profile(
        self,
        profile_id: str,
        slot_id_override: str | None = None,
        pid_override: int | None = None,
        *,
        clear_sticky: bool = True,
    ) -> bool:
        self.stop_calls.append((profile_id, slot_id_override, pid_override, clear_sticky))
        return True


class RuntimeLauncherTests(unittest.TestCase):
    def _record_for(self, command) -> SlotRuntimeRecord:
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

    def test_python_launcher_writes_active_job_and_stops(self) -> None:
        with runner_test_env(extra_env={"INTERACTIVE_MT5_HANDOFF_ENABLED": "0"}) as (env, _root):
            process_manager = FakeProcessManager()
            launcher = RuntimeLauncher(env, process_manager, logging.getLogger("runtime-launcher-test"))
            command = build_command()
            record = self._record_for(command)

            result = launcher.launch_start(command, record)
            payload = json.loads(result.active_job_path.read_text(encoding="utf-8"))
            request_dir = env.execution_requests_dir("slot_01")
            response_dir = env.execution_responses_dir("slot_01")
            artifacts = [
                request_dir / "req-1.json",
                request_dir / "req-2.processing",
                request_dir / "req-3.json.tmp",
                response_dir / "resp-1.json",
                response_dir / "resp-2.processing",
                response_dir / "resp-3.json.tmp",
                env.execution_snapshots_dir() / "slot_01.json",
                env.execution_snapshots_dir() / "slot_01.json.tmp",
            ]
            for artifact in artifacts:
                artifact.parent.mkdir(parents=True, exist_ok=True)
                artifact.write_text("{}", encoding="utf-8")

            self.assertEqual(result.worker_pid, 4101)
            self.assertIsNone(result.adapter_pid)
            self.assertEqual(payload["profile_id"], command.account_id)
            self.assertEqual(payload["runner_resource_policy"]["profile_class"], "normal")
            self.assertEqual(payload["runtime_state"], "bootstrapping")
            self.assertNotIn("adapter_pid", payload)
            self.assertTrue(payload["worker_owns_mt5"])
            self.assertEqual(payload["execution_bridge_owner"], "worker_inline")
            self.assertEqual(process_manager.spawn_calls, [("slot_01", command.account_id)])
            self.assertEqual(process_manager.sidecar_calls, [])

            stopped = launcher.stop(record, keep_sticky=True)
            self.assertTrue(stopped)
            self.assertFalse(result.active_job_path.exists())
            self.assertTrue(all(not artifact.exists() for artifact in artifacts))
            self.assertEqual(process_manager.stop_calls[0][0], command.account_id)
            self.assertFalse(process_manager.stop_calls[0][3])

    def test_cpp_launcher_uses_external_process_path(self) -> None:
        with runner_test_env(extra_env={"INTERACTIVE_MT5_HANDOFF_ENABLED": "0"}) as (env, _root):
            process_manager = FakeProcessManager()
            launcher = RuntimeLauncher(env, process_manager, logging.getLogger("runtime-launcher-test"))
            command = build_command(runtime_language=RuntimeLanguage.CPP)
            record = self._record_for(command)

            result = launcher.launch_start(command, record)

            self.assertEqual(result.worker_pid, 5101)
            self.assertIsNone(result.adapter_pid)
            self.assertEqual(process_manager.spawn_calls, [])
            self.assertEqual(process_manager.sidecar_calls, [])
            self.assertEqual(process_manager.spawn_external_calls[0][0:2], ("slot_01", command.account_id))
            self.assertEqual(
                process_manager.spawn_external_calls[0][3]["RUNNER_DEPLOYMENT_ID"],
                command.deployment_id,
            )

    def test_slot_adapter_sidecar_is_explicit_compatibility_mode(self) -> None:
        with runner_test_env(
            extra_env={
                "INTERACTIVE_MT5_HANDOFF_ENABLED": "0",
                "RUNNER_SLOT_WORKER_OWNS_MT5": "0",
                "RUNNER_SLOT_ADAPTER_SIDECAR_ENABLED": "1",
            }
        ) as (env, _root):
            process_manager = FakeProcessManager()
            launcher = RuntimeLauncher(env, process_manager, logging.getLogger("runtime-launcher-test"))
            command = build_command()
            record = self._record_for(command)

            result = launcher.launch_start(command, record)
            payload = json.loads(result.active_job_path.read_text(encoding="utf-8"))

            self.assertEqual(result.worker_pid, 4101)
            self.assertEqual(result.adapter_pid, 6101)
            self.assertFalse(payload["worker_owns_mt5"])
            self.assertEqual(payload["adapter_pid"], 6101)
            self.assertEqual(payload["execution_bridge_owner"], "slot_adapter_worker")
            self.assertEqual(process_manager.sidecar_calls[0][0:2], ("slot_01", "slot_adapter_worker"))

    def test_stop_kills_only_configured_slot_terminal_when_enabled(self) -> None:
        with runner_test_env(
            extra_env={
                "INTERACTIVE_MT5_HANDOFF_ENABLED": "0",
                "KILL_TERMINAL_ON_STOP": "1",
                "MT5_INSTANCES_DIR": "C:/runner/slots",
            }
        ) as (env, _root):
            process_manager = FakeProcessManager()
            launcher = RuntimeLauncher(env, process_manager, logging.getLogger("runtime-launcher-test"))
            command = build_command()
            record = self._record_for(command)
            record.terminal_path = "C:/runner/slots/slot_01/terminal64.exe"

            with patch("runner.app.worker.mt5_surgeon.kill_existing_terminal") as kill_mock:
                launcher.stop(record, keep_sticky=True)

            kill_mock.assert_called_once()
            self.assertEqual(str(kill_mock.call_args.args[0]).replace("\\", "/"), "C:/runner/slots/slot_01")

    def test_stop_does_not_kill_terminal_outside_slots_root(self) -> None:
        with runner_test_env(
            extra_env={
                "INTERACTIVE_MT5_HANDOFF_ENABLED": "0",
                "KILL_TERMINAL_ON_STOP": "1",
                "MT5_INSTANCES_DIR": "C:/runner/slots",
            }
        ) as (env, _root):
            process_manager = FakeProcessManager()
            launcher = RuntimeLauncher(env, process_manager, logging.getLogger("runtime-launcher-test"))
            command = build_command()
            record = self._record_for(command)
            record.terminal_path = "C:/hatang/engineer/templates/exness/terminal64.exe"

            with patch("runner.app.worker.mt5_surgeon.kill_existing_terminal") as kill_mock:
                launcher.stop(record, keep_sticky=True)

            kill_mock.assert_not_called()

    def test_build_job_payload_promotes_symbol_and_runner_metadata(self) -> None:
        with runner_test_env(extra_env={"INTERACTIVE_MT5_HANDOFF_ENABLED": "0"}) as (env, _root):
            process_manager = FakeProcessManager()
            launcher = RuntimeLauncher(env, process_manager, logging.getLogger("runtime-launcher-test"))
            command = build_command(payload={"log_level": "DEBUG"})
            command.runner_id = "runner-win-01"
            command.strategy_params = {
                "strategy_name": "smc_scalper",
                "symbols": ["XAUUSD", "XAGUSD"],
                "timeframe": "M15",
            }
            record = self._record_for(command)

            payload = launcher.build_job_payload(command, record)

            self.assertEqual(payload["runner_id"], "runner-win-01")
            self.assertEqual(payload["symbol"], "XAUUSD")
            self.assertEqual(payload["symbols"], ["XAUUSD", "XAGUSD"])
            self.assertEqual(payload["payload"], {"log_level": "DEBUG"})

    def test_build_job_payload_defaults_symbol_for_mt5_runner_canary(self) -> None:
        with runner_test_env(extra_env={"INTERACTIVE_MT5_HANDOFF_ENABLED": "0"}) as (env, _root):
            process_manager = FakeProcessManager()
            launcher = RuntimeLauncher(env, process_manager, logging.getLogger("runtime-launcher-test"))
            command = build_command(payload={})
            command.bot = command.bot.model_copy(update={"bot_name": "mt5_runner_canary"})
            command.strategy_params = {}
            record = self._record_for(command)

            payload = launcher.build_job_payload(command, record)

            self.assertEqual(payload["strategy_id"], "mt5_runner_canary")
            self.assertEqual(payload["symbol"], "XAUUSD")
            self.assertEqual(payload["symbols"], ["XAUUSD"])

    def test_interactive_handoff_path_writes_pending_active_job_without_spawning(self) -> None:
        with runner_test_env(extra_env={"INTERACTIVE_MT5_HANDOFF_ENABLED": "1"}) as (env, _root):
            process_manager = FakeProcessManager()
            launcher = RuntimeLauncher(env, process_manager, logging.getLogger("runtime-launcher-test"))
            command = build_command()
            record = self._record_for(command)
            original_current = launcher_module._current_process_session_id
            original_target = launcher_module._policy_target_session_id
            original_allowed = launcher_module._session_is_allowed
            launcher_module._current_process_session_id = lambda: 0
            launcher_module._policy_target_session_id = lambda *_args, **_kwargs: 2
            launcher_module._session_is_allowed = lambda *_args, **_kwargs: False
            try:
                result = launcher.launch_start(command, record)
            finally:
                launcher_module._current_process_session_id = original_current
                launcher_module._policy_target_session_id = original_target
                launcher_module._session_is_allowed = original_allowed

            payload = json.loads(result.active_job_path.read_text(encoding="utf-8"))
            request_payload = json.loads((env.interactive_launch_requests_dir() / "slot_01.json").read_text(encoding="utf-8"))

            self.assertTrue(result.handoff_pending)
            self.assertTrue(result.attach_existing_terminal)
            self.assertEqual(result.target_session_id, 2)
            self.assertIsNone(result.worker_pid)
            self.assertIsNone(result.adapter_pid)
            self.assertEqual(payload["runtime_state"], "interactive_mt5_pending")
            self.assertTrue(payload["attach_existing_terminal"])
            self.assertTrue(payload["already_initialized"])
            self.assertEqual(process_manager.spawn_calls, [])
            self.assertEqual(process_manager.sidecar_calls, [])
            self.assertEqual(request_payload["target_session_id"], 2)
            self.assertEqual(request_payload["command_id"], command.command_id)

    def test_resume_interactive_start_spawns_attached_terminal_worker(self) -> None:
        with runner_test_env(extra_env={"INTERACTIVE_MT5_HANDOFF_ENABLED": "1"}) as (env, _root):
            process_manager = FakeProcessManager()
            launcher = RuntimeLauncher(env, process_manager, logging.getLogger("runtime-launcher-test"))
            command = build_command()
            record = self._record_for(command)
            original_current = launcher_module._current_process_session_id
            original_target = launcher_module._policy_target_session_id
            original_allowed = launcher_module._session_is_allowed
            launcher_module._current_process_session_id = lambda: 0
            launcher_module._policy_target_session_id = lambda *_args, **_kwargs: 2
            launcher_module._session_is_allowed = lambda *_args, **_kwargs: False
            try:
                launcher.launch_start(command, record)
            finally:
                launcher_module._current_process_session_id = original_current
                launcher_module._policy_target_session_id = original_target
                launcher_module._session_is_allowed = original_allowed

            result = launcher.resume_interactive_start(record)
            payload = json.loads(result.active_job_path.read_text(encoding="utf-8"))

            self.assertFalse(result.handoff_pending)
            self.assertTrue(result.attach_existing_terminal)
            self.assertEqual(result.worker_pid, 4101)
            self.assertIsNone(result.adapter_pid)
            self.assertEqual(payload["runtime_state"], "bootstrapping_attached_terminal")
            self.assertEqual(payload["execution_bridge_owner"], "worker_inline")
            self.assertEqual(process_manager.spawn_calls, [("slot_01", command.account_id)])
            self.assertEqual(process_manager.sidecar_calls, [])

    def test_queue_interactive_handoff_clears_stale_runtime_pids_for_recovery(self) -> None:
        with runner_test_env(extra_env={"INTERACTIVE_MT5_HANDOFF_ENABLED": "1"}) as (env, _root):
            process_manager = FakeProcessManager()
            launcher = RuntimeLauncher(env, process_manager, logging.getLogger("runtime-launcher-test"))
            command = build_command()
            record = self._record_for(command)

            result = launcher.queue_interactive_handoff(
                record,
                profile_id=command.account_id,
                payload={
                    "profile_id": command.account_id,
                    "account_id": command.account_id,
                    "deployment_id": command.deployment_id,
                    "slot_id": record.slot_id,
                    "terminal_path": record.terminal_path,
                    "pid": 7777,
                    "adapter_pid": 8888,
                },
                request_type="recover_mt5_slot",
                trace_id=command.trace_id,
                reason="mt5_auto_recovery",
                source="test",
                target_session_id=2,
            )

            payload = json.loads(result.active_job_path.read_text(encoding="utf-8"))

            self.assertTrue(result.handoff_pending)
            self.assertNotIn("pid", payload)
            self.assertNotIn("adapter_pid", payload)
            self.assertEqual(payload["runtime_state"], "interactive_mt5_pending")
            self.assertEqual(payload["execution_bridge_owner"], "pending")


if __name__ == "__main__":
    unittest.main()
