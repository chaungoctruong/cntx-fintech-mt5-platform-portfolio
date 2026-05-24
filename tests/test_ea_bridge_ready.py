from __future__ import annotations

import json
import logging
import os
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from runner.mt5_executor.ea_bridge_runtime import (
    EAFileExecutionBridge,
    _resolve_attach_symbol,
    check_ea_bridge_ready_once,
    prepare_ea_bridge_slot,
)


class DummyEnv:
    def __init__(self, root: Path) -> None:
        self._root = root

    def execution_snapshots_dir(self) -> Path:
        path = self._root / "snapshots"
        path.mkdir(parents=True, exist_ok=True)
        return path

    def execution_requests_dir(self, slot_id: str) -> Path:
        path = self._root / "requests" / slot_id
        path.mkdir(parents=True, exist_ok=True)
        return path

    def execution_responses_dir(self, slot_id: str) -> Path:
        path = self._root / "responses" / slot_id
        path.mkdir(parents=True, exist_ok=True)
        return path

    def active_jobs_dir(self) -> Path:
        path = self._root / "active_jobs"
        path.mkdir(parents=True, exist_ok=True)
        return path


class SilentLog:
    def debug(self, *args, **kwargs) -> None:
        pass

    def info(self, *args, **kwargs) -> None:
        pass

    def warning(self, *args, **kwargs) -> None:
        pass

    def exception(self, *args, **kwargs) -> None:
        pass


class EABridgeReadyTests(unittest.TestCase):
    def _write_heartbeat(self, root: Path, *, stale: bool = False) -> Path:
        heartbeat_dir = root / "slot" / "MQL5" / "Files" / "CNTXBridge" / "runner-win-02_slot_01"
        heartbeat_dir.mkdir(parents=True, exist_ok=True)
        heartbeat_path = heartbeat_dir / "heartbeat.json"
        updated_at = int(time.time() - 60) if stale else int(time.time())
        heartbeat_path.write_text(
            json.dumps(
                {
                    "bridge_id": "runner-win-02_slot_01",
                    "status": "alive",
                    "updated_at": updated_at,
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
            self.assertLess(abs(snapshot["snapshot_written_at"] - time.time()), 5)
            self.assertLessEqual(snapshot["updated_at"], snapshot["snapshot_written_at"])
            self.assertEqual(snapshot["updated_at"], snapshot["heartbeat_at"])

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
            self.assertFalse((root / "snapshots" / "slot_01.json").exists())

    def test_bridge_refresh_does_not_make_stale_heartbeat_snapshot_fresh(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            heartbeat_path = self._write_heartbeat(root, stale=True)
            old_mtime = heartbeat_path.stat().st_mtime

            with patch.dict(
                os.environ,
                {
                    "RUNNER_ID": "runner-win-02",
                    "RUNNER_EA_BRIDGE_HEARTBEAT_STALE_SEC": "5",
                },
                clear=False,
            ):
                bridge = EAFileExecutionBridge(
                    DummyEnv(root),
                    slot_id="slot_01",
                    account_id="181",
                    log=SilentLog(),
                    slot_dir=str(root / "slot"),
                    terminal_path=str(root / "slot" / "terminal64.exe"),
                    deployment_id="789",
                )
                refreshed = bridge._refresh_snapshot_from_heartbeat()

            self.assertFalse(refreshed)
            snapshot = json.loads((root / "snapshots" / "slot_01.json").read_text(encoding="utf-8"))
            self.assertFalse(snapshot["bridge_available"])
            self.assertEqual(snapshot["bridge_reason"], "heartbeat_stale")
            self.assertAlmostEqual(snapshot["updated_at"], old_mtime, delta=0.5)
            self.assertGreater(snapshot["snapshot_written_at"], snapshot["updated_at"])

    def test_bridge_request_fails_fast_when_heartbeat_is_stale(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._write_heartbeat(root, stale=True)

            with patch.dict(
                os.environ,
                {
                    "RUNNER_ID": "runner-win-02",
                    "RUNNER_EA_BRIDGE_HEARTBEAT_STALE_SEC": "5",
                    "RUNNER_EA_BRIDGE_REQUEST_TIMEOUT_SEC": "30",
                },
                clear=False,
            ):
                bridge = EAFileExecutionBridge(
                    DummyEnv(root),
                    slot_id="slot_01",
                    account_id="181",
                    log=SilentLog(),
                    slot_dir=str(root / "slot"),
                    terminal_path=str(root / "slot" / "terminal64.exe"),
                    deployment_id="789",
                )
                started = time.monotonic()
                response = bridge._forward_to_ea({"request_id": "req-1", "command_type": "PLACE_ORDER"})
                elapsed = time.monotonic() - started

            self.assertLess(elapsed, 1.0)
            self.assertFalse(response["accepted"])
            self.assertEqual(response["reason"], "ea_bridge_heartbeat_stale")

    def test_backend_attach_symbol_overrides_node_default(self) -> None:
        with patch.dict(
            os.environ,
            {
                "EA_BRIDGE_ATTACH_SYMBOL": "XAUUSDm",
                "RUNNER_EA_BRIDGE_ATTACH_SYMBOL": "XAUUSDm",
            },
            clear=False,
        ):
            self.assertEqual(_resolve_attach_symbol("BTCUSDm"), "BTCUSDm")

    def test_node_attach_symbol_default_used_when_backend_omits_symbol(self) -> None:
        with patch.dict(os.environ, {"EA_BRIDGE_ATTACH_SYMBOL": "XAUUSDm"}, clear=False):
            self.assertEqual(_resolve_attach_symbol(""), "XAUUSDm")

    def test_prepare_ea_bridge_slot_deploys_ex5_only(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            source_dir = root / "labs" / "Experts" / "CNTX"
            source_dir.mkdir(parents=True)
            source_mq5 = source_dir / "CNTX_EABridge_Lab.mq5"
            source_ex5 = source_dir / "CNTX_EABridge_Lab.ex5"
            source_mq5.write_text("// source", encoding="utf-8")
            source_ex5.write_bytes(b"compiled")
            now = time.time()
            os.utime(source_mq5, (now - 10, now - 10))
            os.utime(source_ex5, (now, now))

            slot = root / "slot"
            (slot / "Config").mkdir(parents=True)
            config_path = slot / "Config" / "config.ini"
            config_path.write_text("[Common]\r\n", encoding="utf-16le")

            with patch.dict(os.environ, {"RUNNER_EA_BRIDGE_SOURCE_MQ5": str(source_mq5), "RUNNER_ID": "runner-win-02"}, clear=False):
                result = prepare_ea_bridge_slot(
                    slot_dir=str(slot),
                    config_path=str(config_path),
                    slot_id="slot_01",
                    log=SilentLog(),
                    attach_symbol="XAUUSDm",
                    attach_period="M1",
                )

            target_dir = slot / "MQL5" / "Experts" / "CNTX"
            self.assertTrue((target_dir / "CNTX_EABridge_Lab.ex5").is_file())
            self.assertFalse((target_dir / "CNTX_EABridge_Lab.mq5").exists())
            self.assertEqual(result["bridge_id"], "runner-win-02_slot_01")
            config_text = config_path.read_text(encoding="utf-16le", errors="ignore")
            self.assertIn("TradeHistory=0", config_text)
            self.assertIn("TradeLevels=0", config_text)
            self.assertIn("TradeLevelsDrag=0", config_text)

    def test_prepare_ea_bridge_slot_rejects_stale_ex5_without_copying_mq5(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            source_dir = root / "labs" / "Experts" / "CNTX"
            source_dir.mkdir(parents=True)
            source_mq5 = source_dir / "CNTX_EABridge_Lab.mq5"
            source_ex5 = source_dir / "CNTX_EABridge_Lab.ex5"
            source_mq5.write_text("// newer source", encoding="utf-8")
            source_ex5.write_bytes(b"old compiled")
            now = time.time()
            os.utime(source_ex5, (now - 20, now - 20))
            os.utime(source_mq5, (now, now))

            slot = root / "slot"
            (slot / "Config").mkdir(parents=True)
            config_path = slot / "Config" / "config.ini"
            config_path.write_text("[Common]\r\n", encoding="utf-16le")

            with patch.dict(os.environ, {"RUNNER_EA_BRIDGE_SOURCE_MQ5": str(source_mq5), "RUNNER_ID": "runner-win-02"}, clear=False):
                with self.assertRaisesRegex(RuntimeError, "ea_bridge_prebuilt_ex5_stale"):
                    prepare_ea_bridge_slot(
                        slot_dir=str(slot),
                        config_path=str(config_path),
                        slot_id="slot_01",
                        log=SilentLog(),
                    )

            target_dir = slot / "MQL5" / "Experts" / "CNTX"
            self.assertFalse((target_dir / "CNTX_EABridge_Lab.mq5").exists())
            self.assertFalse((target_dir / "CNTX_EABridge_Lab.ex5").exists())

    def test_ea_bridge_runtime_does_not_compile_inside_slot(self) -> None:
        source = Path("runner/mt5_executor/ea_bridge_runtime.py").read_text(encoding="utf-8")
        self.assertNotIn("MetaEditor64.exe", source)
        self.assertNotIn("subprocess.run", source)


if __name__ == "__main__":
    unittest.main()
