from __future__ import annotations

import unittest
from unittest.mock import patch

from runner.app.worker.bot_runner.active_job_owner import (
    active_job_pid_matches_current_process,
    can_update_active_job_from_worker,
    preserve_launcher_pid_on_foreign_update,
)


class ActiveJobOwnerTests(unittest.TestCase):
    def test_windows_venv_launcher_child_pid_is_allowed(self) -> None:
        data = {
            "pid": 1000,
            "profile_id": "181",
            "slot_id": "slot_01",
            "runtime_owner_token": "tok",
            "runtime_generation": 7,
            "runtime_state": "prepared_waiting",
        }

        with patch("runner.app.worker.bot_runner.active_job_owner._parent_pid", return_value=1000):
            allowed, recorded_pid, foreign_owner = can_update_active_job_from_worker(
                data,
                profile_id="181",
                slot_id="slot-01",
                my_pid=2000,
                runtime_owner_token="tok",
                runtime_generation=7,
            )

        self.assertTrue(allowed)
        self.assertEqual(recorded_pid, 1000)
        self.assertTrue(foreign_owner)

    def test_token_mismatch_still_blocks_launcher_child_pid(self) -> None:
        data = {
            "pid": 1000,
            "profile_id": "181",
            "slot_id": "slot_01",
            "runtime_owner_token": "tok-a",
            "runtime_generation": 7,
        }

        with patch("runner.app.worker.bot_runner.active_job_owner._parent_pid", return_value=1000):
            allowed, _, foreign_owner = can_update_active_job_from_worker(
                data,
                profile_id="181",
                slot_id="slot_01",
                my_pid=2000,
                runtime_owner_token="tok-b",
                runtime_generation=7,
            )

        self.assertFalse(allowed)
        self.assertTrue(foreign_owner)

    def test_unrelated_pid_is_not_owner(self) -> None:
        data = {
            "pid": 1000,
            "profile_id": "181",
            "slot_id": "slot_01",
            "runtime_owner_token": "tok",
            "runtime_generation": 7,
        }

        with patch("runner.app.worker.bot_runner.active_job_owner._parent_pid", return_value=9999):
            self.assertFalse(active_job_pid_matches_current_process(data, my_pid=2000))

    def test_preserve_launcher_pid_records_real_worker_pid(self) -> None:
        data = {"pid": 1000}

        preserve_launcher_pid_on_foreign_update(
            data,
            my_pid=2000,
            recorded_pid=1000,
            foreign_owner=True,
        )

        self.assertEqual(data["pid"], 1000)
        self.assertEqual(data["launcher_pid"], 1000)
        self.assertEqual(data["runtime_worker_pid"], 2000)
        self.assertEqual(data["worker_pid"], 2000)


if __name__ == "__main__":
    unittest.main()
