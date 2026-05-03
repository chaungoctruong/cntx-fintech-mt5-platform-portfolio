from __future__ import annotations

import unittest
from unittest.mock import patch

from runner.app.orchestrator import process_manager


class ProcessManagerStopTests(unittest.TestCase):
    def test_windows_fallback_kills_only_worker_pid_not_process_tree(self) -> None:
        with (
            patch.object(process_manager, "psutil", None),
            patch.object(process_manager.os, "name", "nt"),
            patch.object(process_manager.subprocess, "run") as run_mock,
        ):
            process_manager.terminate_worker(12345)

        run_mock.assert_called_once()
        args = run_mock.call_args.args[0]
        self.assertEqual(args, ["taskkill", "/F", "/PID", "12345"])
        self.assertNotIn("/T", args)


if __name__ == "__main__":
    unittest.main()
