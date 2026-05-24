from __future__ import annotations

import json
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from runner.monitoring.mt5_liveness import MT5LivenessState, MT5TerminalLivenessWatchdog


class DummyEnv:
    heartbeat_sec = 10
    mt5_boot_timeout_sec = 45

    def __init__(self, root: Path) -> None:
        self._root = root

    def active_jobs_dir(self) -> Path:
        path = self._root / "active_jobs"
        path.mkdir(parents=True, exist_ok=True)
        return path

    def execution_snapshots_dir(self) -> Path:
        path = self._root / "execution_snapshots"
        path.mkdir(parents=True, exist_ok=True)
        return path


class AliveProbe:
    def pid_alive(self, pid: int | None) -> bool:
        return bool(pid)

    def executable_running(self, executable_path: str) -> bool:
        return bool(executable_path)


def _write_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload), encoding="utf-8")


class EABridgeLivenessTests(unittest.TestCase):
    def _write_active_job(self, root: Path, *, now: float) -> None:
        _write_json(
            root / "active_jobs" / "181.json",
            {
                "account_id": "181",
                "deployment_id": "789",
                "slot_id": "slot_01",
                "runtime_state": "running",
                "pid": 1234,
                "terminal_path": str(root / "slot_01" / "terminal64.exe"),
                "updated_at": now,
            },
        )

    def test_ea_bridge_stale_snapshot_requires_full_recycle(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            now = time.time()
            self._write_active_job(root, now=now)
            _write_json(
                root / "execution_snapshots" / "slot_01.json",
                {
                    "slot_id": "slot_01",
                    "account_id": "181",
                    "deployment_id": "789",
                    "mode": "ea_file_bridge",
                    "updated_at": now,
                    "terminal_running": True,
                    "bridge_available": False,
                    "slot_adapter_ready": False,
                    "bridge_reason": "heartbeat_stale",
                },
            )

            report = MT5TerminalLivenessWatchdog(
                DummyEnv(root),
                process_probe=AliveProbe(),
                now_fn=lambda: now,
            ).inspect_slot("slot_01", account_id="181", deployment_id="789")

            self.assertEqual(report.state, MT5LivenessState.BROKEN)
            self.assertEqual(report.reason, "ea_bridge_heartbeat_stale")
            self.assertTrue(report.should_recycle)
            self.assertEqual(report.recycle.scope, "deployment")

    def test_healthy_ea_bridge_snapshot_stays_healthy(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            now = time.time()
            self._write_active_job(root, now=now)
            _write_json(
                root / "execution_snapshots" / "slot_01.json",
                {
                    "slot_id": "slot_01",
                    "account_id": "181",
                    "deployment_id": "789",
                    "mode": "ea_file_bridge",
                    "updated_at": now,
                    "terminal_running": True,
                    "bridge_available": True,
                    "slot_adapter_ready": True,
                },
            )

            report = MT5TerminalLivenessWatchdog(
                DummyEnv(root),
                process_probe=AliveProbe(),
                now_fn=lambda: now,
            ).inspect_slot("slot_01", account_id="181", deployment_id="789")

            self.assertEqual(report.state, MT5LivenessState.HEALTHY)
            self.assertFalse(report.should_recycle)


if __name__ == "__main__":
    unittest.main()
