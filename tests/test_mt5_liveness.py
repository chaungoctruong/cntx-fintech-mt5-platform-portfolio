from __future__ import annotations

import json
import time
import unittest
from pathlib import Path

from runner.models.slot_runtime import RunnerProfileClass, SlotBinding, SlotRuntimeRecord, SlotState
from runner.monitoring.mt5_liveness import MT5LivenessState, MT5TerminalLivenessWatchdog
from tests.test_support import runner_test_env


class FakeProcessProbe:
    def __init__(self, *, alive_pids: set[int] | None = None, running_paths: set[str] | None = None) -> None:
        self._alive_pids = {int(pid) for pid in (alive_pids or set())}
        self._running_paths = {str(path).lower() for path in (running_paths or set())}

    def pid_alive(self, pid: int | None) -> bool:
        return bool(pid) and int(pid) in self._alive_pids

    def executable_running(self, executable_path: str) -> bool:
        return str(executable_path or "").lower() in self._running_paths


class MT5LivenessTests(unittest.TestCase):
    def _write_json(self, path: Path, payload: dict) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    def _build_record(self) -> SlotRuntimeRecord:
        record = SlotRuntimeRecord(
            slot_id="slot_01",
            runner_id="runner-win-01",
            runner_profile=RunnerProfileClass.NORMAL,
            state=SlotState.ACTIVE,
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
        record.worker_pid = 3210
        return record

    def test_running_slot_with_fresh_snapshot_is_healthy(self) -> None:
        with runner_test_env() as (env, _root):
            now = 1000.0
            record = self._build_record()
            active_job = {
                "slot_id": "slot_01",
                "account_id": "acc-01",
                "deployment_id": "dep-01",
                "pid": 3210,
                "adapter_pid": 6543,
                "terminal_path": record.terminal_path,
                "runtime_state": "running",
                "updated_at": now - 5.0,
            }
            snapshot = {
                "slot_id": "slot_01",
                "updated_at": now - 2.0,
                "terminal_running": True,
            }
            self._write_json(env.active_jobs_dir() / "acc-01.json", active_job)
            self._write_json(env.execution_snapshots_dir() / "slot_01.json", snapshot)

            watchdog = MT5TerminalLivenessWatchdog(
                env,
                process_probe=FakeProcessProbe(
                    alive_pids={3210, 6543},
                    running_paths={record.terminal_path},
                ),
                now_fn=lambda: now,
            )
            report = watchdog.inspect_record(record)

            self.assertEqual(report.state, MT5LivenessState.HEALTHY)
            self.assertEqual(report.slot_id, "slot-01")
            self.assertFalse(report.should_recycle)
            self.assertEqual(report.reason, "mt5_terminal_healthy")

    def test_ready_sticky_slot_without_live_binding_is_not_treated_as_broken(self) -> None:
        with runner_test_env() as (env, _root):
            record = SlotRuntimeRecord(
                slot_id="slot_01",
                runner_id="runner-win-01",
                runner_profile=RunnerProfileClass.NORMAL,
                state=SlotState.READY,
                sticky_account_id="acc-01",
            )
            watchdog = MT5TerminalLivenessWatchdog(
                env,
                process_probe=FakeProcessProbe(),
                now_fn=lambda: 1000.0,
            )

            report = watchdog.inspect_record(record)

            self.assertEqual(report.state, MT5LivenessState.HEALTHY)
            self.assertFalse(report.should_recycle)
            self.assertEqual(report.reason, "mt5_terminal_healthy")

    def test_bootstrap_within_grace_is_degraded_but_not_recycled(self) -> None:
        with runner_test_env() as (env, _root):
            now = 2000.0
            record = self._build_record()
            active_job = {
                "slot_id": "slot_01",
                "account_id": "acc-01",
                "deployment_id": "dep-01",
                "pid": 3210,
                "terminal_path": record.terminal_path,
                "runtime_state": "bootstrapping",
                "updated_at": now - 3.0,
            }
            self._write_json(env.active_jobs_dir() / "acc-01.json", active_job)

            watchdog = MT5TerminalLivenessWatchdog(
                env,
                process_probe=FakeProcessProbe(alive_pids={3210}, running_paths=set()),
                now_fn=lambda: now,
            )
            report = watchdog.inspect_record(record)

            self.assertEqual(report.state, MT5LivenessState.DEGRADED)
            self.assertEqual(report.reason, "runtime_bootstrap_in_progress")
            self.assertFalse(report.should_recycle)

    def test_preparing_slot_without_active_job_waits_for_bootstrap_grace(self) -> None:
        with runner_test_env() as (env, _root):
            now = 2050.0
            record = self._build_record()
            record.state = SlotState.PREPARING
            record.updated_at = now - 5.0

            watchdog = MT5TerminalLivenessWatchdog(
                env,
                process_probe=FakeProcessProbe(running_paths={record.terminal_path}),
                now_fn=lambda: now,
                boot_grace_sec=60.0,
            )
            report = watchdog.inspect_record(record)

            self.assertEqual(report.state, MT5LivenessState.DEGRADED)
            self.assertEqual(report.reason, "active_job_pending_for_target")
            self.assertFalse(report.should_recycle)

    def test_active_slot_missing_active_job_after_grace_recycles(self) -> None:
        with runner_test_env() as (env, _root):
            now = 2060.0
            record = self._build_record()
            record.state = SlotState.ACTIVE
            record.updated_at = now - 5.0

            watchdog = MT5TerminalLivenessWatchdog(
                env,
                process_probe=FakeProcessProbe(running_paths={record.terminal_path}),
                now_fn=lambda: now,
                boot_grace_sec=60.0,
            )
            report = watchdog.inspect_record(record)

            self.assertEqual(report.state, MT5LivenessState.BROKEN)
            self.assertEqual(report.reason, "active_job_missing_for_target")
            self.assertTrue(report.should_recycle)

    def test_recovery_pending_within_grace_is_degraded_but_not_recycled(self) -> None:
        with runner_test_env() as (env, _root):
            now = 2100.0
            record = self._build_record()
            active_job = {
                "slot_id": "slot_01",
                "account_id": "acc-01",
                "deployment_id": "dep-01",
                "pid": 3210,
                "terminal_path": record.terminal_path,
                "runtime_state": "recovery_pending",
                "updated_at": now - 3.0,
            }
            self._write_json(env.active_jobs_dir() / "acc-01.json", active_job)

            watchdog = MT5TerminalLivenessWatchdog(
                env,
                process_probe=FakeProcessProbe(alive_pids={3210}, running_paths=set()),
                now_fn=lambda: now,
            )
            report = watchdog.inspect_record(record)

            self.assertEqual(report.state, MT5LivenessState.DEGRADED)
            self.assertEqual(report.reason, "runtime_bootstrap_in_progress")
            self.assertFalse(report.should_recycle)

    def test_running_slot_with_dead_terminal_is_broken_and_recycles(self) -> None:
        with runner_test_env() as (env, _root):
            now = 3000.0
            record = self._build_record()
            active_job = {
                "slot_id": "slot_01",
                "account_id": "acc-01",
                "deployment_id": "dep-01",
                "pid": 3210,
                "adapter_pid": 6543,
                "terminal_path": record.terminal_path,
                "runtime_state": "running",
                "updated_at": now - 20.0,
            }
            snapshot = {
                "slot_id": "slot_01",
                "updated_at": now - 2.0,
                "terminal_running": False,
            }
            self._write_json(env.active_jobs_dir() / "acc-01.json", active_job)
            self._write_json(env.execution_snapshots_dir() / "slot_01.json", snapshot)

            watchdog = MT5TerminalLivenessWatchdog(
                env,
                process_probe=FakeProcessProbe(alive_pids={3210, 6543}, running_paths=set()),
                now_fn=lambda: now,
            )
            report = watchdog.inspect_record(record)

            self.assertEqual(report.state, MT5LivenessState.BROKEN)
            self.assertIn("mt5_terminal_not_running", report.reasons)
            self.assertTrue(report.recycle.recycle_worker)
            self.assertTrue(report.recycle.recycle_adapter)
            self.assertTrue(report.recycle.recycle_terminal)

    def test_running_slot_with_hung_snapshot_is_broken(self) -> None:
        with runner_test_env() as (env, _root):
            now = 4000.0
            record = self._build_record()
            active_job = {
                "slot_id": "slot_01",
                "account_id": "acc-01",
                "deployment_id": "dep-01",
                "pid": 3210,
                "adapter_pid": 6543,
                "terminal_path": record.terminal_path,
                "runtime_state": "running",
                "updated_at": now - 160.0,
            }
            snapshot = {
                "slot_id": "slot_01",
                "updated_at": now - 120.0,
                "terminal_running": True,
            }
            self._write_json(env.active_jobs_dir() / "acc-01.json", active_job)
            self._write_json(env.execution_snapshots_dir() / "slot_01.json", snapshot)

            watchdog = MT5TerminalLivenessWatchdog(
                env,
                process_probe=FakeProcessProbe(
                    alive_pids={3210, 6543},
                    running_paths={record.terminal_path},
                ),
                now_fn=lambda: now,
                snapshot_stale_sec=30.0,
                snapshot_hard_timeout_sec=60.0,
            )
            report = watchdog.inspect_record(record)

            self.assertEqual(report.state, MT5LivenessState.BROKEN)
            self.assertEqual(report.reason, "execution_snapshot_hung")
            self.assertTrue(report.should_recycle)

    def test_deployment_mismatch_is_broken(self) -> None:
        with runner_test_env() as (env, _root):
            now = 5000.0
            record = self._build_record()
            active_job = {
                "slot_id": "slot_01",
                "account_id": "acc-01",
                "deployment_id": "dep-other",
                "pid": 3210,
                "adapter_pid": 6543,
                "terminal_path": record.terminal_path,
                "runtime_state": "running",
                "updated_at": now - 2.0,
            }
            snapshot = {
                "slot_id": "slot_01",
                "updated_at": now - 1.0,
                "terminal_running": True,
            }
            self._write_json(env.active_jobs_dir() / "acc-01.json", active_job)
            self._write_json(env.execution_snapshots_dir() / "slot_01.json", snapshot)

            watchdog = MT5TerminalLivenessWatchdog(
                env,
                process_probe=FakeProcessProbe(
                    alive_pids={3210, 6543},
                    running_paths={record.terminal_path},
                ),
                now_fn=lambda: now,
            )
            report = watchdog.inspect_record(record)

            self.assertEqual(report.state, MT5LivenessState.BROKEN)
            self.assertEqual(report.reason, "deployment_identity_mismatch")
            self.assertEqual(report.observed_deployment_id, "dep-other")
            self.assertEqual(report.recycle.scope, "deployment")

    def test_fatal_runtime_state_is_degraded_without_auto_recycle_by_default(self) -> None:
        with runner_test_env() as (env, _root):
            now = 6000.0
            record = self._build_record()
            active_job = {
                "slot_id": "slot_01",
                "account_id": "acc-01",
                "deployment_id": "dep-01",
                "pid": 3210,
                "terminal_path": record.terminal_path,
                "runtime_state": "fatal_strategy_load_failed",
                "updated_at": now - 2.0,
            }
            self._write_json(env.active_jobs_dir() / "acc-01.json", active_job)

            watchdog = MT5TerminalLivenessWatchdog(
                env,
                process_probe=FakeProcessProbe(alive_pids={3210}, running_paths={record.terminal_path}),
                now_fn=lambda: now,
            )
            report = watchdog.inspect_record(record)

            self.assertEqual(report.state, MT5LivenessState.DEGRADED)
            self.assertEqual(report.reason, "runtime_state_fatal")
            self.assertFalse(report.should_recycle)
            self.assertFalse(report.details["fatal_runtime_auto_recovery_enabled"])

    def test_fatal_runtime_state_can_opt_into_auto_recycle(self) -> None:
        with runner_test_env(extra_env={"RUNNER_MT5_RECOVER_FATAL_RUNTIME_STATE": "1"}) as (env, _root):
            now = 6100.0
            record = self._build_record()
            active_job = {
                "slot_id": "slot_01",
                "account_id": "acc-01",
                "deployment_id": "dep-01",
                "pid": 3210,
                "terminal_path": record.terminal_path,
                "runtime_state": "fatal_mt5_terminal_not_running",
                "updated_at": now - 2.0,
            }
            self._write_json(env.active_jobs_dir() / "acc-01.json", active_job)

            watchdog = MT5TerminalLivenessWatchdog(
                env,
                process_probe=FakeProcessProbe(alive_pids=set(), running_paths=set()),
                now_fn=lambda: now,
            )
            report = watchdog.inspect_record(record)

            self.assertEqual(report.state, MT5LivenessState.BROKEN)
            self.assertTrue(report.should_recycle)
            self.assertTrue(report.details["fatal_runtime_auto_recovery_enabled"])


if __name__ == "__main__":
    unittest.main()
