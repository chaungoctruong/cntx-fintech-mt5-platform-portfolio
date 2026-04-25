from __future__ import annotations

import unittest

from runner.tools.verification_stress import _parse_pairs, _probe_succeeded


class VerificationStressTests(unittest.TestCase):
    def test_parse_pairs_rejects_parallel_reuse_of_same_slot(self) -> None:
        with self.assertRaisesRegex(ValueError, "duplicate_slot_id:slot-03"):
            _parse_pairs("101:slot-03,102:slot-03")

    def test_probe_succeeded_requires_verified_result_and_callback_when_requested(self) -> None:
        ok_item = {
            "returncode": 0,
            "stdout_json": {
                "result": {"verified": True},
                "callback_response": {"ok": True},
            },
        }
        failed_item = {
            "returncode": 0,
            "stdout_json": {
                "result": {"verified": True},
                "callback_response": {"ok": False},
            },
        }

        self.assertTrue(_probe_succeeded(ok_item, require_callback=True))
        self.assertFalse(_probe_succeeded(failed_item, require_callback=True))
        self.assertTrue(_probe_succeeded({"returncode": 0, "stdout_json": {"result": {"verified": True}}}, require_callback=False))


if __name__ == "__main__":
    unittest.main()
