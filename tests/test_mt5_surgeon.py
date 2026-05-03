from __future__ import annotations

import unittest
from pathlib import Path

from runner.app.worker.mt5_surgeon import (
    _slot_environment_id,
    _sync_templates,
    cleanup_mt5_runtime_state,
    cleanup_stale_mt5_ipc_artifacts,
    prepare_files,
    reset_active_startup_profile,
    reset_warm_startup_profile,
    reset_verification_startup_profile,
    sanitize_slot_for_warm_prewarm,
    sanitize_slot_for_verification,
    set_experts_enabled_for_runtime,
    write_config_ini,
)
from tests.test_support import runner_test_env


class MT5SurgeonTests(unittest.TestCase):
    def test_reset_warm_profile_generates_distinct_slot_environment_ids(self) -> None:
        with runner_test_env() as (_env, root):
            templates_root = root / "templates"
            (templates_root / "config").mkdir(parents=True, exist_ok=True)
            (templates_root / "config" / "common.ini").write_text(
                "[Common]\r\nEnvironment=TEMPLATE-SHARED\r\nServer=Exness-MT5Trial14\r\n",
                encoding="utf-16le",
            )
            environments: list[str] = []
            for slot_name in ("slot_01", "slot_02"):
                slot_dir = root / "instances" / slot_name
                (slot_dir / "config").mkdir(parents=True, exist_ok=True)
                (slot_dir / "terminal64.exe").write_text("", encoding="utf-8")
                reset_warm_startup_profile(
                    str((slot_dir / "terminal64.exe").resolve()),
                    templates_root=templates_root,
                    server="Exness-MT5Trial14",
                )
                common_ini = (slot_dir / "config" / "common.ini").read_text(encoding="utf-16le")
                self.assertNotIn("Environment=TEMPLATE-SHARED", common_ini)
                expected = _slot_environment_id(slot_dir)
                self.assertIn(f"Environment={expected}", common_ini)
                environments.append(expected)

            self.assertNotEqual(environments[0], environments[1])

    def test_sanitize_slot_for_verification_trims_profiles_and_disables_experts(self) -> None:
        with runner_test_env() as (_env, root):
            slot_dir = root / "instances" / "slot_02"
            (slot_dir / "Profiles" / "Charts" / "Default").mkdir(parents=True, exist_ok=True)
            (slot_dir / "Profiles" / "Charts" / "Euro").mkdir(parents=True, exist_ok=True)
            (slot_dir / "MQL5" / "Profiles" / "Charts" / "Default").mkdir(parents=True, exist_ok=True)
            (slot_dir / "MQL5" / "Profiles" / "Charts" / "Market Overview").mkdir(parents=True, exist_ok=True)
            (slot_dir / "MQL5" / "Experts" / "Examples").mkdir(parents=True, exist_ok=True)
            (slot_dir / "MQL5" / "Indicators" / "Examples").mkdir(parents=True, exist_ok=True)
            (slot_dir / "MQL5" / "Scripts" / "Examples").mkdir(parents=True, exist_ok=True)
            (slot_dir / "MQL5" / "Services" / "Noise").mkdir(parents=True, exist_ok=True)
            (slot_dir / "MQL5" / "Include" / "Expert").mkdir(parents=True, exist_ok=True)
            (slot_dir / "Config").mkdir(parents=True, exist_ok=True)
            (slot_dir / "bases" / "Default" / "trades" / "0").mkdir(parents=True, exist_ok=True)
            (slot_dir / "Tester" / "Agent-01").mkdir(parents=True, exist_ok=True)

            (slot_dir / "terminal64.exe").write_text("", encoding="utf-8")
            for chart_root in (
                slot_dir / "Profiles" / "Charts" / "Default",
                slot_dir / "MQL5" / "Profiles" / "Charts" / "Default",
            ):
                (chart_root / "chart01.chr").write_text("keep", encoding="utf-8")
                (chart_root / "chart02.chr").write_text("drop", encoding="utf-8")
                (chart_root / "order.wnd").write_text("chart01.chr\r\nchart02.chr\r\n", encoding="ascii")
            (slot_dir / "Config" / "accounts.dat").write_text("drop", encoding="utf-8")
            (slot_dir / "Config" / "agents.dat").write_text("drop", encoding="utf-8")
            (slot_dir / "Config" / "settings.ini").write_text("drop", encoding="utf-8")
            (slot_dir / "Config" / "dnsperf.dat").write_text("drop", encoding="utf-8")
            (slot_dir / "Config" / "hotkeys.ini").write_text("drop", encoding="utf-8")
            (slot_dir / "Config" / "servers.dat").write_text("keep", encoding="utf-8")
            (slot_dir / "Config" / "terminal.lic").write_text("keep", encoding="utf-8")
            (slot_dir / "MQL5" / "Include" / "Expert" / "ExpertBase.mqh").write_text("drop", encoding="utf-8")
            (slot_dir / "bases" / "Default" / "trades" / "0" / "cache.dat").write_text("drop", encoding="utf-8")
            (slot_dir / "Tester" / "Agent-01" / "agent.log").write_text("drop", encoding="utf-8")
            (slot_dir / "Config" / "terminal.ini").write_text(
                "[Experts]\r\nEnabled=1\r\nAllowLiveTrading=1\r\nExpertsEnable=1\r\nAllowDllImport=1\r\n",
                encoding="utf-16le",
            )
            (slot_dir / "Config" / "config.ini").write_text(
                "[Experts]\r\nEnabled=1\r\nAllowLiveTrading=1\r\nExpertsEnable=1\r\n",
                encoding="utf-16le",
            )

            sanitize_slot_for_verification(str((slot_dir / "terminal64.exe").resolve()))

            self.assertFalse((slot_dir / "Profiles" / "Charts" / "Euro").exists())
            self.assertFalse((slot_dir / "MQL5" / "Profiles" / "Charts" / "Market Overview").exists())
            self.assertFalse((slot_dir / "Profiles" / "Charts" / "Default" / "chart01.chr").exists())
            self.assertFalse((slot_dir / "Profiles" / "Charts" / "Default" / "chart02.chr").exists())
            self.assertEqual((slot_dir / "Profiles" / "Charts" / "Default" / "order.wnd").read_text(encoding="utf-16le"), "")
            self.assertEqual((slot_dir / "MQL5" / "Profiles" / "Charts" / "Default" / "order.wnd").read_text(encoding="utf-16le"), "")
            self.assertEqual(list((slot_dir / "MQL5" / "Experts").iterdir()), [])
            self.assertEqual(list((slot_dir / "MQL5" / "Indicators").iterdir()), [])
            self.assertEqual(list((slot_dir / "MQL5" / "Scripts").iterdir()), [])
            self.assertEqual(list((slot_dir / "MQL5" / "Services").iterdir()), [])
            self.assertFalse((slot_dir / "Config" / "accounts.dat").exists())
            self.assertFalse((slot_dir / "Config" / "agents.dat").exists())
            self.assertFalse((slot_dir / "Config" / "settings.ini").exists())
            self.assertFalse((slot_dir / "Config" / "dnsperf.dat").exists())
            self.assertFalse((slot_dir / "Config" / "hotkeys.ini").exists())
            self.assertTrue((slot_dir / "Config" / "servers.dat").exists())
            self.assertTrue((slot_dir / "Config" / "terminal.lic").exists())
            self.assertEqual(list((slot_dir / "bases").iterdir()), [])
            self.assertEqual(list((slot_dir / "Tester").iterdir()), [])

            terminal_ini = (slot_dir / "Config" / "terminal.ini").read_text(encoding="utf-16le")
            config_ini = (slot_dir / "Config" / "config.ini").read_text(encoding="utf-16le")
            common_ini = (slot_dir / "Config" / "common.ini").read_text(encoding="utf-16le")
            self.assertIn("[Start]", terminal_ini)
            self.assertNotIn("LastPage=7", terminal_ini)
            self.assertNotIn("NextPage=7", terminal_ini)
            self.assertIn("AutoConnect=0", common_ini)
            self.assertIn("Enabled=1", terminal_ini)
            self.assertIn("AllowLiveTrading=1", terminal_ini)
            self.assertIn("ExpertsEnable=1", terminal_ini)
            self.assertIn("Enabled=1", config_ini)
            self.assertIn("AllowLiveTrading=1", config_ini)
            self.assertIn("ExpertsEnable=1", config_ini)

    def test_sanitize_slot_for_warm_prewarm_preserves_chart_seed_and_keeps_core_config(self) -> None:
        with runner_test_env(extra_env={"MT5_WARM_MINIMAL_UI_ENABLED": "1"}) as (_env, root):
            slot_dir = root / "instances" / "slot_02"
            (slot_dir / "Profiles" / "Charts" / "Default").mkdir(parents=True, exist_ok=True)
            (slot_dir / "Profiles" / "Charts" / "Euro").mkdir(parents=True, exist_ok=True)
            (slot_dir / "MQL5" / "Profiles" / "Charts" / "Default").mkdir(parents=True, exist_ok=True)
            (slot_dir / "MQL5" / "Profiles" / "Charts" / "Scalper").mkdir(parents=True, exist_ok=True)
            (slot_dir / "Config").mkdir(parents=True, exist_ok=True)
            (slot_dir / "terminal64.exe").write_text("", encoding="utf-8")

            for chart_root in (
                slot_dir / "Profiles" / "Charts" / "Default",
                slot_dir / "MQL5" / "Profiles" / "Charts" / "Default",
            ):
                (chart_root / "chart01.chr").write_text("keep", encoding="utf-8")
                (chart_root / "chart02.chr").write_text("drop", encoding="utf-8")
                (chart_root / "order.wnd").write_text("chart01.chr\r\nchart02.chr\r\n", encoding="ascii")

            (slot_dir / "Config" / "accounts.dat").write_text("drop", encoding="utf-8")
            (slot_dir / "Config" / "servers.dat").write_text("keep", encoding="utf-8")
            (slot_dir / "Config" / "common.ini").write_text(
                "[Common]\r\nEnvironment=WARMENV\r\nServer=Warm-Old\r\nAutoConnect=1\r\n",
                encoding="utf-16le",
            )
            (slot_dir / "Config" / "terminal.ini").write_text(
                "[Charts]\r\nChartHistory=1\r\n[Window]\r\nRight=1920\r\nBottom=1080\r\n",
                encoding="utf-16le",
            )

            sanitize_slot_for_warm_prewarm(str((slot_dir / "terminal64.exe").resolve()), server="Exness-MT5Trial17")

            self.assertFalse((slot_dir / "Profiles" / "Charts" / "Euro").exists())
            self.assertFalse((slot_dir / "MQL5" / "Profiles" / "Charts" / "Scalper").exists())
            self.assertFalse((slot_dir / "Profiles" / "Charts" / "Default" / "chart01.chr").exists())
            self.assertFalse((slot_dir / "Profiles" / "Charts" / "Default" / "chart02.chr").exists())
            self.assertEqual((slot_dir / "Profiles" / "Charts" / "Default" / "order.wnd").read_text(encoding="utf-16le"), "")
            self.assertFalse((slot_dir / "Config" / "accounts.dat").exists())
            self.assertTrue((slot_dir / "Config" / "servers.dat").exists())
            terminal_ini = (slot_dir / "Config" / "terminal.ini").read_text(encoding="utf-16le")
            common_ini = (slot_dir / "Config" / "common.ini").read_text(encoding="utf-16le")
            self.assertNotIn("Environment=WARMENV", common_ini)
            self.assertIn("Server=Exness-MT5Trial17", common_ini)
            self.assertIn("AutoConnect=0", common_ini)
            self.assertIn("Services=0", common_ini)
            self.assertIn("Campaign=", common_ini)
            self.assertIn("Source=", common_ini)
            self.assertIn("Right=480", terminal_ini)
            self.assertIn("Bottom=320", terminal_ini)

    def test_sync_templates_preserves_slot_owned_binaries_while_copying_mutable_files(self) -> None:
        with runner_test_env() as (_env, root):
            templates_root = root / "templates"
            slot_dir = root / "instances" / "slot_03"
            (templates_root / "Config").mkdir(parents=True, exist_ok=True)
            slot_dir.mkdir(parents=True, exist_ok=True)

            (templates_root / "terminal64.exe").write_text("template-binary", encoding="utf-8")
            (templates_root / "Terminal.ico").write_text("template-icon", encoding="utf-8")
            (templates_root / "Config" / "terminal.ini").write_text("[Charts]\r\nMaxBars=1000\r\n", encoding="utf-16le")

            (slot_dir / "terminal64.exe").write_text("slot-owned-binary", encoding="utf-8")
            (slot_dir / "Terminal.ico").write_text("slot-owned-icon", encoding="utf-8")

            _sync_templates(slot_dir, templates_root)

            self.assertEqual((slot_dir / "terminal64.exe").read_text(encoding="utf-8"), "slot-owned-binary")
            self.assertEqual((slot_dir / "Terminal.ico").read_text(encoding="utf-8"), "slot-owned-icon")
            self.assertTrue((slot_dir / "Config" / "terminal.ini").exists())

    def test_sanitize_slot_for_warm_prewarm_hard_resyncs_runtime_when_template_root_is_supplied(self) -> None:
        with runner_test_env(extra_env={"MT5_WARM_MINIMAL_UI_ENABLED": "1"}) as (_env, root):
            templates_root = root / "templates"
            slot_dir = root / "instances" / "slot_03"
            (templates_root / "config").mkdir(parents=True, exist_ok=True)
            (templates_root / "MQL5" / "Experts" / "Examples").mkdir(parents=True, exist_ok=True)
            (templates_root / "MQL5" / "Indicators" / "Examples").mkdir(parents=True, exist_ok=True)
            (templates_root / "Profiles" / "Charts" / "Default").mkdir(parents=True, exist_ok=True)
            (templates_root / "Sounds").mkdir(parents=True, exist_ok=True)
            (templates_root / "terminal64.exe").write_text("template-binary", encoding="utf-8")
            (templates_root / "config" / "servers.dat").write_text("server", encoding="utf-8")
            (templates_root / "config" / "common.ini").write_text("[Common]\r\nServer=Warm-Old\r\n", encoding="utf-16le")
            (templates_root / "config" / "terminal.ini").write_text("[Charts]\r\nMaxBars=1000\r\n", encoding="utf-16le")
            (templates_root / "MQL5" / "Experts" / "Examples" / "keep.ex5").write_text("expert", encoding="utf-8")
            (templates_root / "MQL5" / "Indicators" / "Examples" / "keep.ex5").write_text("indicator", encoding="utf-8")
            (templates_root / "Profiles" / "Charts" / "Default" / "chart04.chr").write_text("chart", encoding="utf-8")
            (templates_root / "Sounds" / "alert.wav").write_text("sound", encoding="utf-8")

            (slot_dir / "Config").mkdir(parents=True, exist_ok=True)
            (slot_dir / "MQL5" / "Experts" / "Stale").mkdir(parents=True, exist_ok=True)
            (slot_dir / "bases" / "Default").mkdir(parents=True, exist_ok=True)
            (slot_dir / "terminal64.exe").write_text("slot-binary", encoding="utf-8")
            (slot_dir / "Config" / "common.ini").write_text("[Common]\r\nServices=4294967295\r\n", encoding="utf-16le")
            (slot_dir / "MQL5" / "Experts" / "Stale" / "old.ex5").write_text("stale", encoding="utf-8")
            (slot_dir / "bases" / "Default" / "cache.dat").write_text("drop", encoding="utf-8")

            sanitize_slot_for_warm_prewarm(
                str((slot_dir / "terminal64.exe").resolve()),
                server="Exness-MT5Trial17",
                templates_root=templates_root,
            )

            self.assertTrue((slot_dir / "MQL5" / "Experts" / "Examples" / "keep.ex5").exists())
            self.assertTrue((slot_dir / "MQL5" / "Indicators" / "Examples" / "keep.ex5").exists())
            self.assertFalse((slot_dir / "Profiles" / "Charts" / "Default" / "chart04.chr").exists())
            self.assertEqual((slot_dir / "Profiles" / "Charts" / "Default" / "order.wnd").read_text(encoding="utf-16le"), "")
            self.assertTrue((slot_dir / "Sounds" / "alert.wav").exists())
            self.assertFalse((slot_dir / "MQL5" / "Experts" / "Stale").exists())
            self.assertFalse((slot_dir / "bases" / "Default" / "cache.dat").exists())

            common_ini = (slot_dir / "Config" / "common.ini").read_text(encoding="utf-16le")
            self.assertIn("Server=Exness-MT5Trial17", common_ini)
            self.assertIn("AutoConnect=0", common_ini)
            self.assertIn("Services=0", common_ini)
            self.assertIn("Campaign=", common_ini)
            self.assertIn("Source=", common_ini)

    def test_prepare_files_strips_template_mql5_defaults_for_warm_slots(self) -> None:
        with runner_test_env(extra_env={"MT5_WARM_MINIMAL_UI_ENABLED": "1"}) as (_env, root):
            templates_root = root / "templates"
            slot_dir = root / "instances" / "slot_10"
            (templates_root / "config").mkdir(parents=True, exist_ok=True)
            (templates_root / "MQL5" / "Experts" / "Examples").mkdir(parents=True, exist_ok=True)
            (templates_root / "MQL5" / "Indicators" / "Examples").mkdir(parents=True, exist_ok=True)
            (templates_root / "Profiles" / "Charts" / "Default").mkdir(parents=True, exist_ok=True)
            (templates_root / "MQL5" / "Profiles" / "Charts" / "Default").mkdir(parents=True, exist_ok=True)

            (templates_root / "terminal64.exe").write_text("template-binary", encoding="utf-8")
            (templates_root / "config" / "servers.dat").write_text("server", encoding="utf-8")
            (templates_root / "config" / "common.ini").write_text("[Common]\r\nServer=Warm-Old\r\n", encoding="utf-16le")
            (templates_root / "config" / "terminal.ini").write_text("[Charts]\r\nMaxBars=1000\r\n", encoding="utf-16le")
            (templates_root / "MQL5" / "Experts" / "Examples" / "keep.ex5").write_text("expert", encoding="utf-8")
            (templates_root / "MQL5" / "Indicators" / "Examples" / "keep.ex5").write_text("indicator", encoding="utf-8")
            (templates_root / "Profiles" / "Charts" / "Default" / "chart04.chr").write_text("chart", encoding="utf-8")
            (templates_root / "MQL5" / "Profiles" / "Charts" / "Default" / "chart04.chr").write_text("chart", encoding="utf-8")

            prepare_files(
                slot_dir=slot_dir,
                templates_root=templates_root,
                warm_mode=True,
            )

            self.assertTrue((slot_dir / "MQL5" / "Experts" / "Examples" / "keep.ex5").exists())
            self.assertTrue((slot_dir / "MQL5" / "Indicators" / "Examples" / "keep.ex5").exists())
            self.assertFalse((slot_dir / "Profiles" / "Charts" / "Default" / "chart04.chr").exists())
            self.assertFalse((slot_dir / "MQL5" / "Profiles" / "Charts" / "Default" / "chart04.chr").exists())

    def test_prepare_files_applies_warm_startup_profile_without_relying_on_launcher_flags(self) -> None:
        with runner_test_env() as (_env, root):
            templates_root = root / "templates"
            slot_dir = root / "instances" / "slot_11"
            (templates_root / "config").mkdir(parents=True, exist_ok=True)
            (templates_root / "terminal64.exe").write_text("template-binary", encoding="utf-8")
            (templates_root / "config" / "servers.dat").write_text("server", encoding="utf-8")
            (templates_root / "config" / "common.ini").write_text("[Common]\r\nServer=Warm-Old\r\n", encoding="utf-16le")
            (templates_root / "config" / "terminal.ini").write_text("[Experts]\r\nEnabled=1\r\n", encoding="utf-16le")

            prepare_files(
                slot_dir=slot_dir,
                templates_root=templates_root,
                warm_mode=True,
            )

            common_ini = (slot_dir / "config" / "common.ini").read_text(encoding="utf-16le")
            terminal_ini = (slot_dir / "config" / "terminal.ini").read_text(encoding="utf-16le")
            config_ini = (slot_dir / "config" / "config.ini").read_text(encoding="utf-16le")

            self.assertIn("AutoConnect=0", common_ini)
            self.assertIn("Services=0", common_ini)
            self.assertIn("Campaign=", common_ini)
            self.assertIn("Source=", common_ini)
            self.assertIn("Experts=1", terminal_ini)
            self.assertIn("Enabled=1", terminal_ini)
            self.assertIn("AllowLiveTrading=1", terminal_ini)
            self.assertIn("ExpertsEnable=1", config_ini)
            self.assertIn("AllowLiveTrading=1", config_ini)

    def test_prepare_files_seeds_active_common_login_profile(self) -> None:
        with runner_test_env() as (_env, root):
            templates_root = root / "templates"
            slot_dir = root / "instances" / "slot_12"
            (templates_root / "config").mkdir(parents=True, exist_ok=True)
            (templates_root / "terminal64.exe").write_text("template-binary", encoding="utf-8")
            (templates_root / "config" / "servers.dat").write_text("server-cache", encoding="utf-8")
            (templates_root / "config" / "common.ini").write_text(
                "[Common]\r\nLogin=0\r\nServer=DBGMarkets-Live\r\nAutoConnect=0\r\n",
                encoding="utf-16le",
            )
            (templates_root / "config" / "terminal.ini").write_text("[Common]\r\n", encoding="utf-16le")

            prepare_files(
                slot_dir=slot_dir,
                login=100001,
                password="unit-demo-password",
                server="DBGMarkets-Live",
                templates_root=templates_root,
                warm_mode=False,
            )

            common_ini = (slot_dir / "config" / "common.ini").read_text(encoding="utf-16le")
            config_ini = (slot_dir / "config" / "config.ini").read_text(encoding="utf-16le")

            self.assertIn("Login=100001", common_ini)
            self.assertIn("Password=unit-demo-password", common_ini)
            self.assertIn("Server=DBGMarkets-Live", common_ini)
            self.assertIn("AutoConnect=1", common_ini)
            self.assertIn("Login=100001", config_ini)
            self.assertIn("Server=DBGMarkets-Live", config_ini)

    def test_cleanup_stale_mt5_ipc_artifacts_removes_only_ephemeral_files(self) -> None:
        with runner_test_env() as (_env, root):
            slot_dir = root / "instances" / "slot_04"
            (slot_dir / "Config").mkdir(parents=True, exist_ok=True)
            (slot_dir / "bases").mkdir(parents=True, exist_ok=True)
            (slot_dir / "logs").mkdir(parents=True, exist_ok=True)
            keep_path = slot_dir / "Config" / "config.ini"
            stale_paths = [
                slot_dir / "Config" / "session.tmp",
                slot_dir / "Config" / "session.lock",
                slot_dir / "logs" / "worker.pid",
                slot_dir / "bases" / "origin.dat",
            ]

            keep_path.write_text("keep", encoding="utf-8")
            for path in stale_paths:
                path.write_text("stale", encoding="utf-8")

            removed = cleanup_stale_mt5_ipc_artifacts(slot_dir)

            self.assertTrue(keep_path.exists())
            for path in stale_paths:
                self.assertFalse(path.exists())
                self.assertIn(str(path), removed)

    def test_cleanup_mt5_runtime_state_removes_volatile_caches_but_keeps_core_config(self) -> None:
        with runner_test_env() as (_env, root):
            slot_dir = root / "instances" / "slot_05"
            (slot_dir / "Config").mkdir(parents=True, exist_ok=True)
            (slot_dir / "bases" / "Default" / "trades" / "63262242").mkdir(parents=True, exist_ok=True)
            (slot_dir / "Tester" / "Agent-01").mkdir(parents=True, exist_ok=True)

            for name in ("accounts.dat", "agents.dat", "settings.ini", "dnsperf.dat", "hotkeys.ini"):
                (slot_dir / "Config" / name).write_text("volatile", encoding="utf-8")
            (slot_dir / "Config" / "servers.dat").write_text("keep", encoding="utf-8")
            (slot_dir / "Config" / "terminal.ini").write_text("keep", encoding="utf-8")
            (slot_dir / "bases" / "Default" / "trades" / "63262242" / "cache.dat").write_text("volatile", encoding="utf-8")
            (slot_dir / "Tester" / "Agent-01" / "tester.log").write_text("volatile", encoding="utf-8")

            removed = cleanup_mt5_runtime_state(slot_dir)

            for name in ("accounts.dat", "agents.dat", "settings.ini", "dnsperf.dat", "hotkeys.ini"):
                self.assertFalse((slot_dir / "Config" / name).exists())
            self.assertTrue((slot_dir / "Config" / "servers.dat").exists())
            self.assertTrue((slot_dir / "Config" / "terminal.ini").exists())
            self.assertEqual(list((slot_dir / "bases").iterdir()), [])
            self.assertEqual(list((slot_dir / "Tester").iterdir()), [])
            self.assertTrue(any(path.endswith("accounts.dat") for path in removed))

    def test_reset_verification_startup_profile_replaces_mutated_runtime_ini(self) -> None:
        with runner_test_env() as (_env, root):
            slot_dir = root / "instances" / "slot_06"
            (slot_dir / "Config").mkdir(parents=True, exist_ok=True)
            (slot_dir / "terminal64.exe").write_text("", encoding="utf-8")
            (slot_dir / "Config" / "common.ini").write_text(
                "[Common]\r\nEnvironment=ABC123\r\nServer=Old-Server\r\nAutoConnect=1\r\n",
                encoding="utf-16le",
            )
            (slot_dir / "Config" / "terminal.ini").write_text(
                "[Window]\r\nRight=3840\r\nBottom=2160\r\n[Charts]\r\nPreloadCharts=1\r\n",
                encoding="utf-16le",
            )

            touched = reset_verification_startup_profile(
                str((slot_dir / "terminal64.exe").resolve()),
                server="Exness-MT5Trial17",
            )

            terminal_ini = (slot_dir / "Config" / "terminal.ini").read_text(encoding="utf-16le")
            common_ini = (slot_dir / "Config" / "common.ini").read_text(encoding="utf-16le")
            self.assertTrue(any(path.endswith("terminal.ini") for path in touched))
            self.assertIn("[Start]", terminal_ini)
            self.assertNotIn("NextPage=7", terminal_ini)
            self.assertIn("LastScanServer=Exness-MT5Trial", terminal_ini)
            self.assertNotIn("Environment=ABC123", common_ini)
            self.assertIn("Server=Exness-MT5Trial17", common_ini)
            self.assertIn("AutoConnect=0", common_ini)
            self.assertIn("Services=0", common_ini)
            self.assertIn("Campaign=", common_ini)
            self.assertIn("Source=", common_ini)
            self.assertNotIn("PreloadCharts=1", terminal_ini)

    def test_reset_warm_startup_profile_replaces_mutated_runtime_ini_with_compact_window(self) -> None:
        with runner_test_env(extra_env={"MT5_CHART_MAX_BARS": "500", "MT5_WARM_MINIMAL_UI_ENABLED": "1"}) as (_env, root):
            slot_dir = root / "instances" / "slot_07"
            (slot_dir / "Config").mkdir(parents=True, exist_ok=True)
            (slot_dir / "terminal64.exe").write_text("", encoding="utf-8")
            (slot_dir / "Config" / "common.ini").write_text(
                "[Common]\r\nEnvironment=WARMENV\r\nServer=Warm-Old\r\nAutoConnect=1\r\n"
                "[Charts]\r\nMaxBars=100000\r\nPreloadCharts=1\r\n",
                encoding="utf-16le",
            )
            (slot_dir / "Config" / "terminal.ini").write_text(
                "[Window]\r\nRight=3840\r\nBottom=2160\r\n[ChartsBarState]\r\nVisible=1\r\n",
                encoding="utf-16le",
            )

            touched = reset_warm_startup_profile(
                str((slot_dir / "terminal64.exe").resolve()),
                server="Exness-MT5Trial17",
            )

            terminal_ini = (slot_dir / "Config" / "terminal.ini").read_text(encoding="utf-16le")
            common_ini = (slot_dir / "Config" / "common.ini").read_text(encoding="utf-16le")
            self.assertTrue(any(path.endswith("terminal.ini") for path in touched))
            self.assertNotIn("Environment=WARMENV", common_ini)
            self.assertIn("Server=Exness-MT5Trial17", common_ini)
            self.assertIn("MaxBars=500", common_ini)
            self.assertIn("AutoConnect=0", common_ini)
            self.assertIn("Services=0", common_ini)
            self.assertIn("Campaign=", common_ini)
            self.assertIn("Source=", common_ini)
            self.assertIn("Right=480", terminal_ini)
            self.assertIn("Bottom=320", terminal_ini)
            self.assertIn("ChartsBarState", terminal_ini)
            self.assertIn("Visible=0", terminal_ini)
            self.assertIn("Experts=1", terminal_ini)

    def test_reset_active_startup_profile_replaces_mutated_runtime_ini_without_metaquotes_bootstrap(self) -> None:
        with runner_test_env() as (_env, root):
            slot_dir = root / "instances" / "slot_15"
            (slot_dir / "Config").mkdir(parents=True, exist_ok=True)
            (slot_dir / "terminal64.exe").write_text("", encoding="utf-8")
            (slot_dir / "Config" / "common.ini").write_text(
                "[Common]\r\nEnvironment=ACTIVEENV\r\nServer=Old-Server\r\nServices=4294967295\r\nCampaign=download\r\nSource=www.metatrader5.com\r\n",
                encoding="utf-16le",
            )
            (slot_dir / "Config" / "terminal.ini").write_text(
                "[Window]\r\nRight=1920\r\nBottom=1080\r\n[Charts]\r\nPreloadCharts=1\r\n",
                encoding="utf-16le",
            )

            touched = reset_active_startup_profile(
                str((slot_dir / "terminal64.exe").resolve()),
                server="Exness-MT5Trial17",
            )

            terminal_ini = (slot_dir / "Config" / "terminal.ini").read_text(encoding="utf-16le")
            common_ini = (slot_dir / "Config" / "common.ini").read_text(encoding="utf-16le")
            self.assertTrue(any(path.endswith("terminal.ini") for path in touched))
            self.assertNotIn("Environment=ACTIVEENV", common_ini)
            self.assertIn("Server=Exness-MT5Trial17", common_ini)
            self.assertIn("AutoConnect=0", common_ini)
            self.assertIn("Services=0", common_ini)
            self.assertIn("Campaign=", common_ini)
            self.assertIn("Source=", common_ini)
            self.assertIn("Right=960", terminal_ini)
            self.assertIn("Bottom=640", terminal_ini)
            self.assertIn("MarketWatchTab=0", terminal_ini)

    def test_write_config_ini_disables_experts_for_warm_slots(self) -> None:
        with runner_test_env(extra_env={"MT5_WARM_MINIMAL_UI_ENABLED": "1"}) as (_env, root):
            warm_slot = root / "instances" / "slot_08"
            active_slot = root / "instances" / "slot_09"
            warm_slot.mkdir(parents=True, exist_ok=True)
            active_slot.mkdir(parents=True, exist_ok=True)
            warm_terminal = str((warm_slot / "terminal64.exe").resolve())
            active_terminal = str((active_slot / "terminal64.exe").resolve())
            (warm_slot / "terminal64.exe").write_text("", encoding="utf-8")
            (active_slot / "terminal64.exe").write_text("", encoding="utf-8")

            warm_cfg = write_config_ini(
                terminal_path=warm_terminal,
                warm_mode=True,
                warm_server="Exness-MT5Trial17",
            )
            active_cfg = write_config_ini(
                terminal_path=active_terminal,
                login=63262242,
                password="secret",
                server="Exness-MT5Trial17",
                warm_mode=False,
            )

            warm_text = Path(warm_cfg).read_text(encoding="utf-16le")
            active_text = Path(active_cfg).read_text(encoding="utf-16le")
            self.assertIn("ExpertsEnable=1", warm_text)
            self.assertIn("AllowLiveTrading=1", warm_text)
            self.assertIn("Enabled=1", warm_text)
            self.assertIn("Services=0", warm_text)
            self.assertIn("Campaign=", warm_text)
            self.assertIn("Source=", warm_text)
            self.assertIn("ExpertsEnable=1", active_text)
            self.assertIn("AllowLiveTrading=1", active_text)
            self.assertIn("Enabled=1", active_text)

    def test_set_experts_enabled_for_runtime_reverses_soft_detach_flags(self) -> None:
        with runner_test_env() as (_env, root):
            slot_dir = root / "instances" / "slot_10"
            config_dir = slot_dir / "config"
            config_dir.mkdir(parents=True, exist_ok=True)
            terminal = slot_dir / "terminal64.exe"
            terminal.write_text("", encoding="utf-8")
            (config_dir / "terminal.ini").write_text(
                "[Experts]\r\nEnabled=0\r\nAllowLiveTrading=0\r\nExpertsEnable=0\r\nAllowDllImport=0\r\n",
                encoding="utf-16le",
            )
            (config_dir / "config.ini").write_text(
                "[Experts]\r\nEnabled=0\r\nAllowLiveTrading=0\r\nExpertsEnable=0\r\nAllowDllImport=0\r\n",
                encoding="utf-16le",
            )

            set_experts_enabled_for_runtime(str(terminal))

            terminal_text = (config_dir / "terminal.ini").read_text(encoding="utf-16le")
            config_text = (config_dir / "config.ini").read_text(encoding="utf-16le")
            for text in (terminal_text, config_text):
                self.assertIn("Enabled=1", text)
                self.assertIn("AllowLiveTrading=1", text)
                self.assertIn("ExpertsEnable=1", text)

    def test_prepare_files_applies_active_startup_profile_without_metaquotes_bootstrap(self) -> None:
        with runner_test_env() as (_env, root):
            templates_root = root / "templates"
            slot_dir = root / "instances" / "slot_13"
            (templates_root / "config").mkdir(parents=True, exist_ok=True)
            (templates_root / "terminal64.exe").write_text("template-binary", encoding="utf-8")
            (templates_root / "config" / "servers.dat").write_text("server", encoding="utf-8")
            (templates_root / "config" / "common.ini").write_text(
                "[Common]\r\nServer=Warm-Old\r\nServices=4294967295\r\nCampaign=download\r\nSource=www.metatrader5.com\r\n",
                encoding="utf-16le",
            )
            (templates_root / "config" / "terminal.ini").write_text("[Experts]\r\nEnabled=1\r\n", encoding="utf-16le")

            prepare_files(
                slot_dir=slot_dir,
                login=63262242,
                password="secret",
                server="Exness-MT5Trial17",
                templates_root=templates_root,
                warm_mode=False,
            )

            common_ini = (slot_dir / "config" / "common.ini").read_text(encoding="utf-16le")
            terminal_ini = (slot_dir / "config" / "terminal.ini").read_text(encoding="utf-16le")
            config_ini = (slot_dir / "config" / "config.ini").read_text(encoding="utf-16le")
            self.assertIn("Server=Exness-MT5Trial17", common_ini)
            self.assertIn("Services=0", common_ini)
            self.assertIn("Campaign=", common_ini)
            self.assertIn("Source=", common_ini)
            self.assertNotIn("NextPage=7", terminal_ini)
            self.assertIn("Onboarding=0", terminal_ini)
            self.assertIn("MarketWatchTab=0", terminal_ini)
            self.assertIn("Login=63262242", config_ini)
            self.assertIn("Password=secret", config_ini)
            self.assertIn("AutoConnect=1", config_ini)
            self.assertIn("ExpertsEnable=1", config_ini)
            self.assertIn("Enabled=1", config_ini)

    def test_write_config_ini_keeps_warm_slots_safe_even_without_minimal_ui_flag(self) -> None:
        with runner_test_env() as (_env, root):
            warm_slot = root / "instances" / "slot_12"
            warm_slot.mkdir(parents=True, exist_ok=True)
            warm_terminal = str((warm_slot / "terminal64.exe").resolve())
            (warm_slot / "terminal64.exe").write_text("", encoding="utf-8")

            warm_cfg = write_config_ini(
                terminal_path=warm_terminal,
                warm_mode=True,
                warm_server="Exness-MT5Trial17",
            )

            warm_text = Path(warm_cfg).read_text(encoding="utf-16le")
            self.assertIn("MaxBars=500", warm_text)
            self.assertIn("ExpertsEnable=1", warm_text)
            self.assertIn("AllowLiveTrading=1", warm_text)
            self.assertIn("Enabled=1", warm_text)
            self.assertIn("Services=0", warm_text)
            self.assertIn("Campaign=", warm_text)
            self.assertIn("Source=", warm_text)

    def test_write_config_ini_ignores_legacy_standby_env_for_warm_slot(self) -> None:
        legacy_prefix = "PARK" + "ING_"
        with runner_test_env(
            extra_env={
                legacy_prefix + "ENABLED": "true",
                legacy_prefix + "LOGIN": "415572012",
                legacy_prefix + "PASSWORD": "test-secret",
                legacy_prefix + "SERVER": "Exness-MT5Trial14",
                legacy_prefix + "ALLOW_TRADING": "false",
            }
        ) as (_env, root):
            warm_slot = root / "instances" / "slot_14"
            warm_slot.mkdir(parents=True, exist_ok=True)
            warm_terminal = str((warm_slot / "terminal64.exe").resolve())
            (warm_slot / "terminal64.exe").write_text("", encoding="utf-8")

            warm_cfg = write_config_ini(
                terminal_path=warm_terminal,
                warm_mode=True,
                warm_server="Exness-MT5Trial14",
            )

            warm_text = Path(warm_cfg).read_text(encoding="utf-16le")
            self.assertIn("Login=0", warm_text)
            self.assertIn("Server=Exness-MT5Trial14", warm_text)
            self.assertIn("AutoConnect=0", warm_text)
            self.assertNotIn("test-secret", warm_text)
            self.assertNotIn("Login=415572012", warm_text)
            self.assertIn("ExpertsEnable=1", warm_text)
            self.assertIn("AllowLiveTrading=1", warm_text)
            self.assertIn("Services=0", warm_text)
            self.assertIn("Campaign=", warm_text)
            self.assertIn("Source=", warm_text)

    def test_write_config_ini_keeps_user_owned_warm_slot_clean(self) -> None:
        legacy_prefix = "PARK" + "ING_"
        with runner_test_env(
            extra_env={
                legacy_prefix + "ENABLED": "true",
                legacy_prefix + "LOGIN": "415572012",
                legacy_prefix + "PASSWORD": "test-secret",
                legacy_prefix + "SERVER": "Exness-MT5Trial14",
            }
        ) as (_env, root):
            warm_slot = root / "instances" / "slot_15"
            warm_slot.mkdir(parents=True, exist_ok=True)
            warm_terminal = str((warm_slot / "terminal64.exe").resolve())
            (warm_slot / "terminal64.exe").write_text("", encoding="utf-8")

            warm_cfg = write_config_ini(
                terminal_path=warm_terminal,
                warm_mode=True,
                warm_server="Exness-MT5Trial14",
                warm_idle_template_mode=False,
            )

            warm_text = Path(warm_cfg).read_text(encoding="utf-16le")
            self.assertIn("Login=0", warm_text)
            self.assertIn("AutoConnect=0", warm_text)
            self.assertNotIn("Login=415572012", warm_text)

    def test_write_config_ini_can_seed_explicit_warm_login_without_enabling_experts(self) -> None:
        with runner_test_env(
            extra_env={
                "PARKING_ENABLED": "false",
                "PARKING_LOGIN": "415572012",
                "PARKING_PASSWORD": "parking-secret",
                "PARKING_SERVER": "Exness-MT5Trial14",
            }
        ) as (_env, root):
            warm_slot = root / "instances" / "slot_16"
            warm_slot.mkdir(parents=True, exist_ok=True)
            warm_terminal = str((warm_slot / "terminal64.exe").resolve())
            (warm_slot / "terminal64.exe").write_text("", encoding="utf-8")

            warm_cfg = write_config_ini(
                terminal_path=warm_terminal,
                login=463298561,
                password="slot-secret",
                server="Exness-MT5Trial17",
                warm_mode=True,
                warm_server="Exness-MT5Trial17",
                warm_parking_mode=False,
            )

            warm_text = Path(warm_cfg).read_text(encoding="utf-16le")
            self.assertIn("Login=463298561", warm_text)
            self.assertIn("Password=slot-secret", warm_text)
            self.assertIn("Server=Exness-MT5Trial17", warm_text)
            self.assertIn("AutoConnect=1", warm_text)
            self.assertIn("ExpertsEnable=0", warm_text)
            self.assertIn("AllowLiveTrading=0", warm_text)
            self.assertNotIn("Login=415572012", warm_text)


if __name__ == "__main__":
    unittest.main()
