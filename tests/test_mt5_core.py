from __future__ import annotations

import unittest
import sys
import types
from pathlib import Path
from unittest.mock import Mock, patch

dotenv_stub = types.ModuleType("dotenv")
dotenv_stub.dotenv_values = lambda *_args, **_kwargs: {}
sys.modules.setdefault("dotenv", dotenv_stub)

pydantic_stub = types.ModuleType("pydantic")


class _BaseModel:
    def __init__(self, **kwargs):
        for key, value in kwargs.items():
            setattr(self, key, value)

    def model_dump(self, *_, **__):
        return dict(self.__dict__)


def _field(default=None, default_factory=None, **_kwargs):
    return default_factory() if default_factory is not None else default


def _model_validator(*_args, **_kwargs):
    def decorator(fn):
        return fn

    return decorator


pydantic_stub.BaseModel = _BaseModel
pydantic_stub.Field = _field
pydantic_stub.model_validator = _model_validator
sys.modules.setdefault("pydantic", pydantic_stub)

from runner.app.worker.bot_runner import mt5_core


class MT5CoreRetryTests(unittest.TestCase):
    def test_mt5_spawn_allowed_rejects_session_zero(self) -> None:
        slot_dir = str(Path("C:/hatang/engineer/slots/slot_01"))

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
        slot_dir = str(Path("C:/hatang/engineer/slots/slot_01"))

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

    def test_mt5_initialize_call_does_not_fall_back_to_path_only_when_direct_signature_rejected(self) -> None:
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

        self.assertFalse(ok)
        self.assertEqual(len(fake.calls), 1)
        self.assertIn("login", fake.calls[0])

    def test_mt5_initialize_call_does_not_fall_back_when_direct_credentials_return_false(self) -> None:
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

        self.assertFalse(ok)
        self.assertEqual(len(fake.calls), 1)
        self.assertIn("login", fake.calls[0])
        self.assertTrue(all("timeout" in call for call in fake.calls))

    def test_spawn_mt5_subprocess_blocks_dirty_login_without_password(self) -> None:
        from tempfile import TemporaryDirectory

        log = Mock()
        with TemporaryDirectory() as tmpdir:
            slot_dir = Path(tmpdir) / "slot_01"
            config_dir = slot_dir / "config"
            config_dir.mkdir(parents=True)
            terminal = slot_dir / "terminal64.exe"
            terminal.write_text("binary", encoding="utf-8")
            config_path = config_dir / "config.ini"
            config_path.write_text(
                "[Common]\r\nLogin=463298561\r\nPassword=\r\nServer=Exness-MT5Trial17\r\nAutoConnect=1\r\n",
                encoding="utf-16le",
            )

            with (
                patch.object(mt5_core, "_mt5_spawn_allowed", return_value=(True, 2, 2, "")),
                patch.object(mt5_core.subprocess, "Popen") as popen_mock,
                patch.object(mt5_core, "_mark_slot_unhealthy"),
            ):
                ok = mt5_core._spawn_mt5_subprocess(
                    terminal_path=str(terminal),
                    slot_dir=str(slot_dir),
                    config_path=str(config_path),
                    log=log,
                )

        self.assertFalse(ok)
        popen_mock.assert_not_called()
        log.error.assert_called()

    def test_spawn_mt5_subprocess_blocks_stale_slot_autologin_credentials(self) -> None:
        from tempfile import TemporaryDirectory

        log = Mock()
        with TemporaryDirectory() as tmpdir:
            slot_dir = Path(tmpdir) / "slot_01"
            config_dir = slot_dir / "config"
            config_dir.mkdir(parents=True)
            terminal = slot_dir / "terminal64.exe"
            terminal.write_text("binary", encoding="utf-8")
            config_path = config_dir / "config.ini"
            config_path.write_text(
                "[Common]\r\nLogin=5205028\r\nPassword=secret-value\r\nServer=DBGMarkets-Live\r\nAutoConnect=1\r\n",
                encoding="utf-16le",
            )

            with (
                patch.object(mt5_core, "_mt5_spawn_allowed", return_value=(True, 2, 2, "")),
                patch.object(mt5_core.subprocess, "Popen") as popen_mock,
                patch.object(mt5_core, "_mark_slot_unhealthy"),
            ):
                ok = mt5_core._spawn_mt5_subprocess(
                    terminal_path=str(terminal),
                    slot_dir=str(slot_dir),
                    config_path=str(config_path),
                    log=log,
                )

        self.assertFalse(ok)
        popen_mock.assert_not_called()
        log.error.assert_called()

    def test_spawn_mt5_subprocess_allows_explicit_transient_runtime_config(self) -> None:
        from tempfile import TemporaryDirectory

        log = Mock()
        with TemporaryDirectory() as tmpdir:
            slot_dir = Path(tmpdir) / "slot_01"
            config_dir = slot_dir / "config"
            config_dir.mkdir(parents=True)
            terminal = slot_dir / "terminal64.exe"
            terminal.write_text("binary", encoding="utf-8")
            config_path = config_dir / "provisioning_login.ini"
            config_path.write_text(
                "[Common]\r\nLogin=5205028\r\nPassword=secret-value\r\nServer=DBGMarkets-Live\r\nAutoConnect=1\r\n",
                encoding="utf-16le",
            )

            with (
                patch.object(mt5_core, "_mt5_spawn_allowed", return_value=(True, 2, 2, "")),
                patch.object(mt5_core.subprocess, "Popen") as popen_mock,
            ):
                ok = mt5_core._spawn_mt5_subprocess(
                    terminal_path=str(terminal),
                    slot_dir=str(slot_dir),
                    config_path=str(config_path),
                    log=log,
                    allow_runtime_credential_config=True,
                )

        self.assertTrue(ok)
        popen_mock.assert_called_once()

    def test_spawn_mt5_subprocess_can_disable_experts_even_when_env_enabled(self) -> None:
        log = Mock()

        with (
            patch.dict(mt5_core.os.environ, {"MT5_SPAWN_ENABLE_EXPERTS": "1"}, clear=True),
            patch("pathlib.Path.is_file", return_value=True),
            patch.object(mt5_core, "_mt5_spawn_allowed", return_value=(True, 2, 2, "")),
            patch.object(mt5_core.subprocess, "Popen") as popen_mock,
        ):
            ok = mt5_core._spawn_mt5_subprocess(
                terminal_path="C:/virtual/slot_01/terminal64.exe",
                slot_dir="C:/virtual/slot_01",
                config_path="C:/virtual/slot_01/config/provisioning_login.ini",
                log=log,
                allow_runtime_credential_config=True,
                enable_experts=False,
            )

        self.assertTrue(ok)
        cmd = popen_mock.call_args.args[0]
        self.assertNotIn("/enable_experts", cmd)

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
            patch.object(mt5_core, "_spawn_mt5_subprocess", return_value=True) as spawn_mock,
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
        self.assertEqual(spawn_mock.call_count, 2)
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

    def test_safe_mt5_init_with_retry_requires_terminal_log_ready_before_ipc(self) -> None:
        log = Mock()

        with (
            patch.dict(mt5_core.os.environ, {}, clear=True),
            patch.object(mt5_core, "_safe_mt5_init") as init_mock,
            patch.object(mt5_core, "_spawn_mt5_subprocess", return_value=True) as spawn_mock,
            patch.object(mt5_core, "_wait_for_terminal_log_ready", return_value=False) as ready_mock,
            patch.object(mt5_core, "_latest_terminal_log_cursor", return_value=(None, 0)),
            patch.object(mt5_core, "_shutdown_mt5"),
            patch.object(mt5_core.time, "sleep"),
        ):
            ok = mt5_core._safe_mt5_init_with_retry(
                terminal_path="C:/virtual/slot_05/terminal64.exe",
                slot_dir="C:/virtual/slot_05",
                timeout_sec=45.0,
                config_path="C:/virtual/slot_05/config/config.ini",
                log=log,
                boot_wait_sec=0.0,
                max_retries=0,
                spawn_terminal=True,
                login=100001,
                password="unit-demo-password",
                server="DBGMarkets-Live",
                log_ready_login=100001,
                log_ready_server="DBGMarkets-Live",
            )

        self.assertFalse(ok)
        spawn_mock.assert_called_once()
        ready_mock.assert_called_once()
        init_mock.assert_not_called()

    def test_prelaunch_runtime_credentials_waits_for_terminal_log_ready(self) -> None:
        log = Mock()

        with (
            patch.dict(mt5_core.os.environ, {}, clear=True),
            patch("pathlib.Path.is_file", return_value=True),
            patch.object(mt5_core, "_write_transient_credential_config", return_value=Path("C:/virtual/slot_01/config/provisioning_login.ini")),
            patch.object(mt5_core, "_cleanup_transient_credential_config") as cleanup_mock,
            patch.object(mt5_core, "_spawn_mt5_subprocess", return_value=True) as spawn_mock,
            patch.object(mt5_core, "_latest_terminal_log_cursor", return_value=(Path("C:/virtual/slot_01/logs/20260503.log"), 10)) as cursor_mock,
            patch.object(mt5_core, "_wait_for_terminal_log_ready", return_value=True) as ready_mock,
            patch.object(mt5_core.time, "sleep") as sleep_mock,
        ):
            ok, reason = mt5_core.prelaunch_mt5_with_runtime_credentials(
                terminal_path="C:/virtual/slot_01/terminal64.exe",
                login=5205028,
                password="unit-demo-password",
                server="DBGMarkets-Live",
                log=log,
            )

        self.assertTrue(ok)
        self.assertEqual(reason, "terminal_prelaunched_with_runtime_credentials_log_ready")
        cursor_mock.assert_called_once_with("C:\\virtual\\slot_01" if sys.platform == "win32" else "C:/virtual/slot_01")
        spawn_mock.assert_called_once()
        ready_mock.assert_called_once()
        sleep_mock.assert_not_called()
        cleanup_mock.assert_called_once()

    def test_prelaunch_runtime_credentials_fails_closed_when_log_ready_required(self) -> None:
        log = Mock()

        with (
            patch.dict(mt5_core.os.environ, {}, clear=True),
            patch("pathlib.Path.is_file", return_value=True),
            patch.object(mt5_core, "_write_transient_credential_config", return_value=Path("C:/virtual/slot_01/config/provisioning_login.ini")),
            patch.object(mt5_core, "_cleanup_transient_credential_config") as cleanup_mock,
            patch.object(mt5_core, "_spawn_mt5_subprocess", return_value=True),
            patch.object(mt5_core, "_latest_terminal_log_cursor", return_value=(None, 0)),
            patch.object(mt5_core, "_wait_for_terminal_log_ready", return_value=False) as ready_mock,
            patch.object(mt5_core.time, "sleep") as sleep_mock,
        ):
            ok, reason = mt5_core.prelaunch_mt5_with_runtime_credentials(
                terminal_path="C:/virtual/slot_01/terminal64.exe",
                login=5205028,
                password="unit-demo-password",
                server="DBGMarkets-Live",
                log=log,
            )

        self.assertFalse(ok)
        self.assertEqual(reason, "terminal_log_ready_timeout")
        ready_mock.assert_called_once()
        sleep_mock.assert_not_called()
        cleanup_mock.assert_called_once()

    def test_is_ipc_error_treats_ipc_timeout_as_ipc_family(self) -> None:
        self.assertTrue(mt5_core._is_ipc_error(-10005, "IPC timeout"))
        self.assertTrue(mt5_core._is_ipc_error(None, "ipc timeout while attaching"))
        self.assertFalse(mt5_core._is_ipc_error(-2, "network is down"))


if __name__ == "__main__":
    unittest.main()
