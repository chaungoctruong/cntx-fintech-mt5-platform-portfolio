from __future__ import annotations

import unittest
from unittest.mock import patch

from runner.app.warm_pool_report import build_report
from tests.test_support import runner_test_env


class WarmPoolReportTests(unittest.TestCase):
    @patch("runner.app.warm_pool_report._runner_terminal_processes")
    def test_build_report_excludes_out_of_policy_terminals_from_running_count(
        self,
        runner_terminal_processes_mock,
    ) -> None:
        with runner_test_env(
            max_slots=4,
            extra_env={"MT5_INSTANCES_DIR": r"C:\hethongspider\spider-windows\engineer\slots"},
        ) as (env, _root):
            runner_terminal_processes_mock.return_value = {
                "allowed": {
                    "slot_02": {
                        "slot_id": "slot_02",
                        "pid": 2024,
                        "path": r"C:\hethongspider\spider-windows\engineer\slots\slot_02\terminal64.exe",
                        "rss_mb": 55.0,
                        "private_mb": 120.0,
                        "create_time": 100.0,
                        "uptime_sec": 60.0,
                        "session_id": 2,
                    }
                },
                "out_of_policy": [
                    {
                        "slot_id": "slot_03",
                        "pid": 3030,
                        "path": r"C:\hethongspider\spider-windows\engineer\slots\slot_03\terminal64.exe",
                        "session_id": 0,
                        "policy_reason": "session_0_forbidden",
                    },
                    {
                        "slot_id": "slot_04",
                        "pid": 4040,
                        "path": r"C:\hethongspider\spider-windows\engineer\slots\slot_04\terminal64.exe",
                        "session_id": 3,
                        "policy_reason": "session_mismatch",
                    },
                ],
                "target_session_id": 2,
            }

            payload = build_report(env, slots=4, slot_ids="slot_01,slot_02,slot_03,slot_04")

        self.assertEqual(payload["target_session_id"], 2)
        self.assertEqual(payload["running_slots"], 1)
        self.assertEqual(payload["out_of_policy_slots"], ["slot_03", "slot_04"])
        self.assertIn("slot_01", payload["missing_slots"])
        self.assertIn("slot_03", payload["missing_slots"])
        self.assertIn("slot_04", payload["missing_slots"])
        self.assertTrue(any(row["slot_id"] == "slot_02" and row["running"] for row in payload["slots"]))


if __name__ == "__main__":
    unittest.main()
