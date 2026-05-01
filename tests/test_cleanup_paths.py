from __future__ import annotations

import logging
import json
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from runner.app.worker.mt5_parking import (
    no_parking_session_end_cleanup,
    sanitize_after_parking_switch,
    transition_terminal_to_parking_standby,
)
from runner.control_plane.verification import AccountVerifier
from tests.test_support import runner_test_env


class CleanupPathTests(unittest.TestCase):
    @staticmethod
    def _cfg_file(slot_dir: Path, name: str) -> Path:
        for folder in ("Config", "config"):
            candidate = slot_dir / folder / name
            if candidate.exists():
                return candidate
        return slot_dir / "Config" / name

    def test_no_parking_session_end_cleanup_sanitizes_slot_back_to_warm_profile(self) -> None:
        with runner_test_env() as (_env, root):
            templates_root = root / "templates"
            slot_dir_path = root / "instances" / "slot_01"
            (templates_root / "config").mkdir(parents=True, exist_ok=True)
            (templates_root / "terminal64.exe").write_text("template-binary", encoding="utf-8")
            (templates_root / "config" / "servers.dat").write_text("server", encoding="utf-8")
            (templates_root / "config" / "common.ini").write_text("[Common]\r\nServer=Warm-Old\r\n", encoding="utf-16le")
            (templates_root / "config" / "terminal.ini").write_text("[Experts]\r\nEnabled=1\r\n", encoding="utf-16le")

            (slot_dir_path / "Config").mkdir(parents=True, exist_ok=True)
            (slot_dir_path / "terminal64.exe").write_text("slot-binary", encoding="utf-8")
            (slot_dir_path / "Config" / "common.ini").write_text(
                "[Common]\r\nServer=Dirty-Server\r\nServices=4294967295\r\nCampaign=download\r\nSource=www.metatrader5.com\r\n",
                encoding="utf-16le",
            )
            (slot_dir_path / "Config" / "terminal.ini").write_text(
                "[Experts]\r\nEnabled=1\r\nAllowLiveTrading=1\r\n",
                encoding="utf-16le",
            )

            cfg = SimpleNamespace(
                no_parking_mode=True,
                parking_disable_algo=True,
                templates_root=str(templates_root),
                mt5_warm_server="Exness-MT5Trial17",
            )
            slot_dir = str(slot_dir_path.resolve())
            terminal_path = str((slot_dir_path / "terminal64.exe").resolve())

            ok = no_parking_session_end_cleanup(
                logging.getLogger("cleanup-test"),
                cfg,
                terminal_path,
                slot_dir,
                "profile-01",
                "slot_01",
                reason="mt5_initialize_failed",
            )

            self.assertTrue(ok)
            common_ini = self._cfg_file(slot_dir_path, "common.ini").read_text(encoding="utf-16le")
            terminal_ini = self._cfg_file(slot_dir_path, "terminal.ini").read_text(encoding="utf-16le")
            self.assertIn("Server=Exness-MT5Trial17", common_ini)
            self.assertIn("AutoConnect=0", common_ini)
            self.assertIn("Services=0", common_ini)
            self.assertIn("Campaign=", common_ini)
            self.assertIn("Source=", common_ini)
            self.assertIn("Experts=0", terminal_ini)
            self.assertIn("Enabled=0", terminal_ini)
            self.assertIn("AllowLiveTrading=0", terminal_ini)

    def test_no_parking_session_end_cleanup_preserves_always_on_terminal(self) -> None:
        with runner_test_env() as (_env, root):
            templates_root = root / "templates"
            slot_dir_path = root / "instances" / "slot_01"
            (templates_root / "config").mkdir(parents=True, exist_ok=True)
            (templates_root / "terminal64.exe").write_text("template-binary", encoding="utf-8")
            (templates_root / "config" / "servers.dat").write_text("server", encoding="utf-8")
            (slot_dir_path / "Config").mkdir(parents=True, exist_ok=True)
            (slot_dir_path / "terminal64.exe").write_text("slot-binary", encoding="utf-8")
            (slot_dir_path / "Config" / "common.ini").write_text("[Common]\r\nServer=Dirty\r\n", encoding="utf-16le")

            cfg = SimpleNamespace(
                no_parking_mode=True,
                parking_disable_algo=True,
                templates_root=str(templates_root),
                mt5_warm_server="Exness-MT5Trial17",
                always_on_slots_enabled=True,
                always_on_slot_ids=("slot_01",),
            )
            slot_dir = str(slot_dir_path.resolve())
            terminal_path = str((slot_dir_path / "terminal64.exe").resolve())

            with patch("runner.app.worker.mt5_surgeon.kill_existing_terminal") as kill_mock:
                ok = no_parking_session_end_cleanup(
                    logging.getLogger("cleanup-test"),
                    cfg,
                    terminal_path,
                    slot_dir,
                    "profile-01",
                    "slot_01",
                    reason="stop_bot",
                )

        self.assertTrue(ok)
        kill_mock.assert_not_called()

    def test_account_verifier_cleanup_slot_runtime_sanitizes_slot_back_to_warm_profile(self) -> None:
        with runner_test_env() as (env, root):
            verifier = AccountVerifier(env)
            terminal_path = str((Path(root) / "instances" / "slot_01" / "terminal64.exe").resolve())
            request_dir = env.execution_requests_dir("slot-01")
            response_dir = env.execution_responses_dir("slot-01")
            snapshot_path = env.execution_snapshots_dir() / "slot_01.json"
            snapshot_tmp = env.execution_snapshots_dir() / "slot_01.json.tmp"
            request_dir.mkdir(parents=True, exist_ok=True)
            response_dir.mkdir(parents=True, exist_ok=True)
            (request_dir / "req-1.json").write_text("{}", encoding="utf-8")
            (request_dir / "req-2.processing").write_text("{}", encoding="utf-8")
            (response_dir / "resp-1.json").write_text("{}", encoding="utf-8")
            (response_dir / "resp-2.processing").write_text("{}", encoding="utf-8")
            snapshot_path.write_text("{}", encoding="utf-8")
            snapshot_tmp.write_text("{}", encoding="utf-8")

            with (
                patch("runner.control_plane.verification.kill_existing_terminal") as kill_mock,
                patch("runner.control_plane.verification.sanitize_slot_for_warm_prewarm") as sanitize_mock,
            ):
                verifier._cleanup_slot_runtime(slot_id="slot-01", terminal_path=terminal_path)

        kill_mock.assert_called_once_with(str(Path(terminal_path).resolve().parent))
        sanitize_mock.assert_called_once_with(
            str((Path(terminal_path).resolve().parent / "terminal64.exe")),
            server=str(getattr(env, "mt5_warm_server", "") or "").strip(),
            templates_root=getattr(env, "templates_root", None),
        )
        self.assertFalse((request_dir / "req-1.json").exists())
        self.assertFalse((request_dir / "req-2.processing").exists())
        self.assertFalse((response_dir / "resp-1.json").exists())
        self.assertFalse((response_dir / "resp-2.processing").exists())
        self.assertFalse(snapshot_path.exists())
        self.assertFalse(snapshot_tmp.exists())

    def test_transition_terminal_to_parking_standby_falls_back_to_kill_cleanup_when_parking_is_unusable(self) -> None:
        cfg = SimpleNamespace(
            no_parking_mode=False,
            parking_on_soft_detach=True,
            parking_enabled=True,
            parking_login=0,
            parking_password="",
            parking_server="",
        )
        with patch("runner.app.worker.mt5_parking.no_parking_session_end_cleanup", return_value=True) as cleanup_mock:
            ok = transition_terminal_to_parking_standby(
                logging.getLogger("cleanup-test"),
                cfg,
                "C:/hethongspider/spider-windows/engineer/slots/slot_01/terminal64.exe",
                "C:/hethongspider/spider-windows/engineer/slots/slot_01",
                "profile-01",
                "slot_01",
            )

        self.assertTrue(ok)
        cleanup_mock.assert_called_once()
        self.assertEqual(cleanup_mock.call_args.kwargs["reason"], "parking_unavailable")

    def test_sanitize_after_parking_switch_writes_warm_safe_profile(self) -> None:
        with runner_test_env() as (_env, root):
            slot_dir = root / "instances" / "slot_01"
            (slot_dir / "terminal64.exe").parent.mkdir(parents=True, exist_ok=True)
            (slot_dir / "terminal64.exe").write_text("slot-binary", encoding="utf-8")
            cfg = SimpleNamespace(
                no_parking_mode=False,
                parking_login=12345,
                parking_password="secret",
                parking_server="Exness-MT5Trial17",
            )

            sanitize_after_parking_switch(
                str(slot_dir),
                logging.getLogger("cleanup-test"),
                cfg,
                "profile-01",
                "slot_01",
            )

            config_ini = (slot_dir / "config" / "config.ini").read_text(encoding="utf-16le")
            terminal_ini = self._cfg_file(slot_dir, "terminal.ini").read_text(encoding="utf-16le")

        self.assertIn("Server=Exness-MT5Trial17", config_ini)
        self.assertIn("AutoConnect=1", config_ini)
        self.assertIn("Enabled=0", terminal_ini)
        self.assertIn("AllowLiveTrading=0", terminal_ini)

    def test_transition_terminal_to_parking_standby_skips_user_sticky_slot(self) -> None:
        with runner_test_env() as (env, _root):
            (env.storage_dir / "slot_registry").mkdir(parents=True, exist_ok=True)
            (env.storage_dir / "slot_registry" / "slot_01.json").write_text(
                json.dumps(
                    {
                        "slot_id": "slot_01",
                        "runner_id": env.node_id,
                        "runner_profile": "normal",
                        "state": "READY",
                        "sticky_account_id": "account-user",
                        "binding": None,
                        "metadata": {},
                    }
                ),
                encoding="utf-8",
            )
            cfg = SimpleNamespace(
                storage_dir=env.storage_dir,
                no_parking_mode=False,
                parking_on_soft_detach=True,
                parking_enabled=True,
                parking_login=415572012,
                parking_password="secret",
                parking_server="Exness-MT5Trial14",
                parking_allow_trading=False,
                parking_disable_algo=True,
            )
            with (
                patch("runner.app.worker.mt5_parking.disable_algo_trading_if_enabled"),
                patch("runner.app.worker.mt5_parking.switch_to_parking_account") as switch_mock,
                patch("runner.app.worker.mt5_parking.no_parking_session_end_cleanup") as cleanup_mock,
            ):
                ok = transition_terminal_to_parking_standby(
                    logging.getLogger("cleanup-test"),
                    cfg,
                    "C:/hethongspider/spider-windows/engineer/slots/slot_01/terminal64.exe",
                    "C:/hethongspider/spider-windows/engineer/slots/slot_01",
                    "profile-01",
                    "slot_01",
                )

        self.assertTrue(ok)
        switch_mock.assert_not_called()
        cleanup_mock.assert_not_called()


if __name__ == "__main__":
    unittest.main()
