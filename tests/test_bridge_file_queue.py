from __future__ import annotations

import json
import threading
import time
import unittest
from tempfile import TemporaryDirectory
from pathlib import Path

from runner.app.bridge.file_queue_client import FileQueueBridgeClient
from runner.app.bridge.protocol import COMMAND_GET_ACCOUNT, COMMAND_PLACE_ORDER_DRY_RUN, BridgeCommand
from runner.app.shared.execution_bridge_files import write_json_atomic


class FileQueueBridgeClientTests(unittest.TestCase):
    def test_submit_and_wait_response(self) -> None:
        with TemporaryDirectory() as tmpdir:
            client = FileQueueBridgeClient(Path(tmpdir) / "bridge", poll_sec=0.01)
            command = BridgeCommand(
                command_type=COMMAND_GET_ACCOUNT,
                deployment_id="dep-01",
                account_login_expected=12345678,
                slot_id="slot_01",
                timeout_ms=1000,
            )
            request_path = client.submit(command)
            self.assertTrue(request_path.is_file())

            def responder() -> None:
                time.sleep(0.05)
                write_json_atomic(
                    client.folders.outbox / f"{command.command_id}.json",
                    {
                        "command_id": command.command_id,
                        "command_type": COMMAND_GET_ACCOUNT,
                        "accepted": True,
                        "status": "OK",
                        "account_login": 12345678,
                        "server": "DBGMarkets-Live",
                        "terminal_connected": True,
                        "bridge_ready": True,
                    },
                )

            thread = threading.Thread(target=responder)
            thread.start()
            response = client.wait_response(command.command_id, timeout_ms=1000)
            thread.join()
            self.assertTrue(response.accepted)
            self.assertEqual(response.account_login, 12345678)
            self.assertTrue(response.bridge_ready)

    def test_request_timeout_moves_request_to_failed(self) -> None:
        with TemporaryDirectory() as tmpdir:
            client = FileQueueBridgeClient(Path(tmpdir) / "bridge", poll_sec=0.01)
            command = BridgeCommand(
                command_type=COMMAND_GET_ACCOUNT,
                deployment_id="dep-01",
                account_login_expected=12345678,
                timeout_ms=100,
            )
            with self.assertRaisesRegex(TimeoutError, "bridge_response_timeout"):
                client.request(command)
            self.assertFalse(list(client.folders.inbox.glob("*.json")))
            self.assertTrue(list(client.folders.failed.glob("*.json")))

    def test_idempotency_cache_replays_duplicate_without_new_request(self) -> None:
        with TemporaryDirectory() as tmpdir:
            client = FileQueueBridgeClient(Path(tmpdir) / "bridge", poll_sec=0.01)
            client.ensure_folders()
            key = "dep-01:cmd-01"
            write_json_atomic(
                client._idempotency_path(key),
                {
                    "command_id": "cmd-01",
                    "command_type": COMMAND_PLACE_ORDER_DRY_RUN,
                    "accepted": True,
                    "status": "OK",
                    "payload": {"would_send": True},
                },
            )
            command = BridgeCommand(
                command_type=COMMAND_PLACE_ORDER_DRY_RUN,
                deployment_id="dep-01",
                account_login_expected=12345678,
                command_id="cmd-01",
                idempotency_key=key,
                symbol="XAUUSD",
                volume=0.01,
                timeout_ms=100,
            )
            response = client.request(command)
            self.assertTrue(response.accepted)
            self.assertTrue(response.duplicate)
            self.assertFalse(list(client.folders.inbox.glob("*.json")))


if __name__ == "__main__":
    unittest.main()
