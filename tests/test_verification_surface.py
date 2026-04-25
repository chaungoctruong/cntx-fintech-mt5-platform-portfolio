from __future__ import annotations

import unittest
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[1]


class VerificationSurfaceTests(unittest.TestCase):
    def test_verification_module_uses_public_bootstrap_contract(self) -> None:
        text = (REPO_ROOT / "runner" / "control_plane" / "verification.py").read_text(encoding="utf-8")

        self.assertIn("runner.app.shared.mt5_bootstrap_contract", text)
        self.assertNotIn("runner.app.worker.bot_runner._deps", text)
        self.assertNotIn("runner.app.worker.bot_runner.mt5_core", text)
        self.assertNotIn("runner.app.worker.mt5_surgeon", text)

    def test_service_module_uses_public_session_policy_helper(self) -> None:
        text = (REPO_ROOT / "runner" / "control_plane" / "service.py").read_text(encoding="utf-8")

        self.assertIn("policy_target_session_id", text)
        self.assertNotIn("_policy_target_session_id", text)


if __name__ == "__main__":
    unittest.main()
