from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from runner.app.worker.bot_runner import run_main
from runner.app.worker.bot_runner.warm_pool import _warm_inbox_wants_cold_start


class BotRunnerRunMainTests(unittest.TestCase):
    def test_attached_start_skips_mt5_checks_by_default(self) -> None:
        with patch.dict(os.environ, {}, clear=False):
            self.assertTrue(
                run_main._skip_attached_start_mt5_checks(
                    "start_bot",
                    already_initialized=True,
                    prepare_only=False,
                )
            )

    def test_attached_start_skip_does_not_apply_to_cold_or_prepare(self) -> None:
        with patch.dict(os.environ, {}, clear=False):
            self.assertFalse(
                run_main._skip_attached_start_mt5_checks(
                    "start_bot",
                    already_initialized=False,
                    prepare_only=False,
                )
            )
            self.assertFalse(
                run_main._skip_attached_start_mt5_checks(
                    "prepare_account",
                    already_initialized=True,
                    prepare_only=True,
                )
            )

    def test_attached_start_skip_can_be_disabled(self) -> None:
        with patch.dict(os.environ, {"START_BOT_ATTACHED_SKIP_MT5_INIT": "0"}, clear=False):
            self.assertFalse(
                run_main._skip_attached_start_mt5_checks(
                    "start_bot",
                    already_initialized=True,
                    prepare_only=False,
                )
            )

    def test_start_bot_warm_inbox_never_requests_cold_start(self) -> None:
        with patch.dict(
            os.environ,
            {"WARM_FORCE_COLD_FIRST_USER_ATTACH": "1"},
            clear=False,
        ):
            self.assertFalse(
                _warm_inbox_wants_cold_start(
                    {"cmd_type": "start_bot", "cold_start": "1"},
                    first_inbox_job=True,
                )
            )

    def test_attached_start_failure_refuses_cold_fallback_terminal_kill(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            slot_dir = Path(tmp) / "slot_01"
            slot_dir.mkdir(parents=True)
            terminal_path = slot_dir / "terminal64.exe"
            terminal_path.write_text("", encoding="utf-8")
            job = {
                "cmd_id": "cmd-no-kill",
                "cmd_type": "start_bot",
                "requested_cmd_type": "start_bot",
                "terminal_path": str(terminal_path),
                "account_login": 1001,
                "account_password": "dummy-password",
                "account_server": "Demo",
                "profile_id": "acc-no-kill",
                "slot_id": "slot_01",
            }
            log = SimpleNamespace(
                info=lambda *args, **kwargs: None,
                warning=lambda *args, **kwargs: None,
                error=lambda *args, **kwargs: None,
                exception=lambda *args, **kwargs: None,
            )

            with (
                patch("runner.app.worker.bot_runner.run_main._skip_attached_start_mt5_checks", return_value=False),
                patch("runner.app.worker.bot_runner.run_main.prepare_files"),
                patch("runner.app.worker.bot_runner.run_main._safe_mt5_init_with_retry", return_value=True),
                patch("runner.app.worker.bot_runner.run_main.hot_swap_precheck", return_value=(False, "precheck_failed")),
                patch("runner.app.worker.bot_runner.run_main.kill_existing_terminal") as kill_mock,
                patch("runner.app.worker.bot_runner.run_main._mark_active_job_fatal") as fatal_mock,
                patch("runner.app.worker.bot_runner.run_main._push_event") as push_event_mock,
                patch("runner.app.worker.bot_runner.run_main._cleanup_failed_mt5_session") as cleanup_mock,
                patch("runner.app.worker.bot_runner.run_main.time.sleep"),
                patch.object(run_main, "mt5", SimpleNamespace(last_error=lambda: (0, ""))),
            ):
                result = run_main.run_bot(job, log, already_initialized=True)

        self.assertIsNone(result)
        kill_mock.assert_not_called()
        fatal_mock.assert_called_once()
        push_event_mock.assert_called_once()
        cleanup_mock.assert_called_once()


if __name__ == "__main__":
    unittest.main()
