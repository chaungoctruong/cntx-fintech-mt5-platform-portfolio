from __future__ import annotations

import unittest

from runner.tools.sandbox_recovery_flow import _is_active_healthy, _match_identity


class SandboxRecoveryFlowTests(unittest.TestCase):
    def test_match_identity_accepts_expected_account_and_deployment(self) -> None:
        snapshot = {
            "record": {
                "binding": {
                    "account_id": "101",
                    "deployment_id": "9001",
                }
            },
            "active_job": {
                "account_id": "101",
                "deployment_id": "9001",
            },
        }

        ok, reasons = _match_identity(snapshot, account_id="101", deployment_id="9001")

        self.assertTrue(ok)
        self.assertEqual(reasons, [])

    def test_is_active_healthy_requires_active_job_and_healthy_liveness(self) -> None:
        snapshot = {
            "record": {
                "state": "ACTIVE",
                "binding": {
                    "account_id": "101",
                    "deployment_id": "9001",
                },
            },
            "active_job": {
                "account_id": "101",
                "deployment_id": "9001",
                "runtime_state": "running",
            },
            "liveness": {
                "state": "healthy",
                "reason": "mt5_terminal_healthy",
            },
        }

        ok, reasons = _is_active_healthy(snapshot, account_id="101", deployment_id="9001")

        self.assertTrue(ok)
        self.assertEqual(reasons, [])

    def test_is_active_healthy_rejects_identity_mismatch(self) -> None:
        snapshot = {
            "record": {
                "state": "ACTIVE",
                "binding": {
                    "account_id": "101",
                    "deployment_id": "9002",
                },
            },
            "active_job": {
                "account_id": "101",
                "deployment_id": "9002",
            },
            "liveness": {
                "state": "healthy",
            },
        }

        ok, reasons = _is_active_healthy(snapshot, account_id="101", deployment_id="9001")

        self.assertFalse(ok)
        self.assertIn("deployment_id_mismatch", reasons)


if __name__ == "__main__":
    unittest.main()
