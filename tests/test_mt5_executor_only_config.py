from __future__ import annotations

import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from runner.app.worker.mt5_surgeon import patch_terminal_ini, write_config_ini


def _read_utf16(path: Path) -> str:
    return path.read_text(encoding="utf-16le", errors="ignore")


class MT5ExecutorOnlyConfigTest(unittest.TestCase):
    def test_write_config_ini_keeps_executor_lightweight_and_dll_off(self) -> None:
        with TemporaryDirectory() as tmp:
            slot = Path(tmp) / "slot_01"
            terminal = slot / "terminal64.exe"
            terminal.parent.mkdir(parents=True)
            terminal.touch()

            with patch.dict(
                os.environ,
                {
                    "MT5_ACTIVE_OBSERVATION_UI_ENABLED": "0",
                    "MT5_CHART_MAX_BARS": "500",
                    "MT5_ALLOW_DLL_IMPORT": "0",
                },
                clear=False,
            ):
                write_config_ini(
                    terminal_path=str(terminal),
                    login=123456,
                    password="secret",
                    server="Broker-Live",
                    warm_mode=False,
                )

            text = _read_utf16(slot / "config" / "config.ini")
            self.assertIn("MaxBars=500", text)
            self.assertIn("ChartHistory=0", text)
            self.assertIn("ChartData=0", text)
            self.assertIn("PreloadCharts=0", text)
            self.assertIn("TradeHistory=0", text)
            self.assertIn("TradeLevels=0", text)
            self.assertIn("TradeLevelsDrag=0", text)
            self.assertIn("ExpertsEnable=1", text)
            self.assertIn("AllowLiveTrading=1", text)
            self.assertIn("AllowDllImport=0", text)

    def test_patch_terminal_ini_turns_off_dll_without_disabling_ea(self) -> None:
        with TemporaryDirectory() as tmp:
            slot = Path(tmp) / "slot_01"
            config_dir = slot / "config"
            config_dir.mkdir(parents=True)
            terminal = slot / "terminal64.exe"
            terminal.touch()
            (config_dir / "terminal.ini").write_text(
                "[Experts]\r\nEnabled=1\r\nAllowLiveTrading=1\r\nExpertsEnable=1\r\nAllowDllImport=1\r\n"
                "[Charts]\r\nMaxBars=100000\r\nChartHistory=1\r\nChartData=1\r\n",
                encoding="utf-16le",
            )

            with patch.dict(
                os.environ,
                {
                    "MT5_ACTIVE_OBSERVATION_UI_ENABLED": "0",
                    "MT5_CHART_MAX_BARS": "500",
                    "MT5_ALLOW_DLL_IMPORT": "0",
                },
                clear=False,
            ):
                patch_terminal_ini(str(terminal), warm_mode=False)

            text = _read_utf16(config_dir / "terminal.ini")
            self.assertIn("Enabled=1", text)
            self.assertIn("ExpertsEnable=1", text)
            self.assertIn("AllowLiveTrading=1", text)
            self.assertIn("AllowDllImport=0", text)
            self.assertIn("MaxBars=500", text)
            self.assertIn("ChartHistory=0", text)
            self.assertIn("ChartData=0", text)
            self.assertIn("TradeHistory=0", text)
            self.assertIn("TradeLevels=0", text)
            self.assertIn("TradeLevelsDrag=0", text)


if __name__ == "__main__":
    unittest.main()
