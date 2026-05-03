from __future__ import annotations

import unittest

from runner.app.interactive_mt5_handoff import (
    clear_launch_request,
    clear_launch_response,
    interactive_ready_slots,
    list_pending_requests,
    load_launch_response,
    write_launch_request,
    write_launch_response,
)
from tests.test_support import runner_test_env


class InteractiveMT5HandoffTests(unittest.TestCase):
    def test_launch_request_roundtrip_uses_slot_storage_ids(self) -> None:
        with runner_test_env() as (env, _root):
            payload = write_launch_request(
                env,
                "slot-3",
                profile_id="acc-01",
                command_id="cmd-01",
                reason="start_bot",
                source="job_watcher",
            )

            pending = list_pending_requests(env)

        self.assertEqual(payload["slot_id"], "slot_03")
        self.assertIn("slot_03", pending)
        self.assertEqual(pending["slot_03"]["profile_id"], "acc-01")

    def test_ready_slots_only_include_accepted_ready_responses(self) -> None:
        with runner_test_env() as (env, _root):
            write_launch_response(env, "slot_01", accepted=True, ready=True)
            write_launch_response(env, "slot_02", accepted=True, ready=False, error="still_missing")
            write_launch_response(env, "slot_03", accepted=False, ready=False, error="paused")

            ready = interactive_ready_slots(env)
            slot_02 = load_launch_response(env, "slot_02")

        self.assertEqual(ready, ["slot_01"])
        self.assertEqual(slot_02["error"], "still_missing")

    def test_clear_launch_request_removes_pending_file(self) -> None:
        with runner_test_env() as (env, _root):
            write_launch_request(env, "slot_05", profile_id="acc-05")
            self.assertIn("slot_05", list_pending_requests(env))

            clear_launch_request(env, "slot_05")

            self.assertNotIn("slot_05", list_pending_requests(env))

    def test_clear_launch_response_removes_ready_file(self) -> None:
        with runner_test_env() as (env, _root):
            write_launch_response(env, "slot_06", accepted=True, ready=True)
            self.assertIn("slot_06", interactive_ready_slots(env))

            clear_launch_response(env, "slot_06")

            self.assertNotIn("slot_06", interactive_ready_slots(env))

    def test_new_launch_request_clears_stale_ready_response(self) -> None:
        with runner_test_env() as (env, _root):
            write_launch_response(env, "slot_01", accepted=True, ready=True, worker_pid=1234)
            self.assertTrue(load_launch_response(env, "slot_01"))

            write_launch_request(
                env,
                "slot_01",
                profile_id="acc-01",
                command_id="cmd-new",
                trace_id="trace-new",
            )

            self.assertEqual(load_launch_response(env, "slot_01"), {})


if __name__ == "__main__":
    unittest.main()
