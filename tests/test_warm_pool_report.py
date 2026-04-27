from __future__ import annotations

import json
import os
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

    @patch("runner.app.warm_pool_report._runner_terminal_processes")
    def test_stale_fatal_active_job_does_not_block_warm_slot_repair(self, runner_terminal_processes_mock) -> None:
        with runner_test_env(max_slots=1) as (env, _root):
            runner_terminal_processes_mock.return_value = {
                "allowed": {},
                "out_of_policy": [],
                "target_session_id": 2,
            }
            (env.active_jobs_dir() / "47.json").write_text(
                json.dumps(
                    {
                        "profile_id": "47",
                        "account_id": "47",
                        "deployment_id": "21",
                        "slot_id": "slot_01",
                        "pid": 0,
                        "interactive_worker_pid": 0,
                        "runtime_state": "fatal_login_error",
                    }
                ),
                encoding="utf-8",
            )

            payload = build_report(env, slots=1, slot_ids="slot_01")

        row = payload["slots"][0]
        self.assertFalse(row["running"])
        self.assertFalse(row["active_job"])
        self.assertTrue(row["active_job_present"])
        self.assertTrue(row["active_job_stale"])
        self.assertEqual(row["active_job_runtime_state"], "fatal_login_error")
        self.assertEqual(row["mode"], "warm")
        self.assertEqual(row["account_id"], "")
        self.assertIn("slot_01", payload["missing_slots"])

    @patch("runner.app.warm_pool_report._runner_terminal_processes")
    def test_live_active_job_still_marks_slot_active(self, runner_terminal_processes_mock) -> None:
        with runner_test_env(max_slots=1) as (env, _root):
            runner_terminal_processes_mock.return_value = {
                "allowed": {},
                "out_of_policy": [],
                "target_session_id": 2,
            }
            (env.active_jobs_dir() / "47.json").write_text(
                json.dumps(
                    {
                        "profile_id": "47",
                        "account_id": "47",
                        "deployment_id": "21",
                        "slot_id": "slot_01",
                        "pid": os.getpid(),
                        "runtime_state": "running",
                    }
                ),
                encoding="utf-8",
            )

            payload = build_report(env, slots=1, slot_ids="slot_01")

        row = payload["slots"][0]
        self.assertTrue(row["active_job"])
        self.assertTrue(row["active_job_present"])
        self.assertFalse(row["active_job_stale"])
        self.assertEqual(row["mode"], "active")
        self.assertEqual(row["account_id"], "47")

    @patch("runner.app.warm_pool_report._blocking_ui_for_pid")
    @patch("runner.app.warm_pool_report._runner_terminal_processes")
    def test_account_wizard_terminal_is_reported_missing_for_repair(
        self,
        runner_terminal_processes_mock,
        blocking_ui_for_pid_mock,
    ) -> None:
        with runner_test_env(max_slots=1) as (env, _root):
            runner_terminal_processes_mock.return_value = {
                "allowed": {
                    "slot_01": {
                        "slot_id": "slot_01",
                        "pid": 2024,
                        "path": r"C:\hethongspider\spider-windows\engineer\slots\slot_01\terminal64.exe",
                        "rss_mb": 55.0,
                        "private_mb": 120.0,
                        "create_time": 100.0,
                        "uptime_sec": 60.0,
                        "session_id": 2,
                    }
                },
                "out_of_policy": [],
                "target_session_id": 2,
            }
            blocking_ui_for_pid_mock.return_value = {
                "blocked": True,
                "reason": "mt5_account_wizard_open",
                "title": "Open an Account",
                "titles": ["MetaTrader 5 EXNESS", "Open an Account"],
            }

            payload = build_report(env, slots=1, slot_ids="slot_01")

        row = payload["slots"][0]
        self.assertFalse(row["running"])
        self.assertTrue(row["terminal_process_running"])
        self.assertTrue(row["ui_blocked"])
        self.assertEqual(row["ui_block_reason"], "mt5_account_wizard_open")
        self.assertEqual(row["ui_dialog_title"], "Open an Account")
        self.assertIn("slot_01", payload["missing_slots"])

    @patch("runner.app.warm_pool_report._blocking_ui_for_pid")
    @patch("runner.app.warm_pool_report._runner_terminal_processes")
    def test_netting_seed_terminal_is_reported_missing_for_repair(
        self,
        runner_terminal_processes_mock,
        blocking_ui_for_pid_mock,
    ) -> None:
        with runner_test_env(max_slots=1) as (env, _root):
            runner_terminal_processes_mock.return_value = {
                "allowed": {
                    "slot_01": {
                        "slot_id": "slot_01",
                        "pid": 2024,
                        "path": r"C:\hethongspider\spider-windows\engineer\slots\slot_01\terminal64.exe",
                        "rss_mb": 55.0,
                        "private_mb": 120.0,
                        "create_time": 100.0,
                        "uptime_sec": 60.0,
                        "session_id": 2,
                    }
                },
                "out_of_policy": [],
                "target_session_id": 2,
            }
            blocking_ui_for_pid_mock.return_value = {
                "blocked": False,
                "reason": "",
                "title": "",
                "titles": ["MetaTrader 5 EXNESS - Netting - XAUUSD,H1"],
            }

            payload = build_report(env, slots=1, slot_ids="slot_01")

        row = payload["slots"][0]
        self.assertFalse(row["running"])
        self.assertTrue(row["terminal_process_running"])
        self.assertFalse(row["ui_blocked"])
        self.assertTrue(row["account_mode_blocked"])
        self.assertEqual(row["account_mode_reason"], "mt5_warm_seed_account_netting")
        self.assertEqual(row["terminal_window_title"], "MetaTrader 5 EXNESS - Netting - XAUUSD,H1")
        self.assertIn("slot_01", payload["missing_slots"])


if __name__ == "__main__":
    unittest.main()
