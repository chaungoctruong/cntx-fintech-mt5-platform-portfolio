from __future__ import annotations

import json
import unittest
from pathlib import Path
from unittest.mock import patch

from runner.app.recycle_slots import _recycle_one, _slot_has_live_work
from tests.test_support import runner_test_env


class RecycleSlotsTests(unittest.TestCase):
    def test_live_work_detection_matches_public_slot_id(self) -> None:
        with runner_test_env() as (env, _root):
            (env.active_jobs_dir() / "acc-01.json").write_text(
                json.dumps({"slot_id": "slot-01", "pid": 1234}),
                encoding="utf-8",
            )

            blocked, reason = _slot_has_live_work(env, "slot_01")

            self.assertTrue(blocked)
            self.assertIn("active_job_present", reason)

    def test_weekly_recycle_skips_slot_with_active_job(self) -> None:
        with runner_test_env() as (env, root):
            slot_dir = root / "instances" / "slot_01"
            slot_dir.mkdir(parents=True, exist_ok=True)
            (slot_dir / "terminal64.exe").write_text("", encoding="utf-8")
            (env.active_jobs_dir() / "acc-01.json").write_text(
                json.dumps({"slot_id": "slot_01", "pid": 1234}),
                encoding="utf-8",
            )

            with patch("runner.app.recycle_slots.kill_existing_terminal") as kill_mock:
                result = _recycle_one(slot_dir, env)

            self.assertTrue(result.skipped)
            self.assertIn("active_job_present", result.skip_reason)
            kill_mock.assert_not_called()

    def test_weekly_recycle_fails_closed_for_unknown_active_job_slot(self) -> None:
        with runner_test_env() as (env, _root):
            (env.active_jobs_dir() / "acc-unknown.json").write_text(
                json.dumps({"pid": 1234}),
                encoding="utf-8",
            )

            blocked, reason = _slot_has_live_work(env, "slot_02")

            self.assertTrue(blocked)
            self.assertIn("unknown_slot", reason)


if __name__ == "__main__":
    unittest.main()
