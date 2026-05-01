from __future__ import annotations

import json
import logging
import os
import io
import contextlib
import unittest
from tempfile import TemporaryDirectory
from pathlib import Path
from unittest.mock import patch

from runner.app.worker import bootstrap
from runner.app.worker.bot_runner.context import _StreamToLogger
from runner.app.worker.bot_runner import run_main, strategy
from runner.app.shared.terminal_ipc_lock import slot_terminal_ipc_lock, slot_terminal_lock_path
from tests.test_support import runner_test_env


class _FailingStream:
    def write(self, _text: str) -> int:
        raise RuntimeError("synthetic stream failure")

    def flush(self) -> None:
        return None


class WorkerBootstrapTests(unittest.TestCase):
    def test_job_requests_attached_terminal_when_flag_present(self) -> None:
        self.assertTrue(bootstrap._job_requests_attached_terminal({"attach_existing_terminal": True}))
        self.assertTrue(bootstrap._job_requests_attached_terminal({"already_initialized": True}))
        self.assertFalse(bootstrap._job_requests_attached_terminal({"attach_existing_terminal": False}))
        self.assertFalse(bootstrap._job_requests_attached_terminal({}))

    def test_release_preserves_fatal_active_job_for_slot_manager_diagnostics(self) -> None:
        with runner_test_env() as (env, _root):
            path = env.active_jobs_dir().resolve() / "29.json"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(
                json.dumps(
                    {
                        "profile_id": "29",
                        "slot_id": "slot_02",
                        "pid": os.getpid(),
                        "runtime_state": "fatal_strategy_load_failed",
                    }
                ),
                encoding="utf-8",
            )

            bootstrap._release_active_job_if_our_pid("29", "slot_02", env, logging.getLogger("worker-bootstrap-test"))

            self.assertTrue(path.is_file())

    def test_strategy_marks_active_job_running_with_worker_pid_not_parent_pid(self) -> None:
        with TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            path = root / "runner" / "app" / "storage" / "active_jobs" / "29.json"
            path.parent.mkdir(parents=True, exist_ok=True)
            worker_pid = os.getpid()
            path.write_text(
                json.dumps(
                    {
                        "profile_id": "29",
                        "slot_id": "slot_02",
                        "pid": worker_pid,
                        "runtime_state": "bootstrapping",
                    }
                ),
                encoding="utf-8",
            )

            with patch.object(strategy, "SPIDER_ROOT", str(root)), patch("os.getppid", return_value=999999):
                strategy._mark_active_job_running(
                    {"profile_id": "29", "slot_id": "slot_02", "terminal_path": "C:/slot/terminal64.exe"},
                    logging.getLogger("worker-bootstrap-test"),
                )

            data = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(data["runtime_state"], "running")
            self.assertEqual(data["pid"], worker_pid)
            self.assertGreater(float(data["updated_at"]), 0.0)

    def test_strategy_marks_interactive_active_job_running_with_launcher_pid_recorded(self) -> None:
        with TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            path = root / "runner" / "app" / "storage" / "active_jobs" / "29.json"
            path.parent.mkdir(parents=True, exist_ok=True)
            launcher_pid = 111111
            worker_pid = 222222
            path.write_text(
                json.dumps(
                    {
                        "profile_id": "29",
                        "slot_id": "slot_02",
                        "pid": launcher_pid,
                        "runtime_state": "bootstrapping_attached_terminal",
                        "attach_existing_terminal": True,
                        "already_initialized": True,
                    }
                ),
                encoding="utf-8",
            )

            with patch.object(strategy, "SPIDER_ROOT", str(root)), patch.object(strategy.os, "getpid", return_value=worker_pid):
                strategy._mark_active_job_running(
                    {"profile_id": "29", "slot_id": "slot_02", "terminal_path": "C:/slot/terminal64.exe"},
                    logging.getLogger("worker-bootstrap-test"),
                )

            data = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(data["runtime_state"], "running")
            self.assertEqual(data["pid"], launcher_pid)
            self.assertEqual(data["launcher_pid"], launcher_pid)
            self.assertEqual(data["runtime_worker_pid"], worker_pid)

    def test_strategy_rejects_stale_interactive_worker_owner_token(self) -> None:
        with TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            path = root / "runner" / "app" / "storage" / "active_jobs" / "29.json"
            path.parent.mkdir(parents=True, exist_ok=True)
            launcher_pid = 111111
            worker_pid = 222222
            path.write_text(
                json.dumps(
                    {
                        "profile_id": "29",
                        "slot_id": "slot_02",
                        "pid": launcher_pid,
                        "runtime_state": "bootstrapping_attached_terminal",
                        "attach_existing_terminal": True,
                        "already_initialized": True,
                        "runtime_owner_token": "new-token",
                        "runtime_generation": 2,
                    }
                ),
                encoding="utf-8",
            )

            with patch.object(strategy, "SPIDER_ROOT", str(root)), patch.object(strategy.os, "getpid", return_value=worker_pid):
                strategy._mark_active_job_running(
                    {
                        "profile_id": "29",
                        "slot_id": "slot_02",
                        "terminal_path": "C:/slot/terminal64.exe",
                        "runtime_owner_token": "old-token",
                        "runtime_generation": 1,
                    },
                    logging.getLogger("worker-bootstrap-test"),
                )

            data = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(data["runtime_state"], "bootstrapping_attached_terminal")
            self.assertNotIn("runtime_worker_pid", data)

    def test_run_main_update_allows_interactive_child_to_mark_fatal_without_stealing_launcher_pid(self) -> None:
        with runner_test_env() as (env, _root):
            path = env.active_jobs_dir().resolve() / "29.json"
            path.parent.mkdir(parents=True, exist_ok=True)
            launcher_pid = 111111
            worker_pid = 222222
            path.write_text(
                json.dumps(
                    {
                        "profile_id": "29",
                        "slot_id": "slot_02",
                        "pid": launcher_pid,
                        "runtime_state": "bootstrapping_attached_terminal",
                        "attach_existing_terminal": True,
                        "already_initialized": True,
                    }
                ),
                encoding="utf-8",
            )

            with patch.object(run_main, "_runner_env_storage", return_value=env), patch.object(run_main.os, "getpid", return_value=worker_pid):
                run_main._update_active_job(
                    "29",
                    logging.getLogger("worker-bootstrap-test"),
                    pid=0,
                    slot_id="slot_02",
                    runtime_state="fatal_login_error",
                    last_failure_reason="mt5_login_failed",
                )

            data = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(data["runtime_state"], "fatal_login_error")
            self.assertEqual(data["last_failure_reason"], "mt5_login_failed")
            self.assertEqual(data["pid"], launcher_pid)
            self.assertEqual(data["launcher_pid"], launcher_pid)
            self.assertEqual(data["runtime_worker_pid"], worker_pid)

    def test_strategy_stream_does_not_recursively_log_logging_internal_errors(self) -> None:
        logger = logging.getLogger("strategy-stream-recursion-test")
        logger.handlers.clear()
        logger.propagate = False
        logger.setLevel(logging.INFO)
        logger.addHandler(logging.StreamHandler(_FailingStream()))
        fallback = io.StringIO()
        stream = _StreamToLogger(logger, "error", fallback=fallback)

        with contextlib.redirect_stderr(stream):
            stream.write("trigger handler failure\n")

        fallback_text = fallback.getvalue()
        self.assertIn("--- Logging error ---", fallback_text)
        self.assertNotIn("[STRATEGY] --- Logging error ---", fallback_text)
        self.assertLess(fallback_text.count("--- Logging error ---"), 3)

    def test_slot_terminal_ipc_lock_is_reentrant_for_same_worker_pid(self) -> None:
        with runner_test_env() as (env, _root):
            with slot_terminal_ipc_lock(env, "slot_02", terminal_path="C:/slot_02/terminal64.exe") as outer:
                with slot_terminal_ipc_lock(env, "slot_02", terminal_path="C:/slot_02/terminal64.exe") as inner:
                    self.assertEqual(outer, inner)
                    self.assertTrue(slot_terminal_lock_path(env, "slot_02").is_file())

            self.assertFalse(slot_terminal_lock_path(env, "slot_02").exists())


if __name__ == "__main__":
    unittest.main()
