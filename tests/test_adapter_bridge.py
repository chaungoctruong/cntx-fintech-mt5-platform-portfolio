from __future__ import annotations

import os
import subprocess
import sys
import time
import unittest
import json
from pathlib import Path
from unittest.mock import patch

from runner.mt5_adapter.base import MT5SlotSession
from runner.mt5_adapter.worker_managed import WorkerManagedMT5Adapter
from tests.test_support import runner_test_env


def _wait_for_path_unlocked(path: Path, timeout_sec: float = 2.0) -> None:
    deadline = time.monotonic() + timeout_sec
    while path.exists() and time.monotonic() < deadline:
        probe = path.with_name(f"{path.name}.unlock_probe")
        try:
            path.rename(probe)
            probe.rename(path)
            return
        except OSError:
            time.sleep(0.05)


class AdapterBridgeTests(unittest.TestCase):
    def test_mock_slot_adapter_worker_handles_order_lifecycle(self) -> None:
        repo_root = Path(__file__).resolve().parents[1]
        app_dir = repo_root / "runner" / "app"
        with runner_test_env() as (env, _root):
            proc = subprocess.Popen(
                [
                    sys.executable,
                    "-m",
                    "worker.slot_adapter_worker",
                    "slot_01",
                    "acc-bridge",
                    "C:/mock/slot_01/terminal64.exe",
                    "--mode",
                    "mock",
                ],
                cwd=str(app_dir),
                env=os.environ.copy(),
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            adapter = WorkerManagedMT5Adapter(env)
            session = MT5SlotSession(
                slot_id="slot_01",
                terminal_path="C:/mock/slot_01/terminal64.exe",
                worker_pid=1111,
                account_id="acc-bridge",
                deployment_id="dep-bridge",
                binding_snapshot={"login": "1001", "server": "Exness-MT5"},
            )
            try:
                time.sleep(0.4)
                placed = adapter.place_order(
                    session,
                    {
                        "symbol": "EURUSD",
                        "volume": 0.1,
                        "type": "buy",
                        "price": 1.2345,
                        "sl": 1.22,
                        "tp": 1.25,
                    },
                )
                self.assertTrue(placed.accepted)
                ticket = int(placed.payload["ticket"])

                modified = adapter.modify_order(session, {"position": ticket, "sl": 1.225, "tp": 1.255})
                self.assertTrue(modified.accepted)

                snapshot = adapter.sync_state(session)
                self.assertEqual(len(snapshot["positions"]), 1)
                self.assertEqual(len(snapshot["orders"]), 1)
                self.assertEqual(snapshot["last_execution"]["command_type"], "MODIFY_ORDER")
                self.assertEqual(snapshot["last_execution"]["event_type"], "RUNTIME_LOG")

                closed = adapter.close_order(session, {"position": ticket})
                self.assertTrue(closed.accepted)

                snapshot_after = adapter.sync_state(session)
                self.assertEqual(snapshot_after["positions"], [])
                self.assertEqual(snapshot_after["orders"], [])
                self.assertEqual(snapshot_after["last_execution"]["command_type"], "CLOSE_ORDER")
                self.assertEqual(snapshot_after["last_execution"]["event_type"], "ORDER_FILLED")
            finally:
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=5)
                _wait_for_path_unlocked(env.logs_dir / "slots" / "slot_01.log")

    def test_sync_state_fails_closed_when_bridge_unavailable(self) -> None:
        with runner_test_env() as (env, _root):
            adapter = WorkerManagedMT5Adapter(env)
            session = MT5SlotSession(
                slot_id="slot_09",
                terminal_path="C:/mock/slot_09/terminal64.exe",
                worker_pid=2222,
                account_id="acc-fallback",
                deployment_id="dep-fallback",
                binding_snapshot={"login": "1009", "server": "Exness-MT5"},
            )
            with patch.object(adapter._bridge, "request", side_effect=TimeoutError("bridge_unavailable")):
                snapshot = adapter.sync_state(session)

            self.assertEqual(snapshot["positions"], [])
            self.assertEqual(snapshot["orders"], [])
            self.assertEqual(snapshot["account_login"], "1009")
            self.assertEqual(snapshot["server"], "Exness-MT5")
            self.assertFalse(snapshot["bridge_available"])
            self.assertEqual(snapshot["bridge_error"], "bridge_unavailable")

    def test_sync_state_uses_last_persisted_snapshot_on_bridge_timeout(self) -> None:
        with runner_test_env() as (env, _root):
            adapter = WorkerManagedMT5Adapter(env)
            session = MT5SlotSession(
                slot_id="slot_02",
                terminal_path="C:/mock/slot_02/terminal64.exe",
                worker_pid=2222,
                account_id="acc-last-snapshot",
                deployment_id="dep-last-snapshot",
                binding_snapshot={"login": "1002", "server": "Exness-MT5"},
            )
            snapshot_path = env.execution_snapshots_dir() / "slot_02.json"
            snapshot_path.write_text(
                json.dumps(
                    {
                        "positions": [{"ticket": 1}],
                        "orders": [{"ticket": 2}],
                        "bridge_available": True,
                        "slot_adapter_ready": True,
                        "server": "Persisted-Server",
                    }
                ),
                encoding="utf-8",
            )
            with patch.object(adapter._bridge, "request", side_effect=TimeoutError("bridge_timeout")):
                snapshot = adapter.sync_state(session)

            self.assertEqual(snapshot["positions"], [{"ticket": 1}])
            self.assertEqual(snapshot["orders"], [{"ticket": 2}])
            self.assertEqual(snapshot["server"], "Persisted-Server")
            self.assertFalse(snapshot["bridge_available"])
            self.assertEqual(snapshot["bridge_error"], "bridge_timeout")


if __name__ == "__main__":
    unittest.main()
