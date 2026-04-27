from __future__ import annotations

import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from runner.app.worker.bot_runner import mt5_core


class MT5CoreRetryTests(unittest.TestCase):
    def test_mt5_spawn_allowed_rejects_session_zero(self) -> None:
        slot_dir = str(Path("C:/hethongspider/spider-windows/engineer/slots/slot_01"))

        with (
            patch.object(mt5_core, "_current_process_session_id", return_value=0),
            patch.object(mt5_core, "_policy_target_session_id", return_value=2),
        ):
            allowed, current_session_id, target_session_id, reason = mt5_core._mt5_spawn_allowed(slot_dir)

        self.assertFalse(allowed)
        self.assertEqual(current_session_id, 0)
        self.assertEqual(target_session_id, 2)
        self.assertEqual(reason, "interactive_session_required_for_mt5_spawn")

    def test_mt5_spawn_allowed_rejects_session_mismatch(self) -> None:
        slot_dir = str(Path("C:/hethongspider/spider-windows/engineer/slots/slot_01"))

        with (
            patch.object(mt5_core, "_current_process_session_id", return_value=3),
            patch.object(mt5_core, "_policy_target_session_id", return_value=2),
            patch.object(mt5_core, "_session_is_allowed", return_value=False),
        ):
            allowed, current_session_id, target_session_id, reason = mt5_core._mt5_spawn_allowed(slot_dir)

        self.assertFalse(allowed)
        self.assertEqual(current_session_id, 3)
        self.assertEqual(target_session_id, 2)
        self.assertEqual(reason, "mt5_spawn_session_mismatch")

    def test_spawn_mt5_subprocess_blocks_session_zero_before_popen(self) -> None:
        log = Mock()

        with (
            patch("pathlib.Path.is_file", return_value=True),
            patch.object(
                mt5_core,
                "_mt5_spawn_allowed",
                return_value=(False, 0, 2, "interactive_session_required_for_mt5_spawn"),
            ),
            patch.object(mt5_core.subprocess, "Popen") as popen_mock,
        ):
            ok = mt5_core._spawn_mt5_subprocess(
                terminal_path="C:/virtual/slot_01/terminal64.exe",
                slot_dir="C:/virtual/slot_01",
                config_path="C:/virtual/slot_01/config/config.ini",
                log=log,
            )

        self.assertFalse(ok)
        popen_mock.assert_not_called()
        log.error.assert_called()

    def test_spawn_mt5_subprocess_allows_interactive_session(self) -> None:
        log = Mock()

        with (
            patch("pathlib.Path.is_file", return_value=True),
            patch.object(mt5_core, "_mt5_spawn_allowed", return_value=(True, 2, 2, "")),
            patch.object(mt5_core.subprocess, "Popen") as popen_mock,
        ):
            ok = mt5_core._spawn_mt5_subprocess(
                terminal_path="C:/virtual/slot_01/terminal64.exe",
                slot_dir="C:/virtual/slot_01",
                config_path="C:/virtual/slot_01/config/config.ini",
                log=log,
            )

        self.assertTrue(ok)
        popen_mock.assert_called_once()

    def test_spawn_mt5_subprocess_redacts_password_from_log(self) -> None:
        log = Mock()

        with (
            patch("pathlib.Path.is_file", return_value=True),
            patch.object(mt5_core, "_mt5_spawn_allowed", return_value=(True, 2, 2, "")),
            patch.object(mt5_core.subprocess, "Popen") as popen_mock,
        ):
            ok = mt5_core._spawn_mt5_subprocess(
                terminal_path="C:/virtual/slot_01/terminal64.exe",
                slot_dir="C:/virtual/slot_01",
                config_path="C:/virtual/slot_01/config/config.ini",
                log=log,
                login=415553342,
                password="secret-demo-password",
                server="Exness-MT5Trial14",
            )

        self.assertTrue(ok)
        cmd = popen_mock.call_args.args[0]
        self.assertTrue(any(str(part).startswith("/skipupdate:") for part in cmd))
        self.assertIn("/login:415553342", cmd)
        self.assertIn("/server:Exness-MT5Trial14", cmd)
        self.assertIn("/password:secret-demo-password", cmd)
        logged = " ".join(str(arg) for call in log.info.call_args_list for arg in call.args)
        self.assertIn("***redacted-password***", logged)
        self.assertNotIn("secret-demo-password", logged)

    def test_mt5_initialize_call_prefers_direct_credentials(self) -> None:
        class FakeMT5:
            def __init__(self) -> None:
                self.calls = []

            def initialize(self, **kwargs):
                self.calls.append(dict(kwargs))
                return True

        fake = FakeMT5()
        with patch.object(mt5_core, "mt5", fake):
            ok = mt5_core._mt5_initialize_call(
                "C:/virtual/slot_01/terminal64.exe",
                timeout_ms=5000,
                login="63262242",
                password="secret",
                server="Exness-MT5Trial17",
            )

        self.assertTrue(ok)
        self.assertEqual(fake.calls[0]["login"], 63262242)
        self.assertEqual(fake.calls[0]["password"], "secret")
        self.assertEqual(fake.calls[0]["server"], "Exness-MT5Trial17")
        self.assertEqual(fake.calls[0]["portable"], True)
        self.assertEqual(fake.calls[0]["timeout"], 5000)

    def test_mt5_initialize_call_falls_back_to_path_only_when_direct_signature_rejected(self) -> None:
        class FakeMT5:
            def __init__(self) -> None:
                self.calls = []

            def initialize(self, **kwargs):
                self.calls.append(dict(kwargs))
                if "login" in kwargs:
                    raise TypeError("unexpected keyword argument login")
                return True

        fake = FakeMT5()
        with patch.object(mt5_core, "mt5", fake):
            ok = mt5_core._mt5_initialize_call(
                "C:/virtual/slot_01/terminal64.exe",
                timeout_ms=5000,
                login="63262242",
                password="secret",
                server="Exness-MT5Trial17",
            )

        self.assertTrue(ok)
        self.assertGreaterEqual(len(fake.calls), 2)
        self.assertNotIn("login", fake.calls[-1])
        self.assertEqual(fake.calls[-1]["path"], "C:/virtual/slot_01/terminal64.exe")

    def test_mt5_initialize_call_falls_back_when_direct_credentials_return_false(self) -> None:
        class FakeMT5:
            def __init__(self) -> None:
                self.calls = []

            def initialize(self, **kwargs):
                self.calls.append(dict(kwargs))
                return "login" not in kwargs

        fake = FakeMT5()
        with patch.object(mt5_core, "mt5", fake):
            ok = mt5_core._mt5_initialize_call(
                "C:/virtual/slot_01/terminal64.exe",
                timeout_ms=5000,
                login="63262242",
                password="secret",
                server="Exness-MT5Trial17",
            )

        self.assertTrue(ok)
        self.assertGreaterEqual(len(fake.calls), 2)
        self.assertIn("login", fake.calls[0])
        self.assertNotIn("login", fake.calls[-1])
        self.assertEqual(fake.calls[-1]["path"], "C:/virtual/slot_01/terminal64.exe")
        self.assertTrue(all("timeout" in call for call in fake.calls))

    def test_mt5_initialize_call_does_not_use_unbounded_fallback_by_default(self) -> None:
        class FakeMT5:
            def __init__(self) -> None:
                self.calls = []

            def initialize(self, **kwargs):
                self.calls.append(dict(kwargs))
                return False

        fake = FakeMT5()
        with (
            patch.dict(mt5_core.os.environ, {}, clear=True),
            patch.object(mt5_core, "mt5", fake),
        ):
            ok = mt5_core._mt5_initialize_call(
                "C:/virtual/slot_01/terminal64.exe",
                timeout_ms=5000,
            )

        self.assertFalse(ok)
        self.assertEqual(len(fake.calls), 1)
        self.assertEqual(fake.calls[0]["timeout"], 5000)

    def test_mt5_initialize_call_can_opt_into_unbounded_legacy_fallback(self) -> None:
        class FakeMT5:
            def __init__(self) -> None:
                self.calls = []

            def initialize(self, **kwargs):
                self.calls.append(dict(kwargs))
                return "timeout" not in kwargs

        fake = FakeMT5()
        with (
            patch.dict(mt5_core.os.environ, {"MT5_INIT_ALLOW_NO_TIMEOUT_FALLBACK": "1"}, clear=True),
            patch.object(mt5_core, "mt5", fake),
        ):
            ok = mt5_core._mt5_initialize_call(
                "C:/virtual/slot_01/terminal64.exe",
                timeout_ms=5000,
            )

        self.assertTrue(ok)
        self.assertEqual(len(fake.calls), 2)
        self.assertNotIn("timeout", fake.calls[-1])

    def test_safe_mt5_init_does_not_sleep_before_warm_attach(self) -> None:
        log = Mock()

        with (
            patch.dict(mt5_core.os.environ, {}, clear=True),
            patch("pathlib.Path.is_file", return_value=True),
            patch.object(mt5_core, "mt5", object()),
            patch.object(mt5_core, "_terminal_running", return_value=True),
            patch.object(mt5_core, "_mt5_initialize_call", return_value=True),
            patch.object(mt5_core.time, "sleep") as sleep_mock,
        ):
            ok = mt5_core._safe_mt5_init(
                terminal_path="C:/virtual/slot_01/terminal64.exe",
                timeout_sec=5.0,
                log=log,
            )

        self.assertTrue(ok)
        sleep_mock.assert_not_called()

    def test_safe_mt5_init_with_retry_cleans_slot_and_respawns_when_cleanup_retry_enabled(self) -> None:
        log = Mock()

        with (
            patch.object(mt5_core, "_safe_mt5_init", side_effect=[False, True]) as init_mock,
            patch.object(mt5_core, "_spawn_mt5_subprocess", return_value=True) as spawn_mock,
            patch.object(mt5_core, "_shutdown_mt5") as shutdown_mock,
            patch("runner.app.worker.bot_runner._deps.kill_existing_terminal") as kill_mock,
            patch("runner.app.worker.mt5_surgeon.cleanup_mt5_runtime_state") as runtime_cleanup_mock,
            patch("runner.app.worker.mt5_surgeon.cleanup_stale_mt5_ipc_artifacts") as cleanup_mock,
            patch.object(mt5_core.time, "sleep"),
        ):
            ok = mt5_core._safe_mt5_init_with_retry(
                terminal_path="C:/virtual/slot_02/terminal64.exe",
                slot_dir="C:/virtual/slot_02",
                timeout_sec=45.0,
                config_path="C:/virtual/slot_02/config/config.ini",
                log=log,
                boot_wait_sec=0.0,
                max_retries=1,
                kill_terminal_on_retry=True,
                spawn_terminal=True,
            )

        self.assertTrue(ok)
        self.assertEqual(init_mock.call_count, 2)
        self.assertEqual(spawn_mock.call_count, 2)
        self.assertGreaterEqual(shutdown_mock.call_count, 2)
        kill_mock.assert_called_once_with("C:/virtual/slot_02")
        runtime_cleanup_mock.assert_called_once_with("C:/virtual/slot_02")
        cleanup_mock.assert_called_once_with("C:/virtual/slot_02")

    def test_safe_mt5_init_with_retry_hard_cleans_ipc_failures_even_without_explicit_cleanup_flag(self) -> None:
        log = Mock()

        with (
            patch.object(mt5_core, "_safe_mt5_init", side_effect=[False, True]),
            patch.object(mt5_core, "_mt5_last_error", side_effect=[(-10001, "IPC send failed"), (None, "")]),
            patch.object(mt5_core, "_spawn_mt5_subprocess", return_value=True),
            patch.object(mt5_core, "_shutdown_mt5"),
            patch("runner.app.worker.bot_runner._deps.kill_existing_terminal") as kill_mock,
            patch("runner.app.worker.mt5_surgeon.cleanup_mt5_runtime_state") as runtime_cleanup_mock,
            patch("runner.app.worker.mt5_surgeon.cleanup_stale_mt5_ipc_artifacts") as cleanup_mock,
            patch.object(mt5_core.time, "sleep"),
        ):
            ok = mt5_core._safe_mt5_init_with_retry(
                terminal_path="C:/virtual/slot_03/terminal64.exe",
                slot_dir="C:/virtual/slot_03",
                timeout_sec=45.0,
                config_path="C:/virtual/slot_03/config/config.ini",
                log=log,
                boot_wait_sec=0.0,
                max_retries=1,
                kill_terminal_on_retry=False,
                spawn_terminal=True,
            )

        self.assertTrue(ok)
        kill_mock.assert_called_once_with("C:/virtual/slot_03")
        runtime_cleanup_mock.assert_called_once_with("C:/virtual/slot_03")
        cleanup_mock.assert_called_once_with("C:/virtual/slot_03")

    def test_safe_mt5_init_with_retry_can_retry_ipc_without_cleanup(self) -> None:
        log = Mock()

        with (
            patch.object(mt5_core, "_safe_mt5_init", side_effect=[False, True]),
            patch.object(mt5_core, "_mt5_last_error", side_effect=[(-10003, "IPC initialize failed"), (None, "")]),
            patch.object(mt5_core, "_spawn_mt5_subprocess", return_value=True) as spawn_mock,
            patch.object(mt5_core, "_shutdown_mt5"),
            patch("runner.app.worker.bot_runner._deps.kill_existing_terminal") as kill_mock,
            patch("runner.app.worker.mt5_surgeon.cleanup_mt5_runtime_state") as runtime_cleanup_mock,
            patch("runner.app.worker.mt5_surgeon.cleanup_stale_mt5_ipc_artifacts") as cleanup_mock,
            patch.object(mt5_core.time, "sleep"),
        ):
            ok = mt5_core._safe_mt5_init_with_retry(
                terminal_path="C:/virtual/slot_04/terminal64.exe",
                slot_dir="C:/virtual/slot_04",
                timeout_sec=120.0,
                config_path="C:/virtual/slot_04/config/config.ini",
                log=log,
                boot_wait_sec=0.0,
                max_retries=1,
                kill_terminal_on_retry=False,
                cleanup_on_ipc_retry=False,
                spawn_terminal=True,
            )

        self.assertTrue(ok)
        self.assertEqual(spawn_mock.call_count, 1)
        kill_mock.assert_not_called()
        runtime_cleanup_mock.assert_not_called()
        cleanup_mock.assert_not_called()

    def test_is_ipc_error_treats_ipc_timeout_as_ipc_family(self) -> None:
        self.assertTrue(mt5_core._is_ipc_error(-10005, "IPC timeout"))
        self.assertTrue(mt5_core._is_ipc_error(None, "ipc timeout while attaching"))
        self.assertFalse(mt5_core._is_ipc_error(-2, "network is down"))


if __name__ == "__main__":
    unittest.main()
