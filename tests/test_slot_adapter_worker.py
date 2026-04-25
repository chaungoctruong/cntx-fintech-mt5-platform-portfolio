from __future__ import annotations

import json
import logging
import unittest
from unittest.mock import patch

import runner.app.worker.slot_adapter_worker as adapter_module
from tests.test_support import runner_test_env


class FakeMT5:
    def __init__(self) -> None:
        self.initialize_calls: list[dict[str, object]] = []

    def initialize(self, **kwargs):
        self.initialize_calls.append(dict(kwargs))
        return True

    def last_error(self):
        return (-10001, "IPC send failed")


class SlotAdapterWorkerTests(unittest.TestCase):
    def _build_worker(self, env) -> adapter_module.SlotAdapterWorker:
        return adapter_module.SlotAdapterWorker(
            env,
            "slot_01",
            "acc-01",
            "C:/mock/slot_01/terminal64.exe",
            mode="auto",
            log=logging.getLogger("slot-adapter-worker-test"),
        )

    def test_sync_state_fails_closed_when_attached_terminal_session_is_blocked(self) -> None:
        with runner_test_env(
            extra_env={
                "RUNNER_ATTACH_EXISTING_TERMINAL": "1",
                "RUNNER_REQUIRE_INTERACTIVE_MT5_SESSION": "1",
                "RUNNER_MT5_TARGET_SESSION_ID": "2",
            }
        ) as (env, _root):
            worker = self._build_worker(env)
            fake_mt5 = FakeMT5()

            with (
                patch.object(adapter_module, "mt5", fake_mt5),
                patch.object(adapter_module, "_current_process_session_id", return_value=0),
                patch.object(adapter_module, "_session_is_allowed", return_value=False),
            ):
                accepted, reason, payload = worker.handle({"command_type": "SYNC_STATE", "payload": {}})

            self.assertFalse(accepted)
            self.assertEqual(fake_mt5.initialize_calls, [])
            self.assertEqual(reason, "interactive_session_required_for_mt5_adapter")
            self.assertFalse(payload["bridge_available"])
            self.assertFalse(payload["slot_adapter_ready"])
            self.assertEqual(payload["reason"], "interactive_session_required_for_mt5_adapter")

    def test_place_order_rejects_instead_of_falling_back_to_mock_when_real_mt5_is_blocked(self) -> None:
        with runner_test_env(
            extra_env={
                "RUNNER_ATTACH_EXISTING_TERMINAL": "1",
                "RUNNER_REQUIRE_INTERACTIVE_MT5_SESSION": "1",
                "RUNNER_MT5_TARGET_SESSION_ID": "2",
            }
        ) as (env, _root):
            worker = self._build_worker(env)
            fake_mt5 = FakeMT5()

            with (
                patch.object(adapter_module, "mt5", fake_mt5),
                patch.object(adapter_module, "_current_process_session_id", return_value=0),
                patch.object(adapter_module, "_session_is_allowed", return_value=False),
            ):
                accepted, reason, payload = worker.handle(
                    {
                        "command_type": "PLACE_ORDER",
                        "request_id": "req-1",
                        "payload": {"symbol": "EURUSD", "volume": 0.1, "type": "buy"},
                    }
                )

            self.assertFalse(accepted)
            self.assertEqual(reason, "interactive_session_required_for_mt5_adapter")
            self.assertEqual(payload, {})
            self.assertEqual(fake_mt5.initialize_calls, [])
            self.assertEqual(worker._mock_positions, [])
            self.assertEqual(worker._mock_orders, [])

            snapshot = json.loads(worker.snapshot_path.read_text(encoding="utf-8"))
            self.assertEqual(snapshot["positions"], [])
            self.assertEqual(snapshot["orders"], [])
            self.assertFalse(snapshot["last_execution"]["accepted"])
            self.assertEqual(snapshot["last_execution"]["reason"], "interactive_session_required_for_mt5_adapter")


if __name__ == "__main__":
    unittest.main()
