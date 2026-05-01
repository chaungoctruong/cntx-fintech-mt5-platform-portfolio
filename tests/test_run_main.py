from __future__ import annotations

import logging
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from runner.app.worker.bot_runner import run_main


class RunMainMT5InitTests(unittest.TestCase):
    def test_start_bot_passes_credentials_to_mt5_initialize(self) -> None:
        job = {
            "cmd_id": "cmd-1",
            "cmd_type": "start_bot",
            "profile_id": "70",
            "slot_id": "slot_01",
            "terminal_path": "C:/hatang/engineer/slots/slot_01/terminal64.exe",
            "account_login": 463298561,
            "account_password": "secret",
            "account_server": "Exness-MT5Trial17",
            "strategy_id": "GsAlgo",
        }
        log = logging.getLogger("test-run-main-mt5-init")

        with (
            patch.object(run_main, "prepare_files"),
            patch.object(run_main, "_safe_mt5_init_with_retry", return_value=True) as init_mock,
            patch.object(run_main, "mt5_login_with_timeout", return_value=(True, "")),
            patch.object(run_main, "verify_login_session", return_value=(True, "ok")),
            patch.object(run_main, "_wait_for_broker_connection", return_value=False),
            patch.object(run_main, "_cleanup_failed_mt5_session"),
            patch.object(run_main, "_push_event"),
            patch.object(run_main.time, "sleep"),
        ):
            run_main.run_bot(job, log, already_initialized=True)

        kwargs = init_mock.call_args.kwargs
        self.assertEqual(kwargs["login"], 463298561)
        self.assertEqual(kwargs["password"], "secret")
        self.assertEqual(kwargs["server"], "Exness-MT5Trial17")

    def test_start_bot_recycles_exact_slot_when_terminal_trade_allowed_is_false(self) -> None:
        class FakeMT5:
            def __init__(self) -> None:
                self.recycled = False
                self.shutdown_count = 0

            def terminal_info(self):
                return SimpleNamespace(trade_allowed=self.recycled, connected=True)

            def account_info(self):
                return SimpleNamespace(trade_allowed=True, login=413726549, server="Exness-MT5Trial6")

            def shutdown(self):
                self.shutdown_count += 1

            def last_error(self):
                return (1, "Success")

        fake_mt5 = FakeMT5()
        log = logging.getLogger("test-run-main-autotrading")
        job = {"cmd_id": "cmd-2", "profile_id": "76", "slot_id": "slot_04"}

        def _mark_recycled(*_args, **_kwargs):
            fake_mt5.recycled = True
            return True

        with (
            patch.object(run_main, "mt5", fake_mt5),
            patch.object(run_main, "kill_existing_terminal") as kill_mock,
            patch.object(run_main, "_safe_mt5_init_with_retry", side_effect=_mark_recycled) as init_mock,
            patch.object(run_main, "mt5_login_with_timeout", return_value=(True, "ok")) as login_mock,
            patch.object(run_main, "verify_login_session", return_value=(True, "ok")) as verify_mock,
            patch.object(run_main, "_wait_for_broker_connection", return_value=True),
            patch.object(run_main, "_enable_runtime_algo_config"),
            patch.object(run_main, "_push_event"),
            patch.object(run_main.time, "sleep"),
        ):
            ok = run_main._ensure_start_bot_trade_ready(
                job,
                log,
                cmd_type="start_bot",
                terminal_path="C:/hatang/engineer/slots/slot_04/terminal64.exe",
                slot_dir="C:/hatang/engineer/slots/slot_04",
                config_path="C:/hatang/engineer/slots/slot_04/config/config.ini",
                profile_id="76",
                slot_id="slot_04",
                login=413726549,
                password="secret",
                server="Exness-MT5Trial6",
                boot_timeout_sec=45.0,
                boot_wait_sec=5.0,
                connect_timeout_sec=30.0,
                init_retry_count=1,
                login_timeout_sec=10.0,
                recovery_depth=0,
                max_recovery_depth=1,
            )

        self.assertTrue(ok)
        self.assertEqual(fake_mt5.shutdown_count, 1)
        kill_mock.assert_called_once_with("C:/hatang/engineer/slots/slot_04")
        self.assertTrue(init_mock.called)
        self.assertTrue(login_mock.called)
        self.assertTrue(verify_mock.called)


if __name__ == "__main__":
    unittest.main()
