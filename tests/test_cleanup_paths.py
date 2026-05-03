from __future__ import annotations

import logging
import json
import importlib
import unittest
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from runner.app.worker.mt5_idle_cleanup import (
    idle_session_end_cleanup,
    sanitize_after_idle_cleanup,
    transition_terminal_to_idle_standby,
)
from runner.app.worker.bot_runner.lifecycle import _perform_soft_detach_cleanup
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

    def test_idle_session_end_cleanup_sanitizes_slot_back_to_warm_profile(self) -> None:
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
                idle_template_mode=True,
                templates_root=str(templates_root),
                mt5_warm_server="Exness-MT5Trial17",
            )
            slot_dir = str(slot_dir_path.resolve())
            terminal_path = str((slot_dir_path / "terminal64.exe").resolve())

            ok = idle_session_end_cleanup(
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
            self.assertIn("Experts=1", terminal_ini)
            self.assertIn("Enabled=1", terminal_ini)
            self.assertIn("AllowLiveTrading=1", terminal_ini)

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

    def test_transition_terminal_to_idle_standby_keeps_user_terminal_alive(self) -> None:
        cfg = SimpleNamespace(
            idle_template_mode=False,
        )
        with (
            patch("runner.app.worker.mt5_idle_cleanup.disable_algo_trading_if_enabled") as disable_mock,
            patch("runner.app.worker.mt5_idle_cleanup.idle_session_end_cleanup") as cleanup_mock,
        ):
            ok = transition_terminal_to_idle_standby(
                logging.getLogger("cleanup-test"),
                cfg,
                "C:/hatang/engineer/slots/slot_01/terminal64.exe",
                "C:/hatang/engineer/slots/slot_01",
                "profile-01",
                "slot_01",
            )

        self.assertTrue(ok)
        disable_mock.assert_called_once()
        cleanup_mock.assert_not_called()

    def test_sanitize_after_idle_cleanup_writes_warm_safe_profile(self) -> None:
        with runner_test_env() as (_env, root):
            slot_dir = root / "instances" / "slot_01"
            (slot_dir / "terminal64.exe").parent.mkdir(parents=True, exist_ok=True)
            (slot_dir / "terminal64.exe").write_text("slot-binary", encoding="utf-8")
            cfg = SimpleNamespace(
                idle_template_mode=False,
                mt5_warm_server="Exness-MT5Trial17",
            )

            sanitize_after_idle_cleanup(
                str(slot_dir),
                logging.getLogger("cleanup-test"),
                cfg,
                "profile-01",
                "slot_01",
            )

            config_ini = (slot_dir / "config" / "config.ini").read_text(encoding="utf-16le")
            terminal_ini = self._cfg_file(slot_dir, "terminal.ini").read_text(encoding="utf-16le")

        self.assertIn("Server=Exness-MT5Trial17", config_ini)
        self.assertIn("Login=0", config_ini)
        self.assertIn("AutoConnect=0", config_ini)
        self.assertNotIn("secret", config_ini)
        self.assertIn("Enabled=1", terminal_ini)
        self.assertIn("AllowLiveTrading=1", terminal_ini)

    def test_transition_terminal_to_idle_standby_cleans_user_sticky_slot_without_standby_login(self) -> None:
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
                idle_template_mode=False,
            )
            with (
                patch("runner.app.worker.mt5_idle_cleanup.disable_algo_trading_if_enabled"),
                patch("runner.app.worker.mt5_idle_cleanup.switch_to_idle_template_account") as switch_mock,
                patch("runner.app.worker.mt5_idle_cleanup.idle_session_end_cleanup") as cleanup_mock,
            ):
                ok = transition_terminal_to_idle_standby(
                    logging.getLogger("cleanup-test"),
                    cfg,
                    "C:/hatang/engineer/slots/slot_01/terminal64.exe",
                    "C:/hatang/engineer/slots/slot_01",
                    "profile-01",
                    "slot_01",
                )

        self.assertTrue(ok)
        switch_mock.assert_not_called()
        cleanup_mock.assert_not_called()

    def test_stop_bot_soft_detach_keeps_mt5_terminal_alive(self) -> None:
        with runner_test_env() as (env, root):
            profile_id = "account-user"
            slot_id = "slot_01"
            slot_dir = root / "instances" / slot_id
            terminal_path = str((slot_dir / "terminal64.exe").resolve())
            (slot_dir / "terminal64.exe").parent.mkdir(parents=True, exist_ok=True)
            (slot_dir / "terminal64.exe").write_text("slot-binary", encoding="utf-8")
            (env.detach_signals_dir() / f"{profile_id}.json").write_text(
                json.dumps(
                    {
                        "profile_id": profile_id,
                        "slot_id": slot_id,
                        "cmd_type": "stop_bot",
                        "requested_cmd_type": "stop_bot",
                    }
                ),
                encoding="utf-8",
            )

            class FakeMt5:
                shutdown_called = False

                @classmethod
                def shutdown(cls):
                    cls.shutdown_called = True

            with ExitStack() as stack:
                stack.enter_context(patch("runner.app.worker.bot_runner.lifecycle.mt5", FakeMt5))
                disable_mocks = [
                    stack.enter_context(patch("runner.app.worker.mt5_idle_cleanup.disable_algo_trading_if_enabled"))
                ]
                cleanup_mocks = [
                    stack.enter_context(patch("runner.app.worker.mt5_idle_cleanup.idle_session_end_cleanup"))
                ]
                transition_mocks = [
                    stack.enter_context(patch("runner.app.worker.mt5_idle_cleanup.transition_terminal_to_idle_standby"))
                ]
                try:
                    worker_idle_cleanup = importlib.import_module("worker.mt5_idle_cleanup")
                except Exception:
                    worker_idle_cleanup = None
                if worker_idle_cleanup is not None:
                    disable_mocks.append(
                        stack.enter_context(patch.object(worker_idle_cleanup, "disable_algo_trading_if_enabled"))
                    )
                    cleanup_mocks.append(stack.enter_context(patch.object(worker_idle_cleanup, "idle_session_end_cleanup")))
                    transition_mocks.append(
                        stack.enter_context(patch.object(worker_idle_cleanup, "transition_terminal_to_idle_standby"))
                    )
                ok = _perform_soft_detach_cleanup(
                    {"cmd_type": "start_bot", "profile_id": profile_id, "slot_id": slot_id},
                    logging.getLogger("cleanup-test"),
                    terminal_path,
                    str(slot_dir),
                    profile_id,
                    slot_id,
                )
            ack = json.loads((env.detach_ack_dir() / f"{profile_id}.json").read_text(encoding="utf-8"))

        self.assertTrue(ok)
        self.assertTrue(FakeMt5.shutdown_called)
        self.assertEqual(sum(mock.call_count for mock in disable_mocks), 1)
        self.assertEqual(sum(mock.call_count for mock in cleanup_mocks), 0)
        self.assertEqual(sum(mock.call_count for mock in transition_mocks), 0)
        self.assertFalse(ack["terminal_killed"])
        self.assertEqual(ack["slot_release_mode"], "terminal_only")


if __name__ == "__main__":
    unittest.main()
