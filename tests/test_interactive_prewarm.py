from __future__ import annotations

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from runner.app import interactive_prewarm


class InteractivePrewarmTests(unittest.TestCase):
    def _fake_env(self) -> SimpleNamespace:
        return SimpleNamespace(
            max_slots=15,
            mt5_instances_dir=str(Path("C:/hatang/engineer/slots")),
            templates_root=str(Path("C:/hatang/engineer/templates")),
            session_shard_slot_ids=[],
            no_parking_mode=False,
            parking_enabled=False,
            parking_login=0,
            parking_password="",
            parking_server="",
            storage_dir="",
        )

    def test_main_rejects_session_zero_before_any_launch(self) -> None:
        with (
            patch.object(interactive_prewarm, "load_env"),
            patch.object(interactive_prewarm, "ensure_required_env"),
            patch.object(interactive_prewarm, "RunnerEnv", return_value=self._fake_env()),
            patch.object(
                interactive_prewarm,
                "_default_slots_root",
                return_value=Path("C:/hatang/engineer/slots"),
            ),
            patch.object(interactive_prewarm, "_current_process_session_id", return_value=0),
            patch.object(interactive_prewarm, "_prepare_and_launch_slot") as launch_mock,
        ):
            with self.assertRaises(SystemExit) as raised:
                interactive_prewarm.main()

        self.assertEqual(str(raised.exception), "interactive_prewarm_requires_interactive_session")
        launch_mock.assert_not_called()

    def test_main_rejects_session_mismatch_before_any_launch(self) -> None:
        with (
            patch.object(interactive_prewarm, "load_env"),
            patch.object(interactive_prewarm, "ensure_required_env"),
            patch.object(interactive_prewarm, "RunnerEnv", return_value=self._fake_env()),
            patch.object(
                interactive_prewarm,
                "_default_slots_root",
                return_value=Path("C:/hatang/engineer/slots"),
            ),
            patch.object(interactive_prewarm, "_current_process_session_id", return_value=3),
            patch.object(interactive_prewarm, "_policy_target_session_id", return_value=2),
            patch.object(interactive_prewarm, "_prepare_and_launch_slot") as launch_mock,
        ):
            with self.assertRaises(SystemExit) as raised:
                interactive_prewarm.main()

        self.assertEqual(
            str(raised.exception),
            "interactive_prewarm_session_mismatch current=3 target=2",
        )
        launch_mock.assert_not_called()

    def test_prepare_and_launch_slot_escalates_to_template_sync_after_first_self_exit(self) -> None:
        with TemporaryDirectory() as tmpdir:
            slot_dir = Path(tmpdir) / "slot_01"
            templates_root = Path(tmpdir) / "templates"
            slot_dir.mkdir(parents=True, exist_ok=True)
            templates_root.mkdir(parents=True, exist_ok=True)
            (slot_dir / "terminal64.exe").write_text("binary", encoding="utf-8")

            sanitize_calls: list[dict[str, object]] = []

            def _capture_sanitize(*args, **kwargs):
                sanitize_calls.append(dict(kwargs))

            with (
                patch.object(interactive_prewarm, "kill_existing_terminal"),
                patch.object(interactive_prewarm, "_slot_has_core_runtime", return_value=True),
                patch.object(interactive_prewarm, "sanitize_slot_for_warm_prewarm", side_effect=_capture_sanitize),
                patch.object(interactive_prewarm, "prepare_files"),
                patch.object(interactive_prewarm, "_launch_terminal"),
                patch.object(interactive_prewarm, "_find_running_pid", side_effect=[None, 1234]),
                patch.object(interactive_prewarm.time, "sleep"),
            ):
                result = interactive_prewarm._prepare_and_launch_slot(
                    slot_dir,
                    templates_root,
                    stagger_sec=0.0,
                    settle_sec=0.0,
                    stable_sec=0.0,
                    max_attempts=2,
                )

        self.assertTrue(result.running)
        self.assertEqual(result.pid, 1234)
        self.assertEqual(len(sanitize_calls), 2)
        self.assertIsNone(sanitize_calls[0].get("templates_root"))
        self.assertEqual(sanitize_calls[1].get("templates_root"), str(templates_root))

    def test_prepare_and_launch_uses_path_only_idle_warm_when_parking_disabled(self) -> None:
        with TemporaryDirectory() as tmpdir:
            slot_dir = Path(tmpdir) / "slot_01"
            slot_dir.mkdir(parents=True, exist_ok=True)
            (slot_dir / "config").mkdir(parents=True, exist_ok=True)
            (slot_dir / "terminal64.exe").write_text("binary", encoding="utf-8")
            (slot_dir / "config" / "servers.dat").write_text("server-cache", encoding="utf-8")

            with (
                patch.object(interactive_prewarm, "kill_existing_terminal") as kill_mock,
                patch.object(interactive_prewarm, "sanitize_slot_for_warm_prewarm") as sanitize_mock,
                patch.object(interactive_prewarm, "prepare_files") as prepare_mock,
                patch.object(interactive_prewarm, "_launch_terminal") as launch_mock,
                patch.object(interactive_prewarm, "_find_running_pid", return_value=1234),
                patch.object(interactive_prewarm.time, "sleep"),
            ):
                result = interactive_prewarm._prepare_and_launch_slot(
                    slot_dir,
                    templates_root=None,
                    env=self._fake_env(),
                    stagger_sec=0.0,
                    settle_sec=0.0,
                    stable_sec=0.0,
                    max_attempts=1,
                )

        self.assertTrue(result.running)
        self.assertEqual(result.pid, 1234)
        self.assertEqual(result.parking_state, "path_only_idle_warm")
        self.assertEqual(result.attempt_count, 1)
        kill_mock.assert_called_once()
        sanitize_mock.assert_not_called()
        prepare_mock.assert_not_called()
        launch_mock.assert_called_once_with(slot_dir, use_start_config=False)

    def test_launch_terminal_blocks_dirty_credential_state(self) -> None:
        with TemporaryDirectory() as tmpdir:
            slot_dir = Path(tmpdir) / "slot_01"
            config_dir = slot_dir / "config"
            config_dir.mkdir(parents=True)
            (slot_dir / "terminal64.exe").write_text("binary", encoding="utf-8")
            (config_dir / "config.ini").write_text(
                "[Common]\r\nLogin=463298561\r\nPassword=\r\nServer=Exness-MT5Trial17\r\nAutoConnect=1\r\n",
                encoding="utf-16le",
            )

            with patch.object(interactive_prewarm.subprocess, "Popen") as popen_mock:
                with self.assertRaisesRegex(RuntimeError, "mt5_dirty_credential_state"):
                    interactive_prewarm._launch_terminal(slot_dir)

        popen_mock.assert_not_called()

    def test_launch_terminal_can_skip_start_config_for_manual_warm_slots(self) -> None:
        with TemporaryDirectory() as tmpdir:
            slot_dir = Path(tmpdir) / "slot_01"
            config_dir = slot_dir / "config"
            config_dir.mkdir(parents=True)
            (slot_dir / "terminal64.exe").write_text("binary", encoding="utf-8")
            (config_dir / "common.ini").write_text("[Common]\r\n", encoding="utf-16le")

            with patch.object(interactive_prewarm.subprocess, "Popen") as popen_mock:
                interactive_prewarm._launch_terminal(slot_dir, use_start_config=False)

        cmd = popen_mock.call_args.args[0]
        self.assertIn("/portable", cmd)
        self.assertIn("/nobanner", cmd)
        self.assertNotIn(r"/config:config\config.ini", cmd)

    def test_launch_terminal_blocks_stale_runtime_autologin_credentials(self) -> None:
        with TemporaryDirectory() as tmpdir:
            slot_dir = Path(tmpdir) / "slot_01"
            config_dir = slot_dir / "config"
            config_dir.mkdir(parents=True)
            (slot_dir / "terminal64.exe").write_text("binary", encoding="utf-8")
            (config_dir / "config.ini").write_text(
                "[Common]\r\nLogin=5205028\r\nPassword=secret-value\r\nServer=DBGMarkets-Live\r\nAutoConnect=1\r\n",
                encoding="utf-16le",
            )

            with patch.object(interactive_prewarm.subprocess, "Popen") as popen_mock:
                with self.assertRaisesRegex(RuntimeError, "runtime_slot_contains_autologin_credentials"):
                    interactive_prewarm._launch_terminal(slot_dir)

        popen_mock.assert_not_called()

    def test_prepare_and_launch_refuses_preserved_slot_credentials_by_default(self) -> None:
        with TemporaryDirectory() as tmpdir:
            slot_dir = Path(tmpdir) / "slot_02"
            config_dir = slot_dir / "config"
            config_dir.mkdir(parents=True, exist_ok=True)
            (slot_dir / "terminal64.exe").write_text("binary", encoding="utf-8")
            (config_dir / "config.ini").write_text(
                "[Common]\r\nLogin=415572012\r\nPassword=test-secret\r\nServer=Exness-MT5Trial14\r\n",
                encoding="utf-16le",
            )

            with (
                patch.object(interactive_prewarm, "kill_existing_terminal") as kill_mock,
                patch.object(interactive_prewarm, "prepare_files") as prepare_mock,
                patch.object(interactive_prewarm, "_launch_terminal") as launch_mock,
            ):
                result = interactive_prewarm._prepare_and_launch_slot(
                    slot_dir,
                    templates_root=None,
                    env=self._fake_env(),
                    stagger_sec=0.0,
                    settle_sec=0.0,
                    stable_sec=0.0,
                    max_attempts=1,
                )

        self.assertEqual(result.error, "preserved_slot_credentials_disabled")
        self.assertEqual(result.parking_state, "blocked_preserved_slot_credentials")
        kill_mock.assert_not_called()
        prepare_mock.assert_not_called()
        launch_mock.assert_not_called()

    def test_prepare_and_launch_preserves_existing_slot_credentials_only_with_legacy_flag(self) -> None:
        with TemporaryDirectory() as tmpdir:
            slot_dir = Path(tmpdir) / "slot_02"
            config_dir = slot_dir / "config"
            config_dir.mkdir(parents=True, exist_ok=True)
            (slot_dir / "terminal64.exe").write_text("binary", encoding="utf-8")
            (config_dir / "config.ini").write_text(
                "[Common]\r\nLogin=415572012\r\nPassword=test-secret\r\nServer=Exness-MT5Trial14\r\n",
                encoding="utf-16le",
            )

            prepare_calls: list[dict[str, object]] = []
            env = self._fake_env()
            env.allow_preserve_slot_warm_credentials = True

            def _capture_prepare(*args, **kwargs):
                prepare_calls.append(dict(kwargs))

            with (
                patch.object(interactive_prewarm, "kill_existing_terminal"),
                patch.object(interactive_prewarm, "_slot_has_core_runtime", return_value=True),
                patch.object(interactive_prewarm, "sanitize_slot_for_warm_prewarm"),
                patch.object(interactive_prewarm, "prepare_files", side_effect=_capture_prepare),
                patch.object(interactive_prewarm, "_launch_terminal"),
                patch.object(interactive_prewarm, "_find_running_pid", return_value=4321),
                patch.object(interactive_prewarm.time, "sleep"),
            ):
                result = interactive_prewarm._prepare_and_launch_slot(
                    slot_dir,
                    templates_root=None,
                    env=env,
                    stagger_sec=0.0,
                    settle_sec=0.0,
                    stable_sec=0.0,
                    max_attempts=1,
                )

        self.assertTrue(result.running)
        self.assertEqual(result.pid, 4321)
        self.assertEqual(result.parking_state, "preserved_slot_login")
        self.assertEqual(result.parking_login, "415572012")
        self.assertEqual(result.parking_server, "Exness-MT5Trial14")
        self.assertEqual(len(prepare_calls), 1)
        self.assertEqual(prepare_calls[0]["login"], 415572012)
        self.assertEqual(prepare_calls[0]["password"], "test-secret")
        self.assertEqual(prepare_calls[0]["server"], "Exness-MT5Trial14")
        self.assertIs(prepare_calls[0]["warm_parking_mode"], False)


if __name__ == "__main__":
    unittest.main()
