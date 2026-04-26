from __future__ import annotations

import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from runner.app.interactive_verification_handoff import (
    clear_verification_request,
    clear_verification_response,
    list_pending_verification_requests,
    load_verification_response,
    write_verification_request,
    write_verification_response,
)
from runner.app import interactive_verification_handoff as handoff
from runner.app.shared.config import RunnerEnv
from tests.test_support import runner_test_env


class InteractiveVerificationHandoffTests(unittest.TestCase):
    def test_runner_env_defaults_verification_handoff_to_interactive_mt5_flag(self) -> None:
        with TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            (root / "templates").mkdir(parents=True, exist_ok=True)
            env_patch = {
                "NODE_ID": "test-node",
                "TEMPLATES_ROOT": str((root / "templates").resolve()),
                "RUNNER_STORAGE_DIR": str((root / "storage").resolve()),
                "RUNNER_LOGS_DIR": str((root / "logs").resolve()),
                "MT5_MAX_INSTANCES": "4",
                "MAX_SLOTS": "4",
                "WARM_POOL_SIZE": "0",
                "FORCE_COLD_START": "1",
                "RUNNER_PROFILE_CLASS": "normal",
                "RUNNER_VERIFICATION_SUBPROCESS_ENABLED": "0",
                "INTERACTIVE_MT5_HANDOFF_ENABLED": "1",
            }
            with patch.dict(os.environ, env_patch, clear=False):
                env = RunnerEnv()

            self.assertTrue(env.interactive_mt5_handoff_enabled)
            self.assertTrue(env.interactive_verification_handoff_enabled)

    def test_request_roundtrip_persists_job_bundle(self) -> None:
        with runner_test_env() as (env, _root):
            payload = write_verification_request(
                env,
                "job-501",
                slot_id="slot-01",
                account_id="101",
                trace_id="trace-501",
                bundle={"account_id": "101", "slot_id": "slot-01"},
            )
            pending = list_pending_verification_requests(env)

        self.assertEqual(payload["job_id"], "job-501")
        self.assertIn("job-501", pending)
        self.assertEqual(pending["job-501"]["bundle"]["slot_id"], "slot-01")

    def test_response_roundtrip_persists_result(self) -> None:
        with runner_test_env() as (env, _root):
            write_verification_response(
                env,
                "job-777",
                accepted=True,
                result={"verified": False, "reason": "terminal_initialize_failed:-10001:IPC send failed"},
                current_session_id=2,
                target_session_id=2,
            )
            response = load_verification_response(env, "job-777")

        self.assertTrue(response["accepted"])
        self.assertFalse(response["result"]["verified"])
        self.assertEqual(response["current_session_id"], 2)

    def test_write_request_retries_when_windows_temporarily_locks_target(self) -> None:
        with runner_test_env() as (env, _root):
            target = handoff.request_path(env, "job-retry")
            original_replace = Path.replace
            calls = {"count": 0}

            def flaky_replace(path: Path, target_path: Path) -> Path:
                if Path(target_path) == target and calls["count"] < 2:
                    calls["count"] += 1
                    raise OSError(32, "file in use", str(target_path))
                return original_replace(path, target_path)

            with patch.object(Path, "replace", flaky_replace):
                payload = write_verification_request(
                    env,
                    "job-retry",
                    slot_id="slot-02",
                    account_id="202",
                    bundle={"account_id": "202"},
                )
            pending = list_pending_verification_requests(env)

        self.assertEqual(payload["job_id"], "job-retry")
        self.assertEqual(calls["count"], 2)
        self.assertIn("job-retry", pending)

    def test_clear_helpers_remove_request_and_response(self) -> None:
        with runner_test_env() as (env, _root):
            write_verification_request(env, "job-clear", slot_id="slot-02", account_id="202")
            write_verification_response(env, "job-clear", accepted=False, error="warm_guard_paused")
            self.assertIn("job-clear", list_pending_verification_requests(env))
            self.assertTrue(load_verification_response(env, "job-clear"))

            clear_verification_request(env, "job-clear")
            clear_verification_response(env, "job-clear")

            self.assertNotIn("job-clear", list_pending_verification_requests(env))
            self.assertEqual(load_verification_response(env, "job-clear"), {})

    def test_clear_helpers_do_not_raise_when_windows_temporarily_locks_file(self) -> None:
        with runner_test_env() as (env, _root):
            write_verification_request(env, "job-locked", slot_id="slot-02", account_id="202")
            write_verification_response(env, "job-locked", accepted=False, error="warm_guard_paused")

            with patch("runner.app.interactive_verification_handoff._unlink_json", return_value=False):
                self.assertFalse(clear_verification_request(env, "job-locked"))
                self.assertFalse(clear_verification_response(env, "job-locked"))


if __name__ == "__main__":
    unittest.main()
