from __future__ import annotations

import json
import logging
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from runner.app.shared.runtime_secrets import write_runtime_password_secret
from runner.app.worker.bot_runner import run_main
from tests.test_support import runner_test_env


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

    def test_start_bot_missing_credentials_fails_before_mt5_initialize(self) -> None:
        log = logging.getLogger("test-run-main-missing-runtime-credentials")
        required_fields = ("account_login", "account_password", "account_server")

        for missing_field in required_fields:
            with self.subTest(missing_field=missing_field):
                job = {
                    "cmd_id": "cmd-missing",
                    "cmd_type": "start_bot",
                    "profile_id": "70",
                    "slot_id": "slot_01",
                    "terminal_path": "C:/hatang/engineer/slots/slot_01/terminal64.exe",
                    "account_login": 463298561,
                    "account_password": "secret",
                    "account_server": "Exness-MT5Trial17",
                    "strategy_id": "GsAlgo",
                }
                if missing_field == "account_login":
                    job[missing_field] = 0
                else:
                    job[missing_field] = ""

                with (
                    patch.object(run_main, "_safe_mt5_init_with_retry") as init_mock,
                    patch.object(run_main, "prepare_files") as prepare_mock,
                    patch.object(run_main, "_load_slot_credentials_from_terminal") as fallback_mock,
                    patch.object(run_main, "_push_event"),
                ):
                    run_main.run_bot(job, log, already_initialized=True)

                init_mock.assert_not_called()
                prepare_mock.assert_not_called()
                fallback_mock.assert_not_called()

    def test_start_bot_does_not_backfill_password_from_slot_config(self) -> None:
        log = logging.getLogger("test-run-main-no-slot-config-backfill")
        with runner_test_env(
            extra_env={
                "RUNNER_STRICT_DB_CREDENTIAL_SOURCE": "1",
                "ALLOW_LEGACY_SLOT_CREDENTIAL_FALLBACK": "1",
            }
        ) as (env, root):
            active_jobs = env.active_jobs_dir()
            active_jobs.mkdir(parents=True, exist_ok=True)
            active_path = active_jobs / "70.json"
            active_path.write_text(json.dumps({"profile_id": "70", "cmd_type": "start_bot"}), encoding="utf-8")

            slot_dir = root / "slot_01"
            config_dir = slot_dir / "config"
            config_dir.mkdir(parents=True, exist_ok=True)
            terminal_path = slot_dir / "terminal64.exe"
            terminal_path.write_text("terminal", encoding="utf-8")
            (config_dir / "common.ini").write_text(
                "[Common]\nLogin=463298561\nPassword=stale-slot-password\nServer=Exness-MT5Trial17\n",
                encoding="utf-8",
            )
            job = {
                "cmd_id": "cmd-no-backfill",
                "cmd_type": "start_bot",
                "profile_id": "70",
                "slot_id": "slot_01",
                "terminal_path": str(terminal_path),
                "account_login": 463298561,
                "account_password": "",
                "account_server": "Exness-MT5Trial17",
                "strategy_id": "GsAlgo",
            }

            with (
                patch.object(run_main, "_safe_mt5_init_with_retry") as init_mock,
                patch.object(run_main, "prepare_files") as prepare_mock,
                patch.object(run_main, "_load_slot_credentials_from_terminal") as fallback_mock,
                patch.object(run_main, "_push_event"),
            ):
                run_main.run_bot(job, log, already_initialized=True)

            init_mock.assert_not_called()
            prepare_mock.assert_not_called()
            fallback_mock.assert_not_called()
            persisted = json.loads(active_path.read_text(encoding="utf-8"))
            self.assertNotIn("account_password", persisted)
            self.assertNotIn("password", persisted)
            self.assertEqual(persisted["runtime_state"], "fatal_login_error")
            self.assertEqual(persisted["last_failure_reason"], "missing_runtime_credentials")

    def test_start_bot_loads_password_from_runtime_secret_ref_and_consumes_secret(self) -> None:
        log = logging.getLogger("test-run-main-runtime-secret-ref")
        with runner_test_env(extra_env={"RUNNER_STRICT_DB_CREDENTIAL_SOURCE": "1"}) as (env, root):
            secret_ref = write_runtime_password_secret(
                env,
                profile_id="70",
                password="secret",
                command_id="cmd-secret",
            )
            secret_path = Path(secret_ref["path"])
            active_jobs = env.active_jobs_dir()
            active_jobs.mkdir(parents=True, exist_ok=True)
            active_path = active_jobs / "70.json"
            active_path.write_text(
                json.dumps(
                    {
                        "profile_id": "70",
                        "cmd_type": "start_bot",
                        "credential_ref": secret_ref,
                        "password_present": True,
                    }
                ),
                encoding="utf-8",
            )
            terminal_path = root / "slot_01" / "terminal64.exe"
            terminal_path.parent.mkdir(parents=True, exist_ok=True)
            terminal_path.write_text("terminal", encoding="utf-8")
            job = {
                "cmd_id": "cmd-secret",
                "cmd_type": "start_bot",
                "profile_id": "70",
                "slot_id": "slot_01",
                "terminal_path": str(terminal_path),
                "account_login": 463298561,
                "account_server": "Exness-MT5Trial17",
                "credential_ref": secret_ref,
                "strategy_id": "GsAlgo",
            }

            with (
                patch.object(run_main, "_runner_env_storage", return_value=env),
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

            self.assertEqual(init_mock.call_args.kwargs["password"], "secret")
            self.assertFalse(secret_path.exists())
            persisted = json.loads(active_path.read_text(encoding="utf-8"))
            self.assertNotIn("credential_ref", persisted)
            self.assertNotIn("account_password", persisted)
            self.assertNotIn("password", persisted)
            self.assertTrue(persisted["credential_ref_consumed"])
            self.assertTrue(persisted["password_present"])

    def test_start_bot_missing_runtime_secret_ref_fails_closed(self) -> None:
        log = logging.getLogger("test-run-main-missing-runtime-secret-ref")
        with runner_test_env(extra_env={"RUNNER_STRICT_DB_CREDENTIAL_SOURCE": "1"}) as (env, root):
            missing_ref = {
                "kind": "runtime_password_file",
                "secret_id": "missing",
                "path": str((env.runtime_secrets_dir / "missing.json").resolve()),
            }
            terminal_path = root / "slot_01" / "terminal64.exe"
            terminal_path.parent.mkdir(parents=True, exist_ok=True)
            terminal_path.write_text("terminal", encoding="utf-8")
            job = {
                "cmd_id": "cmd-missing-ref",
                "cmd_type": "start_bot",
                "profile_id": "70",
                "slot_id": "slot_01",
                "terminal_path": str(terminal_path),
                "account_login": 463298561,
                "account_server": "Exness-MT5Trial17",
                "credential_ref": missing_ref,
                "strategy_id": "GsAlgo",
            }

            with (
                patch.object(run_main, "_runner_env_storage", return_value=env),
                patch.object(run_main, "_safe_mt5_init_with_retry") as init_mock,
                patch.object(run_main, "prepare_files") as prepare_mock,
                patch.object(run_main, "_load_slot_credentials_from_terminal") as fallback_mock,
                patch.object(run_main, "_push_event"),
            ):
                run_main.run_bot(job, log, already_initialized=True)

            init_mock.assert_not_called()
            prepare_mock.assert_not_called()
            fallback_mock.assert_not_called()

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
