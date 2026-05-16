from __future__ import annotations

import json
import logging
import os
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from runner.app.worker.bot_runner.ea_bridge_runtime import check_ea_bridge_ready_once


class DummyEnv:
    def __init__(self, root: Path) -> None:
        self._root = root

    def execution_snapshots_dir(self) -> Path:
        path = self._root / "snapshots"
        path.mkdir(parents=True, exist_ok=True)
        return path


class EABridgeReadyTests(unittest.TestCase):
    def _write_heartbeat(self, root: Path, *, stale: bool = False) -> Path:
        heartbeat_dir = root / "slot" / "MQL5" / "Files" / "CNTXBridge" / "runner-win-02_slot_01"
        heartbeat_dir.mkdir(parents=True, exist_ok=True)
        heartbeat_path = heartbeat_dir / "heartbeat.json"
        heartbeat_path.write_text(
            json.dumps(
                {
                    "bridge_id": "runner-win-02_slot_01",
                    "status": "alive",
                    "updated_at": int(time.time()),
                    "positions": [],
                    "account": {
                        "login": 5205028,
                        "server": "DBGMarkets-Live",
                        "terminal_connected": True,
                        "terminal_trade_allowed": True,
                        "mql_trade_allowed": True,
                    },
                }
            ),
            encoding="utf-8",
        )
        if stale:
            old = time.time() - 60
            os.utime(heartbeat_path, (old, old))
        return heartbeat_path

    def test_heartbeat_ready_writes_snapshot(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._write_heartbeat(root)

            with patch.dict(os.environ, {"RUNNER_ID": "runner-win-02"}, clear=False):
                ready, reason = check_ea_bridge_ready_once(
                    env=DummyEnv(root),
                    slot_dir=str(root / "slot"),
                    slot_id="slot_01",
                    account_id="181",
                    expected_login=5205028,
                    expected_server="DBGMarkets-Live",
                    deployment_id="789",
                    terminal_path=str(root / "slot" / "terminal64.exe"),
                    min_mtime=time.time() - 5,
                    log=logging.getLogger("test_ea_bridge_ready"),
                )

            self.assertTrue(ready)
            self.assertEqual(reason, "ready")
            snapshot = json.loads((root / "snapshots" / "slot_01.json").read_text(encoding="utf-8"))
            self.assertEqual(snapshot["account_id"], "181")
            self.assertEqual(snapshot["deployment_id"], "789")
            self.assertTrue(snapshot["bridge_available"])

    def test_stale_heartbeat_is_not_ready(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._write_heartbeat(root, stale=True)

            with patch.dict(os.environ, {"RUNNER_ID": "runner-win-02"}, clear=False):
                ready, reason = check_ea_bridge_ready_once(
                    env=DummyEnv(root),
                    slot_dir=str(root / "slot"),
                    slot_id="slot_01",
                    account_id="181",
                    expected_login=5205028,
                    expected_server="DBGMarkets-Live",
                    min_mtime=time.time() - 5,
                )

            self.assertFalse(ready)
            self.assertEqual(reason, "heartbeat_stale")


if __name__ == "__main__":
    unittest.main()
