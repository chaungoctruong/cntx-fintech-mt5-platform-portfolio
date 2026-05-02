from __future__ import annotations

import unittest
import os
import sys
import types
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

dotenv_stub = types.ModuleType("dotenv")
dotenv_stub.dotenv_values = lambda *_args, **_kwargs: {}
sys.modules.setdefault("dotenv", dotenv_stub)

bootstrap_stub = types.ModuleType("runner.app.shared.mt5_bootstrap_contract")
bootstrap_stub.clear_slot_execution_artifacts = lambda *args, **kwargs: None
bootstrap_stub.initialize_mt5_with_retry = lambda *args, **kwargs: False
bootstrap_stub.kill_existing_terminal = lambda *args, **kwargs: None
bootstrap_stub.login_with_timeout = lambda *args, **kwargs: (False, "stub")
bootstrap_stub.prepare_files = lambda *args, **kwargs: None
bootstrap_stub.prepare_terminal_log_verification_slot = lambda *args, **kwargs: None
bootstrap_stub.sanitize_slot_for_verification = lambda *args, **kwargs: None
bootstrap_stub.sanitize_slot_for_warm_prewarm = lambda *args, **kwargs: None
bootstrap_stub.spawn_mt5_subprocess = lambda *args, **kwargs: False
bootstrap_stub.terminal_running = lambda *args, **kwargs: False
bootstrap_stub.verify_login_session = lambda *args, **kwargs: (False, "stub")
bootstrap_stub.wait_for_broker_connection = lambda *args, **kwargs: False
bootstrap_stub.write_common_login_ini = lambda *args, **kwargs: []
sys.modules.setdefault("runner.app.shared.mt5_bootstrap_contract", bootstrap_stub)

from runner.app.shared.config import RunnerEnv
from runner.control_plane.verification import AccountVerifier


class VerificationCredentialContractTests(unittest.TestCase):
    def test_missing_password_fails_before_terminal_launch(self) -> None:
        with TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            (root / "templates").mkdir(parents=True)
            (root / "templates" / "terminal64.exe").write_text("binary", encoding="utf-8")
            env_patch = {
                "NODE_ID": "runner-win-01",
                "TEMPLATES_ROOT": str((root / "templates").resolve()),
                "RUNNER_STORAGE_DIR": str((root / "storage").resolve()),
                "RUNNER_LOGS_DIR": str((root / "logs").resolve()),
                "RUNNER_VERIFICATION_SUBPROCESS_ENABLED": "0",
            }
            with patch.dict(os.environ, env_patch, clear=False):
                env = RunnerEnv()
                verifier = AccountVerifier(
                    env,
                    execution_adapter=SimpleNamespace(resolve_terminal_path=lambda slot_id: "C:/mock/slot-01/terminal64.exe"),
                    slot_manager=None,
                )
                bundle = {
                    "account_id": "acc-1",
                    "login": "463298561",
                    "password": "",
                    "server": "Exness-MT5Trial17",
                    "slot_id": "slot-01",
                }

                with patch("runner.control_plane.verification._safe_mt5_init_with_retry") as init_mock:
                    result = verifier.verify(bundle)

        self.assertFalse(result["verified"])
        self.assertEqual(result["reason"], "missing_mt5_credentials")
        init_mock.assert_not_called()


if __name__ == "__main__":
    unittest.main()
