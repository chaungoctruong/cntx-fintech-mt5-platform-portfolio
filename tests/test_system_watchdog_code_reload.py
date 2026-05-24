from __future__ import annotations

import json
import logging
import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from runner import system_watchdog


class SystemWatchdogCodeReloadTests(unittest.TestCase):
    def test_reload_request_debounces_and_records_processed_state(self) -> None:
        with TemporaryDirectory() as tmp_dir:
            request_path = Path(tmp_dir) / "reload.request.json"
            state_path = Path(tmp_dir) / "reload.state.json"
            request_path.write_text(
                json.dumps({"request_id": "req-1", "reason": "unit_test"}),
                encoding="utf-8",
            )
            env = {
                "RUNNER_CODE_RELOAD_ENABLED": "1",
                "RUNNER_CODE_RELOAD_REQUEST_PATH": str(request_path),
                "RUNNER_CODE_RELOAD_STATE_PATH": str(state_path),
                "RUNNER_CODE_RELOAD_DEBOUNCE_SEC": "0",
            }
            with patch.dict(os.environ, env, clear=False):
                pending, ready = system_watchdog._reload_request_ready(
                    log=logging.getLogger("test"),
                    pending=None,
                    processed_request_id="",
                )
                self.assertIsNotNone(pending)
                self.assertIsNone(ready)

                pending, ready = system_watchdog._reload_request_ready(
                    log=logging.getLogger("test"),
                    pending=pending,
                    processed_request_id="",
                )
                self.assertIsNone(pending)
                self.assertIsNotNone(ready)
                assert ready is not None
                self.assertEqual(ready["request_id"], "req-1")

                system_watchdog._record_code_reload_processed(ready, ok=True)

                state = json.loads(state_path.read_text(encoding="utf-8"))
                self.assertEqual(state["last_request_id"], "req-1")
                self.assertTrue(state["last_ok"])

                pending, ready = system_watchdog._reload_request_ready(
                    log=logging.getLogger("test"),
                    pending=None,
                    processed_request_id="req-1",
                )
                self.assertIsNone(pending)
                self.assertIsNone(ready)

    def test_reload_request_can_be_disabled(self) -> None:
        with TemporaryDirectory() as tmp_dir:
            request_path = Path(tmp_dir) / "reload.request.json"
            request_path.write_text(json.dumps({"request_id": "req-2"}), encoding="utf-8")
            env = {
                "RUNNER_CODE_RELOAD_ENABLED": "0",
                "RUNNER_CODE_RELOAD_REQUEST_PATH": str(request_path),
            }
            with patch.dict(os.environ, env, clear=False):
                pending, ready = system_watchdog._reload_request_ready(
                    log=logging.getLogger("test"),
                    pending=None,
                    processed_request_id="",
                )
                self.assertIsNone(pending)
                self.assertIsNone(ready)


if __name__ == "__main__":
    unittest.main()
