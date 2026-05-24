from __future__ import annotations

import logging
import os
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from runner.app.worker.bot_runner.events import _login_slot_reason, _normalize_error_reason
from runner.app.worker.bot_runner.mt5_core import (
    _terminal_log_early_exit_reason,
    _terminal_log_ready_flags,
    _wait_for_terminal_log_ready,
    classify_terminal_log_failure_reason,
)


class MT5TerminalLogFailFastTests(unittest.TestCase):
    def test_invalid_account_log_is_stable_failure_reason(self) -> None:
        text = "QL\t2\t19:41:19.423\tNetwork\t'463443660': authorization on Exness-MT5Trial17 failed (Invalid account)"
        flags = _terminal_log_ready_flags(
            text,
            login_text="463443660",
            server_text="Exness-MT5Trial17",
            allow_auth_only_ready=True,
        )

        self.assertEqual(classify_terminal_log_failure_reason(text, flags), "mt5_invalid_account")
        self.assertEqual(_terminal_log_early_exit_reason(text, flags), "mt5_invalid_account")

    def test_ready_log_does_not_fail_from_auth_classifier(self) -> None:
        text = "AA\t0\t19:41:19.423\tNetwork\t'463443660': authorized on Exness-MT5Trial17"
        flags = _terminal_log_ready_flags(
            text,
            login_text="463443660",
            server_text="Exness-MT5Trial17",
            allow_auth_only_ready=True,
        )

        self.assertEqual(classify_terminal_log_failure_reason(text, flags), "")
        self.assertEqual(_terminal_log_early_exit_reason(text, flags), "")

    def test_wait_for_terminal_log_ready_fails_fast_on_invalid_account(self) -> None:
        with TemporaryDirectory() as tmp_dir:
            slot_dir = Path(tmp_dir) / "slot_01"
            logs_dir = slot_dir / "logs"
            logs_dir.mkdir(parents=True)
            (logs_dir / "20260520.log").write_text(
                "QL\t2\t19:41:19.423\tNetwork\t'463443660': authorization on Exness-MT5Trial17 failed (Invalid account)\n",
                encoding="utf-8",
            )

            started_at = time.monotonic()
            with patch.dict(
                os.environ,
                {
                    "MT5_LOG_READY_TIMEOUT_SEC": "30",
                    "MT5_LOG_READY_SETTLE_SEC": "0",
                    "MT5_LOG_READY_BACKTRACK_BYTES": "4096",
                },
                clear=False,
            ):
                ready = _wait_for_terminal_log_ready(
                    str(slot_dir),
                    logging.getLogger("test_mt5_terminal_log_fail_fast"),
                    login="463443660",
                    server="Exness-MT5Trial17",
                    cursor=(None, 0),
                )

            self.assertFalse(ready)
            self.assertLess(time.monotonic() - started_at, 1.0)

    def test_login_slot_event_reason_stays_auth_failed_for_ui(self) -> None:
        self.assertEqual(_normalize_error_reason("mt5_invalid_account"), "mt5_invalid_account")
        self.assertEqual(_login_slot_reason("mt5_invalid_account"), "mt5_auth_failed")


if __name__ == "__main__":
    unittest.main()
