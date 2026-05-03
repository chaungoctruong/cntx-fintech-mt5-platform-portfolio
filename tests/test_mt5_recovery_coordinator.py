from __future__ import annotations

import json
import unittest
from unittest.mock import patch

import runner.runtime_launcher.launcher as launcher_module
from runner.event_publisher.publisher import InMemoryEventPublisher
from runner.models.slot_runtime import RunnerProfileClass, SlotBinding, SlotRuntimeRecord, SlotState
from runner.monitoring.mt5_liveness import MT5LivenessReport, MT5LivenessState, MT5RecyclePlan
from runner.mt5_adapter.base import MT5SlotSession
from runner.services.mt5_recovery_coordinator import MT5RecoveryCoordinator
from tests.test_support import runner_test_env


class FakeProcessManager:
    def __init__(self) -> None:
        self.stopped_profiles: list[tuple[str, str, int | None]] = []
        self.stopped_pids: list[int] = []
        self.worker_pid = 9101
        self.adapter_pid = 9202

    def stop_by_profile(self, profile_id: str, slot_id_override: str | None = None, pid_override: int | None = None, *, clear_sticky: bool = True) -> bool:
        self.stopped_profiles.append((profile_id, str(slot_id_override or ""), pid_override))
        return True

    def stop_pid(self, pid: int) -> None:
        self.stopped_pids.append(int(pid))

    def spawn_worker(self, slot_id: str, profile_id: str, *, extra_env=None) -> int | None:
        return self.worker_pid

    def spawn_external_worker(self, slot_id: str, profile_id: str, command, *, extra_env=None) -> int | None:
        return self.worker_pid

    def spawn_sidecar_worker(self, slot_id: str, sidecar_name: str, command, *, cwd=None, extra_env=None) -> int | None:
        return self.adapter_pid


class FakeExecutionAdapter:
    def start_or_attach(self, record: SlotRuntimeRecord, timeout_sec: float) -> MT5SlotSession:
        return MT5SlotSession(
            slot_id=record.slot_id,
            terminal_path=record.terminal_path,
            worker_pid=record.worker_pid,
            account_id=record.account_id,
            deployment_id=record.deployment_id,
            binding_snapshot=record.binding.to_dict() if record.binding else {},
        )


class MT5RecoveryCoordinatorTests(unittest.TestCase):
    def _record(self) -> SlotRuntimeRecord:
        record = SlotRuntimeRecord(
            slot_id="slot_01",
            runner_id="runner-win-01",
            runner_profile=RunnerProfileClass.NORMAL,
            state=SlotState.BROKEN,
        )
        record.set_binding(
            SlotBinding(
                account_id="acc-01",
                deployment_id="dep-01",
                login="1001",
                server="Exness-MT5",
                bot_name="ema_smc",
                bot_version="1.0.0",
                runtime_language="python",
                entrypoint="main.py",
                config_path="config/default.json",
            ),
            terminal_path="C:/runner/slot_01/terminal64.exe",
        )
        record.worker_pid = 4001
        record.metadata["adapter_pid"] = 4002
        return record

    def _liveness(self) -> MT5LivenessReport:
        return MT5LivenessReport(
            state=MT5LivenessState.BROKEN,
            reason="mt5_terminal_not_running",
            reasons=("mt5_terminal_not_running",),
            slot_id="slot-01",
            storage_slot_id="slot_01",
            account_id="acc-01",
            deployment_id="dep-01",
            observed_account_id="acc-01",
            observed_deployment_id="dep-01",
            runtime_state="running",
            worker_pid=4001,
            adapter_pid=4002,
            terminal_path="C:/runner/slot_01/terminal64.exe",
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

    def test_plan_recovery_contains_full_stack_steps(self) -> None:
        with runner_test_env() as (env, _root):
            coordinator = MT5RecoveryCoordinator(
                env,
                process_manager=FakeProcessManager(),
                runtime_launcher=None,
                execution_adapter=FakeExecutionAdapter(),
                publisher=InMemoryEventPublisher(),
            )
            plan = coordinator.plan_recovery(self._record(), self._liveness())

            self.assertIsNotNone(plan)
            self.assertEqual(plan.scope, "full_stack")
            self.assertEqual(plan.slot_id, "slot-01")
            self.assertIn("stop_worker", [step.action for step in plan.steps])
            self.assertIn("start_adapter", [step.action for step in plan.steps])
            self.assertIn("sync_state", [step.action for step in plan.steps])

    def test_recover_record_restarts_worker_and_adapter(self) -> None:
        with runner_test_env(
            extra_env={
                "INTERACTIVE_MT5_HANDOFF_ENABLED": "0",
                "RUNNER_SLOT_WORKER_OWNS_MT5": "0",
                "RUNNER_SLOT_ADAPTER_SIDECAR_ENABLED": "1",
            }
        ) as (env, _root):
            profile_path = env.active_jobs_dir() / "acc-01.json"
            profile_path.write_text(
                json.dumps(
                    {
                        "profile_id": "acc-01",
                        "account_id": "acc-01",
                        "deployment_id": "dep-01",
                        "slot_id": "slot_01",
                        "pid": 4001,
                        "adapter_pid": 4002,
                        "terminal_path": "C:/runner/slot_01/terminal64.exe",
                        "runtime_state": "running",
                        "runtime_language": "python",
                    }
                ),
                encoding="utf-8",
            )
            publisher = InMemoryEventPublisher()
            process_manager = FakeProcessManager()
            coordinator = MT5RecoveryCoordinator(
                env,
                process_manager=process_manager,
                runtime_launcher=None,
                execution_adapter=FakeExecutionAdapter(),
                publisher=publisher,
            )

            result = coordinator.recover_record(self._record(), self._liveness())

            self.assertTrue(result.recovered)
            self.assertEqual(result.worker_pid, 9101)
            self.assertEqual(result.adapter_pid, 9202)
            self.assertEqual(process_manager.stopped_profiles[0][0], "acc-01")
            self.assertIn(4002, process_manager.stopped_pids)
            updated = json.loads(profile_path.read_text(encoding="utf-8"))
            self.assertEqual(updated["pid"], 9101)
            self.assertEqual(updated["adapter_pid"], 9202)
            self.assertEqual(updated["runtime_state"], "bootstrapping")
            self.assertGreaterEqual(
                len([event for event in publisher.events if event.event_type.value == "RUNTIME_LOG"]),
                2,
            )

    def test_recover_record_queues_interactive_handoff_when_service_session_is_blocked(self) -> None:
        with runner_test_env(extra_env={"INTERACTIVE_MT5_HANDOFF_ENABLED": "1"}) as (env, _root):
            profile_path = env.active_jobs_dir() / "acc-01.json"
            profile_path.write_text(
                json.dumps(
                    {
                        "profile_id": "acc-01",
                        "account_id": "acc-01",
                        "deployment_id": "dep-01",
                        "slot_id": "slot_01",
                        "pid": 4001,
                        "adapter_pid": 4002,
                        "terminal_path": "C:/runner/slot_01/terminal64.exe",
                        "runtime_state": "running",
                        "runtime_language": "python",
                    }
                ),
                encoding="utf-8",
            )
            publisher = InMemoryEventPublisher()
            process_manager = FakeProcessManager()
            execution_adapter = FakeExecutionAdapter()
            coordinator = MT5RecoveryCoordinator(
                env,
                process_manager=process_manager,
                runtime_launcher=None,
                execution_adapter=execution_adapter,
                publisher=publisher,
            )

            original_current = launcher_module._current_process_session_id
            original_target = launcher_module._policy_target_session_id
            original_allowed = launcher_module._session_is_allowed
            launcher_module._current_process_session_id = lambda: 0
            launcher_module._policy_target_session_id = lambda *_args, **_kwargs: 2
            launcher_module._session_is_allowed = lambda *_args, **_kwargs: False
            try:
                with (
                    patch("runner.services.mt5_recovery_coordinator.kill_existing_terminal") as kill_terminal,
                    patch.object(execution_adapter, "start_or_attach", side_effect=AssertionError("should_not_attach")),
                ):
                    result = coordinator.recover_record(self._record(), self._liveness())
            finally:
                launcher_module._current_process_session_id = original_current
                launcher_module._policy_target_session_id = original_target
                launcher_module._session_is_allowed = original_allowed

            self.assertFalse(result.recovered)
            self.assertTrue(result.handoff_pending)
            self.assertEqual(result.target_session_id, 2)
            self.assertEqual(result.reason, "interactive_handoff_pending")
            self.assertEqual(process_manager.stopped_profiles[0][0], "acc-01")
            self.assertIn(4002, process_manager.stopped_pids)
            kill_terminal.assert_not_called()

            updated = json.loads(profile_path.read_text(encoding="utf-8"))
            self.assertEqual(updated["runtime_state"], "interactive_mt5_pending")
            self.assertTrue(updated["spawn_pending"])
            self.assertTrue(updated["attach_existing_terminal"])
            self.assertTrue(updated["already_initialized"])
            self.assertEqual(updated["interactive_mt5_target_session_id"], 2)

            request = json.loads((env.interactive_launch_requests_dir() / "slot_01.json").read_text(encoding="utf-8"))
            self.assertEqual(request["request_type"], "recover_mt5_slot")
            self.assertEqual(request["target_session_id"], 2)

    def test_recover_record_rejects_identity_mismatch(self) -> None:
        with runner_test_env() as (env, _root):
            (env.active_jobs_dir() / "acc-01.json").write_text(
                json.dumps(
                    {
                        "profile_id": "acc-01",
                        "account_id": "acc-01",
                        "deployment_id": "dep-other",
                        "slot_id": "slot_01",
                    }
                ),
                encoding="utf-8",
            )
            coordinator = MT5RecoveryCoordinator(
                env,
                process_manager=FakeProcessManager(),
                runtime_launcher=None,
                execution_adapter=FakeExecutionAdapter(),
                publisher=InMemoryEventPublisher(),
            )

            result = coordinator.recover_record(self._record(), self._liveness())

            self.assertFalse(result.recovered)
            self.assertEqual(result.reason, "identity_mismatch")

    def test_recover_record_blocks_consumed_runtime_credentials(self) -> None:
        with runner_test_env() as (env, _root):
            (env.active_jobs_dir() / "acc-01.json").write_text(
                json.dumps(
                    {
                        "profile_id": "acc-01",
                        "account_id": "acc-01",
                        "deployment_id": "dep-01",
                        "slot_id": "slot_01",
                        "runtime_state": "fatal_login_error",
                        "last_failure_reason": "missing_runtime_credentials",
                        "credential_ref_consumed": True,
                    }
                ),
                encoding="utf-8",
            )
            publisher = InMemoryEventPublisher()
            process_manager = FakeProcessManager()
            coordinator = MT5RecoveryCoordinator(
                env,
                process_manager=process_manager,
                runtime_launcher=None,
                execution_adapter=FakeExecutionAdapter(),
                publisher=publisher,
            )

            result = coordinator.recover_record(self._record(), self._liveness())

            self.assertFalse(result.recovered)
            self.assertEqual(result.reason, "runtime_credentials_consumed")
            self.assertEqual(process_manager.stopped_profiles, [])
            self.assertTrue(any(event.status == "recovery_blocked" for event in publisher.events))

    def test_clear_execution_bridge_removes_processing_and_tmp_artifacts(self) -> None:
        with runner_test_env() as (env, _root):
            coordinator = MT5RecoveryCoordinator(
                env,
                process_manager=FakeProcessManager(),
                runtime_launcher=None,
                execution_adapter=FakeExecutionAdapter(),
                publisher=InMemoryEventPublisher(),
            )
            artifacts = [
                env.execution_requests_dir("slot_01") / "req-1.json",
                env.execution_requests_dir("slot_01") / "req-2.processing",
                env.execution_requests_dir("slot_01") / "req-3.json.tmp",
                env.execution_responses_dir("slot_01") / "resp-1.json",
                env.execution_responses_dir("slot_01") / "resp-2.processing",
                env.execution_responses_dir("slot_01") / "resp-3.json.tmp",
                env.execution_snapshots_dir() / "slot_01.json",
                env.execution_snapshots_dir() / "slot_01.json.tmp",
            ]
            for artifact in artifacts:
                artifact.parent.mkdir(parents=True, exist_ok=True)
                artifact.write_text("{}", encoding="utf-8")

            coordinator._clear_execution_bridge("slot_01")

            self.assertTrue(all(not artifact.exists() for artifact in artifacts))


if __name__ == "__main__":
    unittest.main()
