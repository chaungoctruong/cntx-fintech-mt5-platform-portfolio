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

    def test_prepare_and_launch_slot_uses_template_server_when_env_is_blank(self) -> None:
        with TemporaryDirectory() as tmpdir:
            slot_dir = Path(tmpdir) / "slot_01"
            templates_root = Path(tmpdir) / "templates"
            slot_dir.mkdir(parents=True, exist_ok=True)
            (templates_root / "config").mkdir(parents=True, exist_ok=True)
            (slot_dir / "terminal64.exe").write_text("binary", encoding="utf-8")
            (templates_root / "config" / "config.ini").write_text(
                "[Common]\r\nServer=Exness-MT5Trial14\r\n",
                encoding="utf-16le",
            )

            sanitize_calls: list[dict[str, object]] = []
            prepare_calls: list[dict[str, object]] = []

            def _capture_sanitize(*args, **kwargs):
                sanitize_calls.append(dict(kwargs))

            def _capture_prepare(*args, **kwargs):
                prepare_calls.append(dict(kwargs))

            with (
                patch.dict(interactive_prewarm.os.environ, {"MT5_WARM_SERVER": ""}, clear=False),
                patch.object(interactive_prewarm, "kill_existing_terminal"),
                patch.object(interactive_prewarm, "_slot_has_core_runtime", return_value=True),
                patch.object(interactive_prewarm, "sanitize_slot_for_warm_prewarm", side_effect=_capture_sanitize),
                patch.object(interactive_prewarm, "prepare_files", side_effect=_capture_prepare),
                patch.object(interactive_prewarm, "_launch_terminal"),
                patch.object(interactive_prewarm, "_find_running_pid", return_value=1234),
                patch.object(interactive_prewarm.time, "sleep"),
            ):
                result = interactive_prewarm._prepare_and_launch_slot(
                    slot_dir,
                    templates_root,
                    env=SimpleNamespace(mt5_warm_server=""),
                    stagger_sec=0.0,
                    settle_sec=0.0,
                    stable_sec=0.0,
                    max_attempts=1,
                )

        self.assertTrue(result.running)
        self.assertEqual(sanitize_calls[0].get("server"), "Exness-MT5Trial14")
        self.assertEqual(prepare_calls[0].get("server"), "Exness-MT5Trial14")

    def test_prepare_and_launch_slot_can_preserve_demo_template_login_when_enabled(self) -> None:
        with TemporaryDirectory() as tmpdir:
            slot_dir = Path(tmpdir) / "slot_01"
            templates_root = Path(tmpdir) / "templates"
            slot_dir.mkdir(parents=True, exist_ok=True)
            (templates_root / "config").mkdir(parents=True, exist_ok=True)
            (slot_dir / "terminal64.exe").write_text("binary", encoding="utf-8")
            (templates_root / "config" / "config.ini").write_text(
                "[Common]\r\nLogin=415572012\r\nPassword=demo-secret\r\nServer=Exness-MT5Trial14\r\n",
                encoding="utf-16le",
            )

            prepare_calls: list[dict[str, object]] = []

            def _capture_prepare(*args, **kwargs):
                prepare_calls.append(dict(kwargs))

            with (
                patch.dict(
                    interactive_prewarm.os.environ,
                    {"MT5_DEMO_TEMPLATE_LOGIN_MODE": "1", "CONFIG_INI_EXPERTS_ENABLE": "1"},
                    clear=False,
                ),
                patch.object(interactive_prewarm, "kill_existing_terminal"),
                patch.object(interactive_prewarm, "_slot_has_core_runtime", return_value=True),
                patch.object(interactive_prewarm, "sanitize_slot_for_warm_prewarm"),
                patch.object(interactive_prewarm, "prepare_files", side_effect=_capture_prepare),
                patch.object(interactive_prewarm, "_launch_terminal"),
                patch.object(interactive_prewarm, "_find_running_pid", return_value=1234),
                patch.object(interactive_prewarm.time, "sleep"),
            ):
                result = interactive_prewarm._prepare_and_launch_slot(
                    slot_dir,
                    templates_root,
                    env=SimpleNamespace(mt5_warm_server=""),
                    stagger_sec=0.0,
                    settle_sec=0.0,
                    stable_sec=0.0,
                    max_attempts=1,
                )

        self.assertTrue(result.running)
        self.assertEqual(prepare_calls[0].get("login"), 415572012)
        self.assertEqual(prepare_calls[0].get("password"), "demo-secret")
        self.assertEqual(prepare_calls[0].get("server"), "Exness-MT5Trial14")
        self.assertFalse(prepare_calls[0].get("warm_mode"))

    def test_template_seed_account_is_used_by_default(self) -> None:
        with TemporaryDirectory() as tmpdir:
            templates_root = Path(tmpdir) / "templates"
            (templates_root / "config").mkdir(parents=True, exist_ok=True)
            (templates_root / "config" / "config.ini").write_text(
                "[Common]\r\nLogin=415572012\r\nPassword=demo-secret\r\nServer=Exness-MT5Trial14\r\n",
                encoding="utf-16le",
            )

            with patch.dict(
                interactive_prewarm.os.environ,
                {
                    "MT5_WARM_SEED_ACCOUNT_ENABLED": "",
                    "MT5_DEMO_TEMPLATE_LOGIN_MODE": "",
                    "MT5_WARM_SEED_LOGIN": "",
                    "MT5_WARM_SEED_PASSWORD": "",
                    "MT5_WARM_SEED_SERVER": "",
                },
                clear=False,
            ):
                profile = interactive_prewarm._template_demo_login_profile(templates_root)

        self.assertEqual(profile["login"], "415572012")
        self.assertEqual(profile["password"], "demo-secret")
        self.assertEqual(profile["server"], "Exness-MT5Trial14")

    def test_env_seed_account_overrides_template_profile(self) -> None:
        with TemporaryDirectory() as tmpdir:
            templates_root = Path(tmpdir) / "templates"
            (templates_root / "config").mkdir(parents=True, exist_ok=True)
            (templates_root / "config" / "config.ini").write_text(
                "[Common]\r\nLogin=415572012\r\nPassword=demo-secret\r\nServer=Exness-MT5Trial14\r\n",
                encoding="utf-16le",
            )

            with patch.dict(
                interactive_prewarm.os.environ,
                {
                    "MT5_WARM_SEED_ACCOUNT_ENABLED": "1",
                    "MT5_DEMO_TEMPLATE_LOGIN_MODE": "1",
                    "MT5_WARM_SEED_LOGIN": "900001",
                    "MT5_WARM_SEED_PASSWORD": "seed-secret",
                    "MT5_WARM_SEED_SERVER": "Exness-MT5Trial-Hedge",
                },
                clear=False,
            ):
                profile = interactive_prewarm._template_demo_login_profile(templates_root)

        self.assertEqual(profile["login"], "900001")
        self.assertEqual(profile["password"], "seed-secret")
        self.assertEqual(profile["server"], "Exness-MT5Trial-Hedge")

    def test_launch_terminal_includes_skipupdate_token(self) -> None:
        with TemporaryDirectory() as tmpdir:
            slot_dir = Path(tmpdir) / "slot_01"
            slot_dir.mkdir(parents=True, exist_ok=True)
            (slot_dir / "terminal64.exe").write_text("binary", encoding="utf-8")

            with patch.object(interactive_prewarm.subprocess, "Popen") as popen_mock:
                interactive_prewarm._launch_terminal(slot_dir)

        cmd = popen_mock.call_args.args[0]
        self.assertTrue(any(str(part).startswith("/skipupdate:") for part in cmd))
        self.assertIn("/portable", cmd)
        self.assertIn(r"/config:config\config.ini", cmd)

    def test_prepare_and_launch_slot_closes_blocking_account_wizard(self) -> None:
        with TemporaryDirectory() as tmpdir:
            slot_dir = Path(tmpdir) / "slot_01"
            templates_root = Path(tmpdir) / "templates"
            slot_dir.mkdir(parents=True, exist_ok=True)
            templates_root.mkdir(parents=True, exist_ok=True)
            (slot_dir / "terminal64.exe").write_text("binary", encoding="utf-8")

            with (
                patch.object(interactive_prewarm, "kill_existing_terminal"),
                patch.object(interactive_prewarm, "_slot_has_core_runtime", return_value=True),
                patch.object(interactive_prewarm, "sanitize_slot_for_warm_prewarm"),
                patch.object(interactive_prewarm, "prepare_files"),
                patch.object(interactive_prewarm, "_launch_terminal"),
                patch.object(interactive_prewarm, "_find_running_pid", return_value=1234),
                patch.object(
                    interactive_prewarm,
                    "_close_blocking_ui_for_pid_until_clear",
                    return_value=(1, "Open an Account", False),
                ) as close_mock,
                patch.object(interactive_prewarm.time, "sleep"),
            ):
                result = interactive_prewarm._prepare_and_launch_slot(
                    slot_dir,
                    templates_root,
                    stagger_sec=0.0,
                    settle_sec=0.0,
                    stable_sec=0.0,
                    max_attempts=1,
                )

        self.assertTrue(result.running)
        self.assertEqual(result.closed_blocking_ui_count, 1)
        self.assertEqual(result.blocking_ui_title, "Open an Account")
        close_mock.assert_called_once_with(1234)

    def test_prepare_and_launch_slot_rejects_netting_seed_account(self) -> None:
        with TemporaryDirectory() as tmpdir:
            slot_dir = Path(tmpdir) / "slot_01"
            templates_root = Path(tmpdir) / "templates"
            slot_dir.mkdir(parents=True, exist_ok=True)
            templates_root.mkdir(parents=True, exist_ok=True)
            (slot_dir / "terminal64.exe").write_text("binary", encoding="utf-8")

            with (
                patch.object(interactive_prewarm, "kill_existing_terminal") as kill_mock,
                patch.object(interactive_prewarm, "_slot_has_core_runtime", return_value=True),
                patch.object(interactive_prewarm, "sanitize_slot_for_warm_prewarm"),
                patch.object(interactive_prewarm, "prepare_files"),
                patch.object(interactive_prewarm, "_launch_terminal"),
                patch.object(interactive_prewarm, "_find_running_pid", return_value=1234),
                patch.object(
                    interactive_prewarm,
                    "_close_blocking_ui_for_pid_until_clear",
                    return_value=(0, "", False),
                ),
                patch.object(
                    interactive_prewarm,
                    "_netting_account_title_for_pid",
                    return_value="MetaTrader 5 EXNESS - Netting - XAUUSD,H1",
                ),
                patch.object(interactive_prewarm.time, "sleep"),
            ):
                result = interactive_prewarm._prepare_and_launch_slot(
                    slot_dir,
                    templates_root,
                    stagger_sec=0.0,
                    settle_sec=0.0,
                    stable_sec=0.0,
                    max_attempts=1,
                )

        self.assertFalse(result.running)
        self.assertEqual(result.error, "warm_seed_account_netting")
        self.assertEqual(result.blocking_ui_title, "MetaTrader 5 EXNESS - Netting - XAUUSD,H1")
        self.assertEqual(kill_mock.call_count, 2)

    def test_close_blocking_ui_retries_until_clear(self) -> None:
        with (
            patch.object(
                interactive_prewarm,
                "_blocking_window_handles_for_pid",
                side_effect=[
                    [(111, "Open an Account")],
                    [(111, "Open an Account")],
                    [],
                ],
            ) as handles_mock,
            patch.object(
                interactive_prewarm,
                "_close_blocking_ui_for_pid",
                side_effect=[(1, "Open an Account"), (1, "Open an Account")],
            ) as close_mock,
            patch.object(interactive_prewarm.time, "sleep") as sleep_mock,
        ):
            closed_count, title, still_blocked = interactive_prewarm._close_blocking_ui_for_pid_until_clear(
                1234,
                attempts=3,
                wait_sec=0.1,
            )

        self.assertEqual(closed_count, 2)
        self.assertEqual(title, "Open an Account")
        self.assertFalse(still_blocked)
        self.assertEqual(handles_mock.call_count, 3)
        self.assertEqual(close_mock.call_count, 2)
        self.assertEqual(sleep_mock.call_count, 2)

    def test_close_blocking_ui_reports_still_blocked(self) -> None:
        with (
            patch.object(
                interactive_prewarm,
                "_blocking_window_handles_for_pid",
                return_value=[(111, "Open an Account")],
            ) as handles_mock,
            patch.object(
                interactive_prewarm,
                "_close_blocking_ui_for_pid",
                return_value=(0, "Open an Account"),
            ) as close_mock,
            patch.object(interactive_prewarm.time, "sleep") as sleep_mock,
        ):
            closed_count, title, still_blocked = interactive_prewarm._close_blocking_ui_for_pid_until_clear(
                1234,
                attempts=2,
                wait_sec=0.1,
            )

        self.assertEqual(closed_count, 0)
        self.assertEqual(title, "Open an Account")
        self.assertTrue(still_blocked)
        self.assertEqual(handles_mock.call_count, 3)
        self.assertEqual(close_mock.call_count, 2)
        self.assertEqual(sleep_mock.call_count, 1)


if __name__ == "__main__":
    unittest.main()
