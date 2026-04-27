from __future__ import annotations

import unittest
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[1]
RUNNER_ROOT = REPO_ROOT / "runner"
ARCHIVED_LEGACY_RUNNER_ROOT = REPO_ROOT / "archive" / "legacy_runner_20260425" / "runner"


class StartupContractsTests(unittest.TestCase):
    def _read_runner_script(self, name: str) -> str:
        return (RUNNER_ROOT / name).read_text(encoding="utf-8")

    def test_install_cluster_watchdog_nssm_points_only_to_watchdog_cluster_mode(self) -> None:
        script = self._read_runner_script("install_cluster_watchdog_nssm.ps1").lower()

        self.assertIn("watchdog.py", script)
        self.assertIn("--mode", script)
        self.assertIn("cluster", script)
        self.assertNotIn("open_15_slots_interactive.ps1", script)
        self.assertNotIn("warm_guard_15_slots.ps1", script)
        self.assertNotIn("terminal64.exe", script)

    def test_prewarm_and_warm_guard_tasks_are_interactive_only(self) -> None:
        prewarm = self._read_runner_script("support_install_prewarm_task.ps1")
        warm_guard = self._read_runner_script("support_install_warm_guard_task.ps1")
        warm_guard_launcher = self._read_runner_script("LAUNCH_WARM_GUARD_15_SLOTS.ps1")
        warm_guard_runtime = self._read_runner_script("WARM_GUARD_15_SLOTS.ps1")

        self.assertIn("-LogonType Interactive", prewarm)
        self.assertIn("-LogonType Interactive", warm_guard)
        self.assertIn("LAUNCH_WARM_GUARD_15_SLOTS.ps1", warm_guard)
        self.assertNotIn("terminal64.exe", warm_guard)
        self.assertIn("Current session", warm_guard_launcher)
        self.assertIn("SessionId -eq", warm_guard_launcher)
        self.assertNotIn("-RedirectStandardOutput", warm_guard_launcher)
        self.assertNotIn("-RedirectStandardError", warm_guard_launcher)
        self.assertIn("warm_guard_live.log", warm_guard_runtime)
        self.assertIn("warm_guard_live.python.log", warm_guard_runtime)
        self.assertIn("*>> $guardPythonLogPath", warm_guard_runtime)
        self.assertIn("MT5_WARM_SEED_ACCOUNT_ENABLED", warm_guard_runtime)
        self.assertIn("MT5_DEMO_TEMPLATE_LOGIN_MODE", warm_guard_runtime)
        self.assertIn("MT5_WARM_REJECT_NETTING_ACCOUNT", warm_guard_runtime)

    def test_watchdog_defaults_to_cluster_mode(self) -> None:
        watchdog = self._read_runner_script("watchdog.py")

        self.assertIn('default="cluster"', watchdog)

    def test_legacy_root_wrappers_are_archived_not_runtime_surface(self) -> None:
        archived = (
            "01_BAT_CHINH_BAM_FILE_NAY.bat",
            "02_CHI_DUNG_KHI_FIX_GATEWAY.bat",
            "03_CHI_DUNG_KHI_FIX_ORCHESTRATOR.bat",
            "04_CAP_NHAT_CODE_KHONG_RESTART.bat",
            "support_install_orchestrator_task.ps1",
            "OPEN_15_SLOTS_INTERACTIVE.bat",
            "WEEKLY_RECYCLE_15_SLOTS.bat",
        )
        for name in archived:
            self.assertFalse((RUNNER_ROOT / name).exists(), msg=name)
            self.assertTrue((ARCHIVED_LEGACY_RUNNER_ROOT / name).is_file(), msg=name)


if __name__ == "__main__":
    unittest.main()
