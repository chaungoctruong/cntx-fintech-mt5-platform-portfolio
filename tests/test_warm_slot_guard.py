from __future__ import annotations

import time
import unittest
import os
from pathlib import Path
from unittest.mock import Mock, patch

from runner.app.interactive_mt5_handoff import write_launch_request
from runner.app.interactive_prewarm import _selected_slot_names, _slot_has_core_runtime
from runner.app.interactive_verification_handoff import (
    load_verification_request,
    load_verification_response,
    update_verification_request,
    write_verification_request,
)
from runner.app.warm_slot_guard import (
    _effective_repair_batch,
    _missing_repair_candidates,
    _mark_running_recovered_slots,
    _process_verification_requests,
    _requested_repair_candidates,
    _run_repair,
    _sleep_between_guard_cycles,
    _slot_is_idle_warm_candidate,
    _start_interactive_start_worker,
)
from runner.models.slot_runtime import SlotRuntimeRecord, SlotState
from runner.slot_manager.state_store import SlotStateStore
from tests.test_support import runner_test_env


class WarmSlotGuardTests(unittest.TestCase):
    def test_selected_slot_names_normalizes_and_deduplicates_explicit_ids(self) -> None:
        selected = _selected_slot_names(15, 15, "slot_03,3, SLOT-01 , slot15 , nope , 16")
        self.assertEqual(selected, ["slot_03", "slot_01", "slot_15"])

    def test_slot_is_idle_warm_candidate_accepts_missing_idle_warm_row(self) -> None:
        ok, reason = _slot_is_idle_warm_candidate(
            {
                "slot_id": "slot_05",
                "running": False,
                "active_job": False,
                "has_binding": False,
                "mode": "warm",
                "slot_state": "READY",
            }
        )
        self.assertTrue(ok)
        self.assertEqual(reason, "repairable")

    def test_slot_is_idle_warm_candidate_rejects_active_or_bound_rows(self) -> None:
        ok_active, reason_active = _slot_is_idle_warm_candidate(
            {
                "slot_id": "slot_02",
                "running": False,
                "active_job": True,
                "has_binding": False,
                "mode": "warm",
                "slot_state": "READY",
            }
        )
        ok_bound, reason_bound = _slot_is_idle_warm_candidate(
            {
                "slot_id": "slot_03",
                "running": False,
                "active_job": False,
                "has_binding": True,
                "mode": "active",
                "slot_state": "ACTIVE",
            }
        )
        self.assertFalse(ok_active)
        self.assertEqual(reason_active, "active_job")
        self.assertFalse(ok_bound)
        self.assertEqual(reason_bound, "has_binding")

    def test_missing_repair_candidates_honors_cooldown_and_running_slots(self) -> None:
        now = time.time()
        candidates, skipped = _missing_repair_candidates(
            [
                {
                    "slot_id": "slot_01",
                    "running": False,
                    "active_job": False,
                    "has_binding": False,
                    "mode": "warm",
                    "slot_state": "READY",
                },
                {
                    "slot_id": "slot_02",
                    "running": True,
                    "active_job": False,
                    "has_binding": False,
                    "mode": "warm",
                    "slot_state": "READY",
                },
                {
                    "slot_id": "slot_03",
                    "running": False,
                    "active_job": False,
                    "has_binding": False,
                    "mode": "warm",
                    "slot_state": "DEGRADED",
                },
            ],
            ["slot_01", "slot_02", "slot_03", "slot_04"],
            last_repair_at={"slot_03": now - 5.0},
            now=now,
            cooldown_sec=20.0,
        )
        self.assertEqual(candidates, ["slot_01", "slot_04"])
        self.assertEqual(skipped["slot_02"], "already_running")
        self.assertEqual(skipped["slot_03"], "repair_cooldown")

    def test_requested_repair_candidate_allows_running_idle_degraded_slot(self) -> None:
        skipped: dict[str, str] = {}
        candidates, rows = _requested_repair_candidates(
            {
                "slot_04": {
                    "slot_id": "slot_04",
                    "request_type": "recover_verification_slot",
                    "relaunch_slot": True,
                    "reason": "verification_subprocess_timeout",
                }
            },
            [
                {
                    "slot_id": "slot_04",
                    "running": True,
                    "active_job": False,
                    "has_binding": False,
                    "mode": "warm",
                    "slot_state": "DEGRADED",
                }
            ],
            ["slot_04"],
            skipped,
        )

        self.assertEqual(candidates, ["slot_04"])
        self.assertEqual(rows["slot_04"]["repair_reason"], "verification_subprocess_timeout")
        self.assertEqual(skipped, {})

    def test_effective_repair_batch_escalates_when_backlog_is_large(self) -> None:
        self.assertEqual(_effective_repair_batch(0, 1), 0)
        self.assertEqual(_effective_repair_batch(1, 1), 1)
        self.assertEqual(_effective_repair_batch(4, 1), 2)
        self.assertEqual(_effective_repair_batch(5, 3), 3)

    def test_slot_has_core_runtime_requires_terminal_and_config(self) -> None:
        with runner_test_env() as (_env, root):
            slot_dir = root / "instances" / "slot_01"
            templates_root = root / "templates"
            slot_dir.mkdir(parents=True, exist_ok=True)
            self.assertFalse(_slot_has_core_runtime(slot_dir))

            (slot_dir / "terminal64.exe").write_text("", encoding="utf-8")
            self.assertFalse(_slot_has_core_runtime(slot_dir))

            (slot_dir / "Config").mkdir(parents=True, exist_ok=True)
            (slot_dir / "Config" / "servers.dat").write_text("keep", encoding="utf-8")
            (templates_root / "MQL5" / "Experts" / "Examples").mkdir(parents=True, exist_ok=True)
            (templates_root / "MQL5" / "Indicators" / "Examples").mkdir(parents=True, exist_ok=True)
            (templates_root / "Profiles" / "Charts" / "Default").mkdir(parents=True, exist_ok=True)
            (templates_root / "MQL5" / "Profiles" / "Charts" / "Default").mkdir(parents=True, exist_ok=True)
            (templates_root / "MQL5" / "Experts" / "Examples" / "Moving Average.ex5").write_text("template", encoding="utf-8")
            (templates_root / "MQL5" / "Indicators" / "Examples" / "MACD.ex5").write_text("template", encoding="utf-8")
            (templates_root / "Profiles" / "Charts" / "Default" / "chart04.chr").write_text("template", encoding="utf-8")
            (templates_root / "MQL5" / "Profiles" / "Charts" / "Default" / "chart04.chr").write_text("template", encoding="utf-8")

            self.assertTrue(_slot_has_core_runtime(slot_dir))
            self.assertFalse(_slot_has_core_runtime(slot_dir, templates_root))

            (slot_dir / "MQL5" / "Experts" / "Examples").mkdir(parents=True, exist_ok=True)
            (slot_dir / "MQL5" / "Indicators" / "Examples").mkdir(parents=True, exist_ok=True)
            (slot_dir / "Profiles" / "Charts" / "Default").mkdir(parents=True, exist_ok=True)
            (slot_dir / "MQL5" / "Profiles" / "Charts" / "Default").mkdir(parents=True, exist_ok=True)
            (slot_dir / "MQL5" / "Experts" / "Examples" / "Moving Average.ex5").write_text("slot", encoding="utf-8")
            (slot_dir / "MQL5" / "Indicators" / "Examples" / "MACD.ex5").write_text("slot", encoding="utf-8")
            (slot_dir / "Profiles" / "Charts" / "Default" / "chart04.chr").write_text("slot", encoding="utf-8")
            (slot_dir / "MQL5" / "Profiles" / "Charts" / "Default" / "chart04.chr").write_text("slot", encoding="utf-8")
            self.assertTrue(_slot_has_core_runtime(slot_dir, templates_root))

    @patch("runner.app.warm_slot_guard.subprocess.call", return_value=0)
    def test_run_repair_passes_stable_window_to_interactive_prewarm(self, call_mock) -> None:
        exit_code = _run_repair(
            ["slot_03"],
            stagger_sec=4.0,
            settle_sec=8.0,
            stable_sec=20.0,
            final_settle_sec=20.0,
            attempts=2,
        )

        self.assertEqual(exit_code, 0)
        cmd = call_mock.call_args.args[0]
        self.assertIn("--stable-sec", cmd)
        self.assertIn("20.0", cmd)
        self.assertIn("--slot-ids", cmd)
        self.assertIn("slot_03", cmd)

    @patch("runner.app.warm_slot_guard.time.sleep", return_value=None)
    @patch("runner.app.warm_slot_guard.list_pending_verification_requests")
    @patch("runner.app.warm_slot_guard.subprocess.Popen")
    def test_run_repair_yields_when_verification_request_arrives(
        self,
        popen_mock,
        pending_mock,
        _sleep_mock,
    ) -> None:
        proc = Mock()
        proc.poll.return_value = None
        proc.wait.side_effect = TimeoutError("still running")
        popen_mock.return_value = proc
        pending_mock.side_effect = [{}, {"job-verify": {"job_id": "job-verify"}}]

        with runner_test_env() as (env, _root):
            exit_code = _run_repair(
                ["slot_03"],
                env=env,
                stagger_sec=4.0,
                settle_sec=8.0,
                stable_sec=20.0,
                final_settle_sec=20.0,
                attempts=2,
            )

        self.assertEqual(exit_code, 124)
        proc.terminate.assert_called_once()
        proc.kill.assert_called_once()

    def test_running_recovered_slot_promotes_stale_degraded_state(self) -> None:
        with runner_test_env(max_slots=10) as (env, _root):
            store = SlotStateStore(env.storage_dir / "slot_registry", env.node_id, "normal")
            store.save(
                SlotRuntimeRecord(
                    slot_id="slot_01",
                    runner_id=env.node_id,
                    runner_profile="normal",
                    state=SlotState.DEGRADED,
                    last_reason="verification_subprocess_timeout",
                    last_error="verification_recovery_requested",
                    metadata={
                        "warm_guard_recovery_status": "RECOVERING",
                        "warm_guard_missing_pid": 100,
                    },
                )
            )

            recovered = _mark_running_recovered_slots(
                env,
                [
                    {
                        "slot_id": "slot_01",
                        "running": True,
                        "pid": 200,
                        "active_job": False,
                        "has_binding": False,
                        "mode": "warm",
                        "slot_state": "DEGRADED",
                    }
                ],
                ["slot_01"],
                recovered_at=123.0,
            )

            record = store.load("slot_01")

        self.assertEqual(recovered, ["slot_01"])
        self.assertIsNotNone(record)
        self.assertEqual(record.state, SlotState.READY)
        self.assertEqual(record.last_reason, "warm_guard_running_slot_recovered")
        self.assertEqual(record.metadata["warm_guard_recovery_status"], "READY")

    def test_running_recovered_slot_promotes_stale_broken_state(self) -> None:
        with runner_test_env(max_slots=10) as (env, _root):
            store = SlotStateStore(env.storage_dir / "slot_registry", env.node_id, "normal")
            store.save(
                SlotRuntimeRecord(
                    slot_id="slot_04",
                    runner_id=env.node_id,
                    runner_profile="normal",
                    state=SlotState.BROKEN,
                    last_reason="warm_guard_slot_repair_failed",
                    last_error="repair_exit_code_124",
                    metadata={"warm_guard_recovery_status": "BROKEN"},
                )
            )

            recovered = _mark_running_recovered_slots(
                env,
                [
                    {
                        "slot_id": "slot_04",
                        "running": True,
                        "pid": 444,
                        "active_job": False,
                        "has_binding": False,
                        "mode": "warm",
                        "slot_state": "BROKEN",
                    }
                ],
                ["slot_04"],
                recovered_at=456.0,
            )

            record = store.load("slot_04")

        self.assertEqual(recovered, ["slot_04"])
        self.assertIsNotNone(record)
        self.assertEqual(record.state, SlotState.READY)
        self.assertEqual(record.last_reason, "warm_guard_running_slot_recovered")
        self.assertEqual(record.metadata["warm_guard_recovery_status"], "READY")

    @patch("runner.app.warm_slot_guard.subprocess.Popen")
    def test_start_launch_request_spawns_worker_inside_interactive_guard(self, popen_mock) -> None:
        popen_mock.return_value = Mock(pid=23456)
        with runner_test_env() as (env, _root):
            active_job = env.active_jobs_dir() / "acc-start.json"
            active_job.write_text(
                '{"profile_id":"acc-start","account_id":"acc-start","runtime_state":"interactive_mt5_pending"}',
                encoding="utf-8",
            )
            request = write_launch_request(
                env,
                "slot_01",
                request_type="start_bot",
                profile_id="acc-start",
                target_session_id=2,
            )

            worker_pid, worker_status, error, active_path = _start_interactive_start_worker(
                env,
                "slot_01",
                request,
            )
            updated = list((env.interactive_launch_requests_dir()).glob("slot_01.json"))[0].read_text(encoding="utf-8")

        self.assertEqual(worker_pid, 23456)
        self.assertEqual(worker_status, "started")
        self.assertEqual(error, "")
        self.assertTrue(active_path.endswith("acc-start.json"))
        cmd = popen_mock.call_args.args[0]
        self.assertEqual(cmd[:3], [__import__("sys").executable, "-m", "runner.app.worker.bootstrap"])
        self.assertIn("slot_01", cmd)
        self.assertIn("acc-start", cmd)
        kwargs = popen_mock.call_args.kwargs
        if os.name == "nt":
            self.assertEqual(kwargs["creationflags"], 0x00000010 | 0x00000200)
        self.assertIsNone(kwargs["stdout"])
        self.assertIsNone(kwargs["stderr"])
        self.assertIn('"worker_pid": 23456', updated)

    @patch("runner.app.warm_slot_guard.subprocess.Popen")
    def test_process_verification_requests_queues_worker_without_inline_mt5_block(self, popen_mock) -> None:
        popen_mock.return_value = Mock(pid=12345)
        with runner_test_env() as (env, _root):
            write_verification_request(
                env,
                "job-async",
                slot_id="slot-01",
                account_id="101",
                bundle={"login": "101", "password": "secret", "server": "Demo"},
                target_session_id=2,
            )

            processed = _process_verification_requests(
                env,
                paused=False,
                pause_reason="",
                current_session_id=2,
                target_session_id=2,
            )
            request = load_verification_request(env, "job-async")

        self.assertEqual(processed, ["job-async:queued:12345"])
        self.assertEqual(request["worker_pid"], 12345)
        self.assertEqual(request["worker_status"], "running")
        self.assertGreater(float(request["worker_deadline_at"]), time.time())

    @patch("runner.app.warm_slot_guard.subprocess.Popen")
    @patch("runner.app.warm_slot_guard._process_running", return_value=True)
    def test_process_verification_requests_does_not_start_second_worker_when_running(
        self,
        _process_running_mock,
        popen_mock,
    ) -> None:
        with runner_test_env() as (env, _root):
            write_verification_request(
                env,
                "job-running",
                slot_id="slot-01",
                account_id="101",
                bundle={"login": "101", "password": "secret", "server": "Demo"},
                target_session_id=2,
            )
            update_verification_request(
                env,
                "job-running",
                {
                    "worker_pid": 12345,
                    "worker_status": "running",
                    "worker_deadline_at": time.time() + 60.0,
                },
            )

            processed = _process_verification_requests(
                env,
                paused=False,
                pause_reason="",
                current_session_id=2,
                target_session_id=2,
            )

        self.assertEqual(processed, ["job-running:running"])
        popen_mock.assert_not_called()

    @patch("runner.app.warm_slot_guard._terminate_process")
    @patch("runner.app.warm_slot_guard._process_running", return_value=True)
    def test_process_verification_requests_deadline_times_out_running_worker(
        self,
        _process_running_mock,
        terminate_mock,
    ) -> None:
        with runner_test_env() as (env, _root):
            write_verification_request(
                env,
                "job-timeout",
                slot_id="slot-01",
                account_id="101",
                bundle={"login": "101", "password": "secret", "server": "Demo"},
                target_session_id=2,
            )
            update_verification_request(
                env,
                "job-timeout",
                {
                    "worker_pid": 12345,
                    "worker_status": "running",
                    "worker_deadline_at": time.time() - 1.0,
                },
            )

            processed = _process_verification_requests(
                env,
                paused=False,
                pause_reason="",
                current_session_id=2,
                target_session_id=2,
            )
            request = load_verification_request(env, "job-timeout")
            response = load_verification_response(env, "job-timeout")

        self.assertEqual(processed, ["job-timeout:timeout"])
        terminate_mock.assert_called_once_with(12345)
        self.assertEqual(request, {})
        self.assertTrue(response["accepted"])
        self.assertEqual(response["result"]["reason"], "interactive_verification_worker_timeout")

    @patch("runner.app.warm_slot_guard.subprocess.Popen")
    def test_process_verification_requests_rejects_session_zero_without_starting_worker(self, popen_mock) -> None:
        with runner_test_env() as (env, _root):
            write_verification_request(
                env,
                "job-session0",
                slot_id="slot-01",
                account_id="101",
                bundle={"login": "101", "password": "secret", "server": "Demo"},
                target_session_id=2,
            )

            processed = _process_verification_requests(
                env,
                paused=False,
                pause_reason="",
                current_session_id=0,
                target_session_id=2,
            )
            response = load_verification_response(env, "job-session0")

        self.assertEqual(processed, ["job-session0"])
        popen_mock.assert_not_called()
        self.assertFalse(response["accepted"])
        self.assertEqual(response["error"], "interactive_session_required:0")

    def test_guard_sleep_wakes_early_for_pending_verification_request(self) -> None:
        with runner_test_env() as (env, _root):
            write_verification_request(
                env,
                "job-wake",
                slot_id="slot-01",
                account_id="101",
                bundle={"login": "101", "password": "secret", "server": "Demo"},
                target_session_id=2,
            )

            started = time.monotonic()
            _sleep_between_guard_cycles(
                env,
                poll_sec=10.0,
                elapsed_sec=0.0,
                verification_wake_poll_sec=0.5,
            )

        self.assertLess(time.monotonic() - started, 1.0)

    def test_guard_sleep_wakes_early_for_pending_launch_request(self) -> None:
        with runner_test_env() as (env, _root):
            write_launch_request(
                env,
                "slot-01",
                request_type="start_bot",
                profile_id="101",
                command_id="cmd-wake",
                target_session_id=2,
            )

            started = time.monotonic()
            _sleep_between_guard_cycles(
                env,
                poll_sec=10.0,
                elapsed_sec=0.0,
                verification_wake_poll_sec=0.5,
            )

        self.assertLess(time.monotonic() - started, 1.0)


if __name__ == "__main__":
    unittest.main()
