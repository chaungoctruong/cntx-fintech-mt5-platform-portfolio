from __future__ import annotations

import unittest
from pathlib import Path

from runner.app.worker.mt5_surgeon import (
    patch_terminal_ini,
    reset_warm_startup_profile,
    write_common_login_ini,
    write_config_ini,
)
from tests.test_support import runner_test_env


class ActiveViewProfileTests(unittest.TestCase):
    def test_write_config_ini_active_mode_keeps_trading_on_but_restores_chart_visibility(self) -> None:
        with runner_test_env() as (_env, root):
            slot_dir = root / "instances" / "slot_01"
            slot_dir.mkdir(parents=True, exist_ok=True)
            terminal_path = str((slot_dir / "terminal64.exe").resolve())
            (slot_dir / "terminal64.exe").write_text("", encoding="utf-8")

            cfg_path = write_config_ini(
                terminal_path=terminal_path,
                login=63262242,
                password="secret",
                server="Exness-MT5Trial17",
                warm_mode=False,
            )
            cfg_text = Path(cfg_path).read_text(encoding="utf-16le")

            self.assertIn("AutoConnect=1", cfg_text)
            self.assertIn("AllowLiveTrading=1", cfg_text)
            self.assertIn("ExpertsEnable=1", cfg_text)
            self.assertIn("Enabled=1", cfg_text)
            self.assertIn("ChartHistory=1", cfg_text)
            self.assertIn("ChartData=1", cfg_text)
            self.assertIn("PreloadCharts=0", cfg_text)

    def test_patch_terminal_ini_active_mode_restores_market_watch_and_balanced_window(self) -> None:
        with runner_test_env() as (_env, root):
            slot_dir = root / "instances" / "slot_02"
            (slot_dir / "Config").mkdir(parents=True, exist_ok=True)
            (slot_dir / "terminal64.exe").write_text("", encoding="utf-8")
            (slot_dir / "Config" / "terminal.ini").write_text(
                "[Charts]\r\nMaxBars=1000\r\nChartHistory=0\r\nChartData=0\r\n"
                "[Settings]\r\nMarketWatchTab=-1\r\n"
                "[Window]\r\nRight=640\r\nBottom=420\r\n",
                encoding="utf-16le",
            )

            patch_terminal_ini(str((slot_dir / "terminal64.exe").resolve()), warm_mode=False)
            terminal_ini = (slot_dir / "Config" / "terminal.ini").read_text(encoding="utf-16le")

            self.assertIn("AllowLiveTrading=1", terminal_ini)
            self.assertIn("ExpertsEnable=1", terminal_ini)
            self.assertIn("Enabled=1", terminal_ini)
            self.assertIn("ChartHistory=1", terminal_ini)
            self.assertIn("ChartData=1", terminal_ini)
            self.assertIn("MarketWatchTab=0", terminal_ini)
            self.assertIn("Right=960", terminal_ini)
            self.assertIn("Bottom=640", terminal_ini)

    def test_active_low_ui_env_keeps_market_watch_closed_and_window_small(self) -> None:
        with runner_test_env(
            extra_env={
                "MT5_ACTIVE_OBSERVATION_UI_ENABLED": "0",
                "MT5_CHART_MAX_BARS": "500",
            }
        ) as (_env, root):
            slot_dir = root / "instances" / "slot_02_low_ui"
            (slot_dir / "config").mkdir(parents=True, exist_ok=True)
            (slot_dir / "terminal64.exe").write_text("", encoding="utf-8")
            (slot_dir / "config" / "terminal.ini").write_text(
                "[Charts]\r\nMaxBars=1000\r\nChartHistory=1\r\nChartData=1\r\n"
                "[Settings]\r\nMarketWatchTab=0\r\n"
                "[Window]\r\nRight=800\r\nBottom=600\r\n",
                encoding="utf-16le",
            )
            terminal_path = str((slot_dir / "terminal64.exe").resolve())

            write_config_ini(
                terminal_path=terminal_path,
                login=63262242,
                password="secret",
                server="Exness-MT5Trial17",
                warm_mode=False,
            )
            write_common_login_ini(
                terminal_path=terminal_path,
                login=63262242,
                password="secret",
                server="Exness-MT5Trial17",
                autoconnect=True,
                experts_enabled=True,
            )
            patch_terminal_ini(terminal_path, warm_mode=False)
            terminal_ini = (slot_dir / "config" / "terminal.ini").read_text(encoding="utf-16le")
            common_ini = (slot_dir / "config" / "common.ini").read_text(encoding="utf-16le")

            self.assertIn("ChartHistory=0", terminal_ini)
            self.assertIn("ChartData=0", terminal_ini)
            self.assertIn("MarketWatchTab=-1", terminal_ini)
            self.assertIn("Right=480", terminal_ini)
            self.assertIn("Bottom=320", terminal_ini)
            self.assertIn("MarketWatchTab=-1", common_ini)
            self.assertIn("Right=480", common_ini)
            self.assertIn("Bottom=320", common_ini)

    def test_reset_warm_startup_profile_can_enable_view_ready_mode_for_prewarm_slots(self) -> None:
        with runner_test_env(
            extra_env={
                "MT5_CHART_MAX_BARS": "500",
                "MT5_WARM_MINIMAL_UI_ENABLED": "1",
                "MT5_WARM_OBSERVATION_UI_ENABLED": "1",
            }
        ) as (_env, root):
            slot_dir = root / "instances" / "slot_03"
            (slot_dir / "Config").mkdir(parents=True, exist_ok=True)
            (slot_dir / "terminal64.exe").write_text("", encoding="utf-8")
            (slot_dir / "Config" / "common.ini").write_text(
                "[Common]\r\nEnvironment=WARMENV\r\nServer=Warm-Old\r\nAutoConnect=1\r\n",
                encoding="utf-16le",
            )
            (slot_dir / "Config" / "terminal.ini").write_text(
                "[Window]\r\nRight=640\r\nBottom=420\r\n[Settings]\r\nMarketWatchTab=-1\r\n",
                encoding="utf-16le",
            )

            reset_warm_startup_profile(str((slot_dir / "terminal64.exe").resolve()), server="Exness-MT5Trial17")
            terminal_ini = (slot_dir / "Config" / "terminal.ini").read_text(encoding="utf-16le")
            common_ini = (slot_dir / "Config" / "common.ini").read_text(encoding="utf-16le")

            self.assertIn("ChartHistory=1", terminal_ini)
            self.assertIn("ChartData=1", terminal_ini)
            self.assertIn("MarketWatchTab=0", terminal_ini)
            self.assertIn("Right=800", terminal_ini)
            self.assertIn("Bottom=520", terminal_ini)
            self.assertIn("ChartHistory=1", common_ini)
            self.assertIn("ChartData=1", common_ini)


if __name__ == "__main__":
    unittest.main()
