from __future__ import annotations

import json
import logging
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import runner.runtime_launcher.launcher as launcher_module
import runner.app.orchestrator.process_manager as process_manager_module
from runner.app.orchestrator.process_manager import ProcessManager
from runner.app.shared.runtime_secrets import cleanup_stale_runtime_secrets, runtime_secrets_dir, write_runtime_password_secret
from runner.models.slot_runtime import SlotBinding, SlotRuntimeRecord
from runner.runtime_launcher.launcher import RuntimeLauncher
from runner.schemas.commands import BotPackageSpec, RuntimeLanguage
from tests.test_support import build_command, runner_test_env


class FakeProcessManager:
    def __init__(self) -> None:
        self.spawn_calls: list[tuple[str, str, dict[str, str]]] = []
        self.spawn_external_calls: list[tuple[str, str, list[str], dict[str, str]]] = []
        self.sidecar_calls: list[tuple[str, str, list[str], str | None, dict[str, str]]] = []
        self.stop_calls: list[tuple[str, str | None, int | None, bool]] = []
        self.adopt_calls: list[tuple[str, str, int]] = []

    def spawn_worker(self, slot_id: str, profile_id: str, *, extra_env=None) -> int:
        self.spawn_calls.append((slot_id, profile_id, dict(extra_env or {})))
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

    def is_process_running(self, pid: int) -> bool:
        return int(pid or 0) > 0

    def adopt_worker(self, slot_id: str, profile_id: str, pid: int) -> bool:
        self.adopt_calls.append((slot_id, profile_id, int(pid)))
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
            command.account.password = "unit-runtime-password"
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
            payload_text = result.active_job_path.read_text(encoding="utf-8")
            self.assertNotIn(command.account.password, payload_text)
            self.assertNotIn("account_password", payload)
            self.assertNotIn("password", payload)
            self.assertTrue(payload["password_present"])
            secret_ref = payload["credential_ref"]
            secret_path = Path(secret_ref["path"])
            secret_path.relative_to(runtime_secrets_dir(env))
            self.assertTrue(secret_path.is_file())
            self.assertEqual(payload["profile_id"], command.account_id)
            self.assertEqual(payload["runner_resource_policy"]["profile_class"], "normal")
            self.assertEqual(payload["runtime_state"], "bootstrapping")
            self.assertNotIn("adapter_pid", payload)
            self.assertTrue(payload["worker_owns_mt5"])
            self.assertEqual(payload["execution_bridge_owner"], "worker_inline")
            self.assertEqual(len(process_manager.spawn_calls), 1)
            self.assertEqual(process_manager.spawn_calls[0][0:2], ("slot_01", command.account_id))
            self.assertEqual(process_manager.spawn_calls[0][2]["RUNNER_RUNTIME_OWNER_TOKEN"], payload["runtime_owner_token"])
            self.assertEqual(process_manager.spawn_calls[0][2]["RUNNER_RUNTIME_GENERATION"], str(payload["runtime_generation"]))
            self.assertEqual(process_manager.sidecar_calls, [])

            stopped = launcher.stop(record, keep_sticky=True)
            self.assertTrue(stopped)
            self.assertFalse(result.active_job_path.exists())
            self.assertFalse(secret_path.exists())
            self.assertTrue(all(not artifact.exists() for artifact in artifacts))
            self.assertEqual(process_manager.stop_calls[0][0], command.account_id)
            self.assertFalse(process_manager.stop_calls[0][3])

    def test_stale_runtime_secret_cleanup_removes_expired_secret(self) -> None:
        with runner_test_env(extra_env={"RUNNER_RUNTIME_SECRET_TTL_SEC": "1"}) as (env, _root):
            ref = write_runtime_password_secret(
                env,
                profile_id="acc-01",
                password="secret",
                command_id="cmd-1",
                ttl_sec=1,
            )
            secret_path = Path(ref["path"])
            self.assertTrue(secret_path.is_file())

            removed = cleanup_stale_runtime_secrets(env, now=time.time() + 2)

            self.assertIn(secret_path, removed)
            self.assertFalse(secret_path.exists())

    def test_launch_start_missing_runtime_credentials_fails_before_active_job_or_spawn(self) -> None:
        for missing_field in ("login", "password", "server"):
            with self.subTest(missing_field=missing_field):
                with runner_test_env(extra_env={"INTERACTIVE_MT5_HANDOFF_ENABLED": "0"}) as (env, _root):
                    process_manager = FakeProcessManager()
                    launcher = RuntimeLauncher(
                        env,
                        process_manager,
                        logging.getLogger("runtime-launcher-credentials-test"),
                    )
                    command = build_command()
                    setattr(command.account, missing_field, "")
                    record = self._record_for(command)

                    with self.assertRaisesRegex(RuntimeError, "missing_runtime_credentials"):
                        launcher.launch_start(command, record)

                    self.assertEqual(process_manager.spawn_calls, [])
                    self.assertFalse((env.active_jobs_dir() / f"{command.account_id}.json").exists())

    def test_cpp_launcher_uses_external_process_path(self) -> None:
        with runner_test_env(extra_env={"INTERACTIVE_MT5_HANDOFF_ENABLED": "0"}) as (env, _root):
            process_manager = FakeProcessManager()
            launcher = RuntimeLauncher(env, process_manager, logging.getLogger("runtime-launcher-test"))
            command = build_command(runtime_language=RuntimeLanguage.CPP)
            command.account.password = "cpp-runtime-password"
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
            self.assertIn("RUNNER_CREDENTIAL_REF_PATH", process_manager.spawn_external_calls[0][3])
            self.assertNotIn(command.account.password, json.dumps(process_manager.spawn_external_calls[0][3]))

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
            record.terminal_path = "C:/hatang/engineer/templates/not-a-slot/terminal64.exe"

            with patch("runner.app.worker.mt5_surgeon.kill_existing_terminal") as kill_mock:
                launcher.stop(record, keep_sticky=True)

            kill_mock.assert_not_called()

    def test_env_parses_always_on_slots(self) -> None:
        with runner_test_env(
            max_slots=10,
            extra_env={
                "RUNNER_ALWAYS_ON_SLOTS_ENABLED": "1",
                "RUNNER_ALWAYS_ON_SLOT_IDS": "slot_01,2,slot-03,9",
            },
        ) as (env, _root):
            self.assertEqual(env.always_on_slot_ids, ("slot_01", "slot_02", "slot_03", "slot_09"))
            self.assertTrue(env.slot_is_always_on("slot-02"))
            self.assertTrue(env.slot_is_always_on("slot_09"))
            self.assertFalse(env.slot_is_always_on("slot_04"))

    def test_stop_preserves_always_on_slot_terminal_even_when_global_kill_enabled(self) -> None:
        with runner_test_env(
            extra_env={
                "INTERACTIVE_MT5_HANDOFF_ENABLED": "0",
                "KILL_TERMINAL_ON_STOP": "1",
                "MT5_INSTANCES_DIR": "C:/runner/slots",
                "RUNNER_ALWAYS_ON_SLOTS_ENABLED": "1",
                "RUNNER_ALWAYS_ON_SLOT_IDS": "slot_01",
            }
        ) as (env, _root):
            process_manager = FakeProcessManager()
            launcher = RuntimeLauncher(env, process_manager, logging.getLogger("runtime-launcher-test"))
            command = build_command()
            record = self._record_for(command)
            record.terminal_path = "C:/runner/slots/slot_01/terminal64.exe"

            with patch("runner.app.worker.mt5_surgeon.kill_existing_terminal") as kill_mock:
                launcher.stop(record, keep_sticky=True)

            kill_mock.assert_not_called()

    def test_process_manager_stops_worker_tree_but_preserves_always_on_terminal(self) -> None:
        with runner_test_env(
            extra_env={
                "MT5_INSTANCES_DIR": "C:/runner/slots",
                "RUNNER_ALWAYS_ON_SLOTS_ENABLED": "1",
                "RUNNER_ALWAYS_ON_SLOT_IDS": "slot_01",
            }
        ) as (env, _root):
            process_manager = ProcessManager(env, logging.getLogger("process-manager-test"))
            process_manager._profile_to_slot_pid["acc-01"] = ("slot_01", 1234)
            process_manager._slot_to_profile["slot_01"] = "acc-01"
            process_manager._account_slot_map["acc-01"] = "slot_01"

            with patch("runner.app.orchestrator.process_manager.terminate_worker") as terminate_mock:
                stopped = process_manager.stop_by_profile("acc-01")

            self.assertTrue(stopped)
            expected_terminal = str(Path("C:/runner/slots/slot_01/terminal64.exe").resolve())
            terminate_mock.assert_called_once_with(
                1234,
                kill_tree=True,
                preserve_exe_paths=[expected_terminal],
            )

    def test_process_manager_preserves_slot_terminal_when_kill_terminal_on_stop_disabled(self) -> None:
        with runner_test_env(
            extra_env={
                "MT5_INSTANCES_DIR": "C:/runner/slots",
                "KILL_TERMINAL_ON_STOP": "0",
            }
        ) as (env, _root):
            process_manager = ProcessManager(env, logging.getLogger("process-manager-test"))
            process_manager._profile_to_slot_pid["acc-01"] = ("slot_01", 1234)
            process_manager._slot_to_profile["slot_01"] = "acc-01"
            process_manager._account_slot_map["acc-01"] = "slot_01"

            with patch("runner.app.orchestrator.process_manager.terminate_worker") as terminate_mock:
                stopped = process_manager.stop_by_profile("acc-01")

            self.assertTrue(stopped)
            expected_terminal = str(Path("C:/runner/slots/slot_01/terminal64.exe").resolve())
            terminate_mock.assert_called_once_with(
                1234,
                kill_tree=True,
                preserve_exe_paths=[expected_terminal],
            )

    def test_process_tree_preserve_matches_only_configured_slot_terminal(self) -> None:
        class FakeProc:
            def __init__(self, exe: str, name: str = "terminal64.exe", cwd: str = "C:/runner/slots/slot_01") -> None:
                self._exe = exe
                self._name = name
                self._cwd = cwd

            def exe(self) -> str:
                return self._exe

            def name(self) -> str:
                return self._name

            def cwd(self) -> str:
                return self._cwd

        preserved = process_manager_module._normalize_preserve_paths(
            ["C:/runner/slots/slot_01/terminal64.exe"]
        )
        self.assertTrue(
            process_manager_module._process_matches_preserved_exe(
                FakeProc("C:/runner/slots/slot_01/terminal64.exe"),
                preserved,
            )
        )
        self.assertFalse(
            process_manager_module._process_matches_preserved_exe(
                FakeProc("C:/runner/slots/slot_02/terminal64.exe", cwd="C:/runner/slots/slot_02"),
                preserved,
            )
        )
        self.assertFalse(
            process_manager_module._process_matches_preserved_exe(
                FakeProc("C:/runner/slots/slot_01/bot-helper.exe", name="bot-helper.exe"),
                preserved,
            )
        )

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

    def test_gsalgo_runtime_config_uses_wider_default_spread_guard(self) -> None:
        with runner_test_env(
            extra_env={
                "INTERACTIVE_MT5_HANDOFF_ENABLED": "0",
                "BACKEND_URL": "https://backend.example",
                "BACKEND_API_KEY": "unit-backend-key",
            }
        ) as (env, root):
            source_root = root / "bot-trading" / "GsAlgo"
            (source_root / "deploy").mkdir(parents=True, exist_ok=True)
            (source_root / "bot.py").write_text("print('bot')\n", encoding="utf-8")
            (source_root / "deploy" / "worker.config.template.json").write_text(
                json.dumps(
                    {
                        "mode": "live_mt5",
                        "data_source": "mt5",
                        "symbol": "XAUUSD.G",
                        "risk": {"min_lot": 0.01, "max_spread_points": 80},
                        "mt5": {},
                    }
                ),
                encoding="utf-8",
            )
            process_manager = FakeProcessManager()
            launcher = RuntimeLauncher(env, process_manager, logging.getLogger("runtime-launcher-test"))
            command = build_command()
            command.bot = BotPackageSpec(
                bot_name="GsAlgo",
                bot_version="0.1.2",
                runtime_language=RuntimeLanguage.PYTHON,
                entrypoint="bot.py",
                config_path="deploy/worker.config.template.json",
                resource_hints={"source_root": str(source_root)},
            )
            command.strategy_params = {}
            record = self._record_for(command)

            payload = launcher.build_job_payload(command, record)
            runtime_config = json.loads(Path(payload["config_path"]).read_text(encoding="utf-8"))

            self.assertEqual(payload["strategy_id"], "gsalgo_mt5_bot")
            self.assertEqual(runtime_config["risk"]["max_spread_points"], 500.0)

    def test_gsalgo_runtime_config_allows_explicit_spread_override(self) -> None:
        with runner_test_env(
            extra_env={
                "INTERACTIVE_MT5_HANDOFF_ENABLED": "0",
                "BACKEND_URL": "https://backend.example",
                "BACKEND_API_KEY": "unit-backend-key",
            }
        ) as (env, root):
            source_root = root / "bot-trading" / "GsAlgo"
            (source_root / "deploy").mkdir(parents=True, exist_ok=True)
            (source_root / "bot.py").write_text("print('bot')\n", encoding="utf-8")
            (source_root / "deploy" / "worker.config.template.json").write_text(
                json.dumps({"risk": {"max_spread_points": 500}, "mt5": {}}),
                encoding="utf-8",
            )
            process_manager = FakeProcessManager()
            launcher = RuntimeLauncher(env, process_manager, logging.getLogger("runtime-launcher-test"))
            command = build_command(payload={"max_spread_points": 650})
            command.bot = BotPackageSpec(
                bot_name="GsAlgo",
                bot_version="0.1.2",
                runtime_language=RuntimeLanguage.PYTHON,
                entrypoint="bot.py",
                config_path="deploy/worker.config.template.json",
                resource_hints={"source_root": str(source_root)},
            )
            command.strategy_params = {}
            record = self._record_for(command)

            payload = launcher.build_job_payload(command, record)
            runtime_config = json.loads(Path(payload["config_path"]).read_text(encoding="utf-8"))

            self.assertEqual(runtime_config["risk"]["max_spread_points"], 650.0)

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
            self.assertEqual(request_payload["target_session_id"], 2)
            self.assertEqual(request_payload["command_id"], command.command_id)

    def test_resume_interactive_start_adopts_worker_spawned_by_handoff(self) -> None:
        with runner_test_env(extra_env={"INTERACTIVE_MT5_HANDOFF_ENABLED": "1"}) as (env, _root):
            process_manager = FakeProcessManager()
            launcher = RuntimeLauncher(env, process_manager, logging.getLogger("runtime-launcher-test"))
            command = build_command()
            record = self._record_for(command)
            payload = launcher.build_job_payload(command, record, attach_existing_terminal=True)
            payload.update(
                {
                    "pid": 7777,
                    "worker_pid": 7777,
                    "spawn_pending": False,
                    "runtime_state": "bootstrapping_attached_terminal",
                }
            )
            launcher.save_active_job(command.profile_id, payload)

            result = launcher.resume_interactive_start(record)

            self.assertEqual(result.worker_pid, 7777)
            self.assertTrue(result.attach_existing_terminal)
            self.assertEqual(process_manager.spawn_calls, [])
            self.assertEqual(process_manager.adopt_calls, [("slot_01", command.profile_id, 7777)])
            self.assertEqual(process_manager.sidecar_calls, [])

    def test_resume_interactive_start_requires_worker_spawned_by_handoff(self) -> None:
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

            with self.assertRaisesRegex(RuntimeError, "interactive_worker_not_started"):
                launcher.resume_interactive_start(record)

            self.assertEqual(process_manager.spawn_calls, [])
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
