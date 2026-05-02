from __future__ import annotations

import json
import tempfile
import threading
import time
import unittest
from pathlib import Path

from runner.mt5_side_bridge import MT5SideBridgeClient, bridge_root_for_slot
from runner.tools.install_mt5_side_bridge import install_bridge


class MT5SideBridgeTests(unittest.TestCase):
    def test_bridge_root_uses_slot_mql5_files_sandbox(self) -> None:
        root = bridge_root_for_slot("C:/runner/slots/slot_01")
        self.assertEqual(str(root).replace("\\", "/"), "C:/runner/slots/slot_01/MQL5/Files/CNTxBridge")

    def test_file_queue_request_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            slot_dir = Path(tmp) / "slot_01"
            client = MT5SideBridgeClient(slot_dir, timeout_sec=2.0, poll_sec=0.05)
            client.ensure_dirs()

            def responder() -> None:
                deadline = time.time() + 2.0
                while time.time() < deadline:
                    requests = list(client.requests_dir.glob("*.json"))
                    if requests:
                        request = json.loads(requests[0].read_text(encoding="utf-8"))
                        response = {
                            "schema_version": 1,
                            "slot_id": request["slot_id"],
                            "command_id": request["command_id"],
                            "idempotency_key": request["idempotency_key"],
                            "accepted": True,
                            "reason": "ok",
                            "account_login": "100002",
                            "server": "DBGMarkets-Live",
                            "payload": {
                                "login": "100002",
                                "server": "DBGMarkets-Live",
                            },
                        }
                        (client.responses_dir / (request["command_id"] + ".json")).write_text(
                            json.dumps(response),
                            encoding="utf-8",
                        )
                        requests[0].unlink()
                        return
                    time.sleep(0.02)

            thread = threading.Thread(target=responder)
            thread.start()
            try:
                response = client.request(
                    "GET_ACCOUNT",
                    slot_id="slot_01",
                    expected_login="100002",
                    expected_server="DBGMarkets-Live",
                )
            finally:
                thread.join(timeout=2.0)

            self.assertTrue(response.accepted)
            self.assertEqual(response.account_login, "100002")
            self.assertEqual(response.server, "DBGMarkets-Live")

    def test_secret_keys_are_rejected_before_write(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            slot_dir = Path(tmp) / "slot_01"
            client = MT5SideBridgeClient(slot_dir, timeout_sec=0.2, poll_sec=0.05)
            with self.assertRaisesRegex(ValueError, "bridge_payload_contains_secret_key"):
                client.request(
                    "GET_ACCOUNT",
                    slot_id="slot_01",
                    payload={"password": "must-not-be-sent"},
                )
            self.assertFalse(client.requests_dir.exists())

    def test_install_bridge_creates_ea_and_queue_dirs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            slot_dir = Path(tmp) / "slot_01"
            slot_dir.mkdir()
            (slot_dir / "terminal64.exe").write_text("terminal", encoding="utf-8")

            result = install_bridge(slot_dir)

            self.assertFalse(result["dry_run"])
            self.assertTrue((slot_dir / "MQL5" / "Experts" / "CNTxLabs" / "CNTxMT5Bridge.mq5").is_file())
            self.assertTrue((slot_dir / "MQL5" / "Files" / "CNTxBridge" / "requests").is_dir())
            manifest = json.loads((slot_dir / "MQL5" / "Files" / "CNTxBridge" / "bridge_manifest.json").read_text(encoding="utf-8"))
            self.assertFalse(manifest["live_order_enabled"])
            self.assertFalse(manifest["contains_plaintext_secret"])


if __name__ == "__main__":
    unittest.main()
