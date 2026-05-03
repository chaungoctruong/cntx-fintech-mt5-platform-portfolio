from __future__ import annotations

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from runner.app.shared.mt5_credential_state import (
    MT5_CREDENTIAL_CLEAN,
    MT5_CREDENTIAL_DIRTY_CACHED_ACCOUNT_STATE,
    MT5_CREDENTIAL_DIRTY_LOGIN_WITHOUT_PASSWORD,
    MT5_CREDENTIAL_DIRTY_RUNTIME_AUTOLOGIN_CREDENTIALS,
    MT5_CREDENTIAL_NEEDS_REVIEW,
    detect_dirty_mt5_credential_state,
)


class MT5CredentialStateTests(unittest.TestCase):
    def test_dirty_login_without_password(self) -> None:
        with TemporaryDirectory() as tmpdir:
            slot_dir = Path(tmpdir) / "slot_01"
            config_dir = slot_dir / "config"
            config_dir.mkdir(parents=True)
            config_path = config_dir / "common.ini"
            config_path.write_text(
                "[Common]\r\nLogin=463298561\r\nPassword=\r\nServer=Exness-MT5Trial17\r\nAutoConnect=1\r\n",
                encoding="utf-16le",
            )

            state = detect_dirty_mt5_credential_state(config_path)

        self.assertEqual(state.status, MT5_CREDENTIAL_DIRTY_LOGIN_WITHOUT_PASSWORD)
        self.assertEqual(state.reason, "login_server_without_password_autoconnect")
        self.assertTrue(state.server_present)
        self.assertFalse(state.password_present)
        self.assertTrue(state.autoconnect_enabled)
        self.assertNotEqual(state.login_masked, "463298561")

    def test_login_zero_is_clean_for_modal_guard(self) -> None:
        with TemporaryDirectory() as tmpdir:
            slot_dir = Path(tmpdir) / "slot_01"
            config_dir = slot_dir / "config"
            config_dir.mkdir(parents=True)
            config_path = config_dir / "common.ini"
            config_path.write_text(
                "[Common]\r\nLogin=0\r\nPassword=\r\nServer=Exness-MT5Trial17\r\nAutoConnect=0\r\n",
                encoding="utf-16le",
            )

            state = detect_dirty_mt5_credential_state(slot_dir)

        self.assertEqual(state.status, MT5_CREDENTIAL_CLEAN)
        self.assertFalse(state.is_dirty)

    def test_runtime_slot_autologin_credentials_are_dirty_without_secret_dump(self) -> None:
        with TemporaryDirectory() as tmpdir:
            slot_dir = Path(tmpdir) / "slot_01"
            config_dir = slot_dir / "config"
            config_dir.mkdir(parents=True)
            config_path = config_dir / "config.ini"
            config_path.write_text(
                "[Common]\r\nLogin=5205028\r\nPassword=secret-value\r\nServer=DBGMarkets-Live\r\nAutoConnect=1\r\n",
                encoding="utf-16le",
            )

            state = detect_dirty_mt5_credential_state(config_path)

        self.assertEqual(state.status, MT5_CREDENTIAL_DIRTY_RUNTIME_AUTOLOGIN_CREDENTIALS)
        self.assertEqual(state.reason, "runtime_slot_contains_autologin_credentials")
        self.assertTrue(state.password_present)
        self.assertNotEqual(state.login_masked, "5205028")

    def test_verification_context_allows_hydrated_password_config(self) -> None:
        with TemporaryDirectory() as tmpdir:
            template_dir = Path(tmpdir) / "verify-dbgmarkets-01"
            config_dir = template_dir / "config"
            config_dir.mkdir(parents=True)
            config_path = config_dir / "config.ini"
            config_path.write_text(
                "[Common]\r\nLogin=5205028\r\nPassword=secret-value\r\nServer=DBGMarkets-Live\r\nAutoConnect=1\r\n",
                encoding="utf-16le",
            )

            state = detect_dirty_mt5_credential_state(config_path, runtime_slot=False)

        self.assertEqual(state.status, MT5_CREDENTIAL_CLEAN)
        self.assertFalse(state.is_dirty)

    def test_verification_context_still_blocks_password_empty_autologin(self) -> None:
        with TemporaryDirectory() as tmpdir:
            template_dir = Path(tmpdir) / "verify-dbgmarkets-01"
            config_dir = template_dir / "config"
            config_dir.mkdir(parents=True)
            config_path = config_dir / "config.ini"
            config_path.write_text(
                "[Common]\r\nLogin=5205028\r\nPassword=\r\nServer=DBGMarkets-Live\r\nAutoConnect=1\r\n",
                encoding="utf-16le",
            )

            state = detect_dirty_mt5_credential_state(config_path, runtime_slot=False)

        self.assertEqual(state.status, MT5_CREDENTIAL_DIRTY_LOGIN_WITHOUT_PASSWORD)
        self.assertTrue(state.is_dirty)

    def test_accounts_dat_in_clean_template_needs_review_not_secret_dump(self) -> None:
        with TemporaryDirectory() as tmpdir:
            template_dir = Path(tmpdir) / "template"
            config_dir = template_dir / "config"
            config_dir.mkdir(parents=True)
            (config_dir / "common.ini").write_text(
                "[Common]\r\nLogin=0\r\nPassword=\r\nServer=Exness-MT5Trial17\r\nAutoConnect=0\r\n",
                encoding="utf-16le",
            )
            (config_dir / "accounts.dat").write_bytes(b"cached-account-state")

            state = detect_dirty_mt5_credential_state(template_dir, clean_template=True)

        self.assertEqual(state.status, MT5_CREDENTIAL_NEEDS_REVIEW)
        self.assertEqual(state.reason, "clean_template_contains_accounts_dat")
        self.assertEqual(state.accounts_dat_count, 1)

    def test_clean_template_with_password_state_is_dirty_without_printing_password(self) -> None:
        with TemporaryDirectory() as tmpdir:
            template_dir = Path(tmpdir) / "template"
            config_dir = template_dir / "config"
            config_dir.mkdir(parents=True)
            (config_dir / "common.ini").write_text(
                "[Common]\r\nLogin=0\r\nPassword=very-secret\r\nServer=Exness-MT5Trial17\r\nAutoConnect=0\r\n",
                encoding="utf-16le",
            )

            state = detect_dirty_mt5_credential_state(template_dir, clean_template=True)

        self.assertEqual(state.status, MT5_CREDENTIAL_DIRTY_CACHED_ACCOUNT_STATE)
        self.assertEqual(state.reason, "clean_template_contains_password_state")
        self.assertTrue(state.password_present)


if __name__ == "__main__":
    unittest.main()
