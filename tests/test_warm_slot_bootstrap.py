from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from runner.tools.warm_slot_bootstrap import (
    apply_target_slot,
    audit_slot,
    build_warm_bootstrap_base,
    choose_source_slot,
    plan_target_slot,
)


class WarmSlotBootstrapTests(unittest.TestCase):
    def _make_slot(self, root: Path, slot: str = "slot_01") -> Path:
        slot_dir = root / slot
        config = slot_dir / "Config"
        config.mkdir(parents=True)
        (slot_dir / "terminal64.exe").write_text("terminal", encoding="utf-8")
        (config / "accounts.dat").write_bytes(b"account-state")
        (config / "servers.dat").write_bytes(b"server-cache")
        (config / "config.ini").write_text("[Common]\nPassword=super-secret-demo\n", encoding="utf-8")
        (config / "common.ini").write_text("Login=0\nAutoConnect=0\n", encoding="utf-8")
        (config / "terminal.ini").write_text("[Terminal]\n", encoding="utf-8")
        (config / "terminal.lic").write_bytes(b"license")
        return slot_dir

    def test_audit_marks_warm_pattern_candidate(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._make_slot(root)

            audit = audit_slot("slot_01", slots_root=root, expected_server="DBGMarkets-Live")

            self.assertTrue(audit.warm_pattern_candidate)
            self.assertEqual(audit.config_accounts_dat, 1)
            self.assertEqual(audit.config_servers_dat, 1)

    def test_build_quarantines_accounts_dat_by_default(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source_dir = self._make_slot(root)
            audit = audit_slot("slot_01", slots_root=root, expected_server="DBGMarkets-Live")
            base_root = root / "bases"

            result = build_warm_bootstrap_base(
                audit,
                broker="DBGMarkets",
                server="DBGMarkets-Live",
                base_root=base_root,
                dry_run=False,
            )

            self.assertTrue(result.built)
            base = Path(result.base_path)
            self.assertTrue((base / "slot_template" / "_quarantine_account_state" / "Config" / "accounts.dat").exists())
            self.assertFalse((base / "slot_template" / "Config" / "accounts.dat").exists())
            manifest = json.loads((base / "WARM_SLOT_BOOTSTRAP_MANIFEST.json").read_text(encoding="utf-8"))
            self.assertFalse(manifest["accounts_dat_active_in_template"])
            self.assertFalse(manifest["contains_plaintext_secret"])
            self.assertIn("Config/config.ini", manifest["sanitized_text_secret_files"])
            self.assertNotIn(
                "super-secret-demo",
                (base / "slot_template" / "Config" / "config.ini").read_text(encoding="utf-8"),
            )
            self.assertEqual(Path(manifest["source_path"]).resolve(), source_dir.resolve())

    def test_choose_source_prefers_warm_candidate(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._make_slot(root, "slot_02")
            (root / "slot_01").mkdir()

            audits = [
                audit_slot("slot_01", slots_root=root, expected_server="DBGMarkets-Live"),
                audit_slot("slot_02", slots_root=root, expected_server="DBGMarkets-Live"),
            ]

            selected = choose_source_slot(audits)

            self.assertIsNotNone(selected)
            self.assertEqual(selected.slot_id, "slot_02")

    def test_plan_target_refuses_running_terminal(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            slot_dir = self._make_slot(root, "slot_10")
            terminal = slot_dir / "terminal64.exe"

            with patch("runner.tools.warm_slot_bootstrap._processes_for_terminal") as processes:
                processes.return_value = [type("P", (), {"pid": 123, "command_line": "", "cwd": ""})()]
                plan = plan_target_slot("slot_10", base_path="C:/base", slots_root=root)

            self.assertFalse(plan.can_apply)
            self.assertEqual(plan.reason, "target_terminal_running")
            self.assertIn(123, plan.running_pids)

    def test_apply_target_copies_base_and_writes_seed_manifest(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source_dir = self._make_slot(root, "slot_01")
            audit = audit_slot("slot_01", slots_root=root, expected_server="DBGMarkets-Live")
            result = build_warm_bootstrap_base(
                audit,
                broker="DBGMarkets",
                server="DBGMarkets-Live",
                base_root=root / "bases",
                dry_run=False,
            )
            source_dir.rename(root / "slot_01_source_copy")

            applied = apply_target_slot(
                "slot_10",
                base_path=result.base_path,
                broker="DBGMarkets",
                server="DBGMarkets-Live",
                slots_root=root,
            )

            self.assertTrue(applied.applied)
            manifest = json.loads((root / "slot_10" / "slot_manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(manifest["state"], "SEEDED")
            self.assertFalse(manifest["ipc_ready"])
            self.assertTrue(manifest["resident_worker_required"])


if __name__ == "__main__":
    unittest.main()
