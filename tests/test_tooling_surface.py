from __future__ import annotations

import unittest
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[1]
RUNNER_ROOT = REPO_ROOT / "runner"
DOCS_ROOT = REPO_ROOT / "docs"
ARCHIVED_LEGACY_RUNNER_ROOT = REPO_ROOT / "archive" / "legacy_runner_20260425" / "runner"


class ToolingSurfaceTests(unittest.TestCase):
    def _read(self, path: Path) -> str:
        return path.read_text(encoding="utf-8")

    def test_runtime_app_shims_are_removed(self) -> None:
        # The runner/app/<name>.py compatibility shims were removed on 2026-04-25
        # (cleanup commit 4). The canonical operator entrypoints live under
        # runner/tools/<name>.py exclusively.
        removed = (
            "register_runner.py",
            "seed_slots.py",
            "stress_watch.py",
            "verification_probe.py",
            "verification_stress.py",
            "sandbox_recovery_flow.py",
        )
        for filename in removed:
            self.assertFalse(
                (RUNNER_ROOT / "app" / filename).exists(),
                msg=f"runner/app/{filename} should no longer exist; use runner/tools/{filename}",
            )

    def test_manual_tools_live_under_runner_tools(self) -> None:
        expected = (
            "04_CAP_NHAT_CODE_KHONG_RESTART.bat",
            "bootstrap_node.py",
            "register_runner.py",
            "seed_slots.py",
            "stress_watch.py",
            "verification_probe.py",
            "verification_stress.py",
            "sandbox_recovery_flow.py",
        )
        for filename in expected:
            self.assertTrue((RUNNER_ROOT / "tools" / filename).is_file(), msg=filename)

    def test_runner_tools_readme_matches_current_manual_surface(self) -> None:
        readme = self._read(RUNNER_ROOT / "tools" / "README.md")

        self.assertIn("04_CAP_NHAT_CODE_KHONG_RESTART.bat", readme)
        self.assertIn("bootstrap_node.py", readme)
        self.assertIn("register_runner.py", readme)
        self.assertIn("seed_slots.py", readme)
        self.assertIn("stress_watch.py", readme)
        self.assertIn("verification_probe.py", readme)
        self.assertIn("verification_stress.py", readme)
        self.assertIn("sandbox_recovery_flow.py", readme)
        self.assertIn("Mutating/manual-maintenance tools", readme)
        self.assertIn("archive/legacy_runner_20260425", readme)

    def test_sandbox_recovery_doc_points_to_runner_tools(self) -> None:
        doc = self._read(DOCS_ROOT / "MT5_AUTO_RECOVERY_SANDBOX.md")

        self.assertIn(r"runner\tools\sandbox_recovery_flow.py", doc)
        self.assertNotIn(r"runner\app\sandbox_recovery_flow.py", doc)

    def test_legacy_docs_mark_compatibility_surface(self) -> None:
        legacy = self._read(ARCHIVED_LEGACY_RUNNER_ROOT / "LEGACY_ENTRYPOINTS.md")
        legacy_dir = self._read(ARCHIVED_LEGACY_RUNNER_ROOT / "legacy" / "README.md")
        normalized_legacy = " ".join(legacy.split())
        normalized_legacy_dir = " ".join(legacy_dir.split())

        self.assertIn("START_CLUSTER_WATCHDOG.bat", legacy)
        self.assertIn("legacy/*", legacy)
        self.assertIn("should not be treated as the product startup surface", normalized_legacy)
        self.assertIn("START_CLUSTER_WATCHDOG.bat", legacy_dir)
        self.assertIn("not part of the product startup surface", normalized_legacy_dir)

    def test_session_shards_doc_is_operator_runbook_not_primary_startup_surface(self) -> None:
        doc = self._read(RUNNER_ROOT / "SESSION_SHARDS_PRODUCT_SETUP.md")
        normalized = " ".join(doc.split())

        self.assertIn("Session Shards Operator Runbook", doc)
        self.assertIn("not the canonical product startup surface", normalized)


if __name__ == "__main__":
    unittest.main()
