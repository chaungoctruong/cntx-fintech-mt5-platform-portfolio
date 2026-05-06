from __future__ import annotations

import json
import unittest
from contextlib import redirect_stdout
from io import StringIO

from runner._version import reset_cache_for_tests, runner_version_info
from runner.models.slot_contract import slot_contract_id, slot_storage_id
from runner.scale_vps_bridge import evaluate_scale_vps
from runner.tools.print_version import main as print_version_main


class RunnerCiSmokeTests(unittest.TestCase):
    def tearDown(self) -> None:
        reset_cache_for_tests()

    def test_slot_id_normalization(self) -> None:
        self.assertEqual(slot_storage_id("slot-7"), "slot_07")
        self.assertEqual(slot_contract_id("slot_7"), "slot-07")

    def test_scale_vps_fallback_without_external_policy(self) -> None:
        decision = evaluate_scale_vps(
            records=[],
            runner_id="ci-runner",
            max_slots=15,
            soft_redirect_at=13,
            hard_limit=15,
        )

        self.assertEqual(decision["runner_id"], "ci-runner")
        self.assertEqual(decision["active_users"], 0)
        self.assertTrue(decision["accepting_new_accounts"])
        self.assertEqual(decision["available_soft_slots"], 13)
        self.assertEqual(decision["available_hard_slots"], 15)

    def test_version_info_is_json_serializable(self) -> None:
        payload = runner_version_info()
        encoded = json.dumps(payload, sort_keys=True)
        self.assertIn("runner_version", encoded)
        self.assertIn("runner_git_sha", encoded)
        self.assertIn("runner_build_time", encoded)

    def test_print_version_cli(self) -> None:
        out = StringIO()
        with redirect_stdout(out):
            self.assertEqual(print_version_main(["--pretty"]), 0)
        self.assertIn("Windows runner build identity", out.getvalue())


if __name__ == "__main__":
    unittest.main()
