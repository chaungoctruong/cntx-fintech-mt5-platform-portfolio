from __future__ import annotations

import json
import logging
import os
import unittest
from pathlib import Path
from unittest.mock import patch

from runner.app.orchestrator.process_manager import ProcessManager
from runner.control_plane.client import hydrate_start_command
from runner.models.slot_runtime import SlotRuntimeRecord
from runner.runtime_launcher.launcher import RuntimeLauncher
from runner.schemas.commands import BotPackageSpec, RuntimeLanguage
from tests.test_support import build_command, runner_test_env


class GsAlgoRuntimeLauncherTests(unittest.TestCase):
    def test_builds_runtime_config_outside_bot_source(self) -> None:
        with runner_test_env(
            max_slots=2,
            extra_env={"BOT_TRADING_ROOT": ""},
        ) as (env, root):
            source_root = root / "GsAlgo"
            (source_root / "deploy").mkdir(parents=True, exist_ok=True)
            (source_root / "bot.py").write_text("print('bot')\n", encoding="utf-8")
            (source_root / "deploy" / "worker.config.template.json").write_text(
                json.dumps(
                    {
                        "mode": "live_mt5",
                        "data_source": "mt5",
                        "symbol": "XAUUSD",
                        "state": {"dsn": "postgresql://template", "schema": "template"},
                        "mt5": {"magic": 88001, "comment": "GsAlgo"},
                        "logging": {"level": "INFO", "directory": "logs", "json_file": "bot.jsonl"},
                    }
                ),
                encoding="utf-8",
            )
            with patch.dict(
                os.environ,
                {
                    "BOT_TRADING_ROOT": str(root),
                    "RUNNER_GSALGO_SOURCE_ROOT": "runner://test-node/GsAlgo",
                    "BACKEND_URL": "https://backend.example",
                    "RUNNER_GSALGO_DEFAULT_WARMUP_BARS": "500",
                },
                clear=False,
            ):
                env.bot_trading_root = str(root)
                process_manager = ProcessManager(env, logging.getLogger("gsalgo-test"))
                launcher = RuntimeLauncher(env, process_manager, logging.getLogger("gsalgo-test"))
                command = build_command(payload={"symbol": "XAUUSD.G"})
                command.account.password = "gsalgo-runtime-password"
                command.bot = BotPackageSpec(
                    bot_name="gsalgo_mt5_bot",
                    bot_version="v0.1.2",
                    runtime_language=RuntimeLanguage.PYTHON,
                    entrypoint="bot.py",
                    config_path="",
                    resource_hints={"runtime_adapter": "gsalgo"},
                )
                command.strategy_params = {"trade_qty": 0.01}
                record = SlotRuntimeRecord(
                    slot_id="slot_01",
                    runner_id=env.node_id,
                    runner_profile="normal",
                    sticky_account_id=command.account_id,
                    terminal_path=str((root / "slots" / "slot_01" / "terminal64.exe").resolve()),
                )

                payload = launcher.build_job_payload(command, record)

            external = payload["external_bot_runtime"]
            config_path = Path(external["config_path"])
            self.assertTrue(config_path.is_file())
            self.assertEqual(Path(external["source_root"]), source_root.resolve())
            self.assertTrue(str(config_path).startswith(str(env.storage_dir)))
            self.assertFalse(str(config_path).startswith(str(source_root)))
            self.assertEqual(payload["strategy_id"], "gsalgo_mt5_bot")
            self.assertTrue(payload["external_runtime_owns_mt5"])

            config = json.loads(config_path.read_text(encoding="utf-8"))
            self.assertEqual(config["symbol"], "XAUUSD.G")
            self.assertEqual(config["warmup_bars"], 500)
            self.assertEqual(config["trade_qty"], 0.01)
            self.assertEqual(config["state"]["mode"], "backend_api")
            self.assertEqual(config["state"]["backend_url"], "https://backend.example")
            self.assertEqual(config["state"]["api_prefix"], "/api/v2/runner/bot-state/gsalgo")
            self.assertNotIn("dsn", config["state"])
            self.assertEqual(config["mt5"]["terminal_path"], record.terminal_path)
            self.assertEqual(config["mt5"]["login"], int(command.login))
            self.assertEqual(config["mt5"]["password"], command.account.password)
            self.assertEqual(config["mt5"]["password_storage"], "plaintext_external_runtime_config")
            self.assertEqual(config["mt5"]["server"], command.server)
            self.assertGreater(int(config["mt5"]["magic"]), 0)
            self.assertNotIn(command.account.password, json.dumps(payload))

            active_job = launcher.save_active_job(command.account_id, payload)
            self.assertTrue(active_job.is_file())
            launcher.cleanup_slot(record)
            self.assertFalse(active_job.exists())
            self.assertFalse(config_path.exists())

    def test_gsalgo_defaults_exness_symbol_when_start_payload_missing_symbol(self) -> None:
        with runner_test_env(
            max_slots=2,
            extra_env={"BOT_TRADING_ROOT": ""},
        ) as (env, root):
            source_root = root / "GsAlgo"
            (source_root / "deploy").mkdir(parents=True, exist_ok=True)
            (source_root / "bot.py").write_text("print('bot')\n", encoding="utf-8")
            (source_root / "deploy" / "worker.config.template.json").write_text(
                json.dumps(
                    {
                        "mode": "live_mt5",
                        "data_source": "mt5",
                        "symbol": "XAUUSD.G",
                        "state": {"dsn": "postgresql://template", "schema": "template"},
                        "mt5": {"magic": 88001, "comment": "GsAlgo"},
                    }
                ),
                encoding="utf-8",
            )
            with patch.dict(
                os.environ,
                {
                    "BOT_TRADING_ROOT": str(root),
                    "RUNNER_GSALGO_SOURCE_ROOT": "runner://test-node/GsAlgo",
                    "RUNNER_GSALGO_DEFAULT_SYMBOL": "",
                    "BACKEND_URL": "https://backend.example",
                },
                clear=False,
            ):
                env.bot_trading_root = str(root)
                process_manager = ProcessManager(env, logging.getLogger("gsalgo-test"))
                launcher = RuntimeLauncher(env, process_manager, logging.getLogger("gsalgo-test"))
                command = build_command(payload={})
                command.bot = BotPackageSpec(
                    bot_name="gsalgo_mt5_bot",
                    bot_version="v0.1.2",
                    runtime_language=RuntimeLanguage.PYTHON,
                    entrypoint="bot.py",
                    config_path="",
                    resource_hints={"runtime_adapter": "gsalgo"},
                )
                command.strategy_params = {"trade_qty": 0.01}
                command.broker_metadata = {"broker": "Exness"}
                record = SlotRuntimeRecord(
                    slot_id="slot_01",
                    runner_id=env.node_id,
                    runner_profile="normal",
                    sticky_account_id=command.account_id,
                    terminal_path=str((root / "slots" / "slot_01" / "terminal64.exe").resolve()),
                )

                payload = launcher.build_job_payload(command, record)

            self.assertEqual(payload["symbol"], "XAUUSDm")
            self.assertEqual(payload["symbols"], ["XAUUSDm"])
            config = json.loads(Path(payload["external_bot_runtime"]["config_path"]).read_text(encoding="utf-8"))
            self.assertEqual(config["symbol"], "XAUUSDm")

    def test_maps_linux_trading_contract_to_gsalgo_runtime_config(self) -> None:
        with runner_test_env(
            max_slots=2,
            extra_env={"BOT_TRADING_ROOT": ""},
        ) as (env, root):
            source_root = root / "GsAlgo"
            (source_root / "deploy").mkdir(parents=True, exist_ok=True)
            (source_root / "bot.py").write_text("print('bot')\n", encoding="utf-8")
            (source_root / "deploy" / "worker.config.template.json").write_text(
                json.dumps(
                    {
                        "mode": "live_mt5",
                        "data_source": "mt5",
                        "symbol": "XAUUSD",
                        "trade_qty": 0.01,
                        "sl_points": 5.0,
                        "tp_points": 5.0,
                        "warmup_bars": 5000,
                        "dca": {"enabled": True, "max_entries": 1, "volume_multiplier": 1.0},
                        "mt5": {"magic": 88001, "comment": "GsAlgo"},
                    }
                ),
                encoding="utf-8",
            )
            with patch.dict(
                os.environ,
                {
                    "BOT_TRADING_ROOT": str(root),
                    "RUNNER_GSALGO_SOURCE_ROOT": "runner://test-node/GsAlgo",
                    "RUNNER_GSALGO_DEFAULT_WARMUP_BARS": "",
                    "BACKEND_URL": "https://backend.example",
                },
                clear=False,
            ):
                env.bot_trading_root = str(root)
                process_manager = ProcessManager(env, logging.getLogger("gsalgo-test"))
                launcher = RuntimeLauncher(env, process_manager, logging.getLogger("gsalgo-test"))
                command = build_command(payload={"symbol": "XAUUSD.G"})
                command.bot = BotPackageSpec(
                    bot_name="gsalgo_mt5_bot",
                    bot_version="v0.1.2",
                    runtime_language=RuntimeLanguage.PYTHON,
                    entrypoint="bot.py",
                    config_path="",
                    resource_hints={"runtime_adapter": "gsalgo"},
                )
                command.strategy_params = {
                    "trading": {
                        "lot_size": 0.03,
                        "stop_loss": 7.5,
                        "take_profit": 9.25,
                        "trading_unit": "price_distance",
                        "dca_enabled": False,
                    }
                }
                record = SlotRuntimeRecord(
                    slot_id="slot_01",
                    runner_id=env.node_id,
                    runner_profile="normal",
                    sticky_account_id=command.account_id,
                    terminal_path=str((root / "slots" / "slot_01" / "terminal64.exe").resolve()),
                )

                payload = launcher.build_job_payload(command, record)

            config = json.loads(Path(payload["external_bot_runtime"]["config_path"]).read_text(encoding="utf-8"))
            self.assertEqual(config["trade_qty"], 0.03)
            self.assertEqual(config["sl_points"], 7.5)
            self.assertEqual(config["tp_points"], 9.25)
            self.assertEqual(config["warmup_bars"], 5000)
            self.assertFalse(config["dca"]["enabled"])
            self.assertEqual(config["dca"]["max_entries"], 1)

    def test_maps_payload_config_trading_contract_to_gsalgo_runtime_config(self) -> None:
        with runner_test_env(
            max_slots=2,
            extra_env={"BOT_TRADING_ROOT": ""},
        ) as (env, root):
            source_root = root / "GsAlgo"
            (source_root / "deploy").mkdir(parents=True, exist_ok=True)
            (source_root / "bot.py").write_text("print('bot')\n", encoding="utf-8")
            (source_root / "deploy" / "worker.config.template.json").write_text(
                json.dumps(
                    {
                        "mode": "live_mt5",
                        "data_source": "mt5",
                        "symbol": "XAUUSD",
                        "trade_qty": 0.01,
                        "sl_points": 5.0,
                        "tp_points": 5.0,
                        "dca": {"enabled": True, "max_entries": 1, "volume_multiplier": 1.0},
                        "mt5": {"magic": 88001, "comment": "GsAlgo"},
                    }
                ),
                encoding="utf-8",
            )
            with patch.dict(
                os.environ,
                {
                    "BOT_TRADING_ROOT": str(root),
                    "RUNNER_GSALGO_SOURCE_ROOT": "runner://test-node/GsAlgo",
                    "BACKEND_URL": "https://backend.example",
                },
                clear=False,
            ):
                env.bot_trading_root = str(root)
                process_manager = ProcessManager(env, logging.getLogger("gsalgo-test"))
                launcher = RuntimeLauncher(env, process_manager, logging.getLogger("gsalgo-test"))
                command = build_command(
                    payload={
                        "config": {
                            "trading": {
                                "lot_size": 0.04,
                                "stop_loss": 8,
                                "take_profit": 11,
                                "trading_unit": "points",
                                "dca_enabled": "off",
                            }
                        }
                    }
                )
                command.bot = BotPackageSpec(
                    bot_name="gsalgo_mt5_bot",
                    bot_version="v0.1.2",
                    runtime_language=RuntimeLanguage.PYTHON,
                    entrypoint="bot.py",
                    config_path="",
                    resource_hints={"runtime_adapter": "gsalgo"},
                )
                command.strategy_params = {}
                record = SlotRuntimeRecord(
                    slot_id="slot_01",
                    runner_id=env.node_id,
                    runner_profile="normal",
                    sticky_account_id=command.account_id,
                    terminal_path=str((root / "slots" / "slot_01" / "terminal64.exe").resolve()),
                )

                payload = launcher.build_job_payload(command, record)

            config = json.loads(Path(payload["external_bot_runtime"]["config_path"]).read_text(encoding="utf-8"))
            self.assertEqual(config["trade_qty"], 0.04)
            self.assertEqual(config["sl_points"], 8)
            self.assertEqual(config["tp_points"], 11)
            self.assertFalse(config["dca"]["enabled"])

    def test_hydrated_linux_package_trading_config_reaches_gsalgo_runtime_config(self) -> None:
        with runner_test_env(
            max_slots=2,
            extra_env={"BOT_TRADING_ROOT": ""},
        ) as (env, root):
            source_root = root / "GsAlgo"
            (source_root / "deploy").mkdir(parents=True, exist_ok=True)
            (source_root / "bot.py").write_text("print('bot')\n", encoding="utf-8")
            (source_root / "deploy" / "worker.config.template.json").write_text(
                json.dumps(
                    {
                        "mode": "live_mt5",
                        "data_source": "mt5",
                        "symbol": "XAUUSD",
                        "trade_qty": 0.01,
                        "sl_points": 5.0,
                        "tp_points": 5.0,
                        "dca": {"enabled": True, "max_entries": 1, "volume_multiplier": 1.0},
                        "mt5": {"magic": 88001, "comment": "GsAlgo"},
                    }
                ),
                encoding="utf-8",
            )
            with patch.dict(
                os.environ,
                {
                    "BOT_TRADING_ROOT": str(root),
                    "RUNNER_GSALGO_SOURCE_ROOT": "runner://test-node/GsAlgo",
                    "BACKEND_URL": "https://backend.example",
                },
                clear=False,
            ):
                env.bot_trading_root = str(root)
                process_manager = ProcessManager(env, logging.getLogger("gsalgo-test"))
                launcher = RuntimeLauncher(env, process_manager, logging.getLogger("gsalgo-test"))
                command = build_command(payload={})
                command.strategy_params = {}
                package_payload = {
                    "deployment_id": command.deployment_id,
                    "account_id": command.account_id,
                    "account": {
                        "account_id": command.account_id,
                        "login": command.login,
                        "password": command.account.password,
                        "server": command.server,
                        "broker": command.account.broker,
                    },
                    "binding": {
                        "runner_id": env.node_id,
                        "slot_id": "slot-01",
                        "binding_state": "active",
                    },
                    "deployment": {
                        "deployment_id": command.deployment_id,
                        "bot_name": "gsalgo_mt5_bot",
                        "profile_class": "normal",
                        "config_contract_version": 1,
                        "config": {
                            "trading": {
                                "lot_size": 0.05,
                                "stop_loss": 6.5,
                                "take_profit": 12.5,
                                "trading_unit": "price_distance",
                                "dca_enabled": False,
                            }
                        },
                    },
                    "bot": {
                        "bot_id": "GsAlgo",
                        "bot_name": "gsalgo_mt5_bot",
                        "language": "python",
                        "version": "v0.1.2",
                        "profile_class": "normal",
                        "runtime_entry": "bot.py",
                        "resource_hints": {"runtime_adapter": "gsalgo"},
                    },
                }
                hydrated = hydrate_start_command(command, package_payload)
                record = SlotRuntimeRecord(
                    slot_id="slot_01",
                    runner_id=env.node_id,
                    runner_profile="normal",
                    sticky_account_id=hydrated.account_id,
                    terminal_path=str((root / "slots" / "slot_01" / "terminal64.exe").resolve()),
                )

                payload = launcher.build_job_payload(hydrated, record)

            config = json.loads(Path(payload["external_bot_runtime"]["config_path"]).read_text(encoding="utf-8"))
            self.assertEqual(config["trade_qty"], 0.05)
            self.assertEqual(config["sl_points"], 6.5)
            self.assertEqual(config["tp_points"], 12.5)
            self.assertFalse(config["dca"]["enabled"])

    def test_gsalgo_runtime_requires_backend_state_url(self) -> None:
        with runner_test_env(max_slots=2, extra_env={"BOT_TRADING_ROOT": ""}) as (env, root):
            source_root = root / "GsAlgo"
            (source_root / "deploy").mkdir(parents=True, exist_ok=True)
            (source_root / "bot.py").write_text("print('bot')\n", encoding="utf-8")
            (source_root / "deploy" / "worker.config.template.json").write_text(
                json.dumps({"state": {"dsn": "postgresql://postgres@localhost:5432/gsalgo"}, "mt5": {}}),
                encoding="utf-8",
            )
            with patch.dict(
                os.environ,
                {
                    "BOT_TRADING_ROOT": str(root),
                    "RUNNER_GSALGO_SOURCE_ROOT": "runner://test-node/GsAlgo",
                    "BACKEND_URL": "",
                    "RUNNER_CONTROL_PLANE_URL": "",
                    "RUNNER_GSALGO_STATE_BACKEND_URL": "",
                    "RUNNER_GSALGO_POSTGRES_DSN": "",
                    "GSALGO_POSTGRES_DSN": "",
                },
                clear=False,
            ):
                env.bot_trading_root = str(root)
                process_manager = ProcessManager(env, logging.getLogger("gsalgo-test"))
                launcher = RuntimeLauncher(env, process_manager, logging.getLogger("gsalgo-test"))
                command = build_command(payload={"symbol": "XAUUSD.G"})
                command.bot = BotPackageSpec(
                    bot_name="gsalgo_mt5_bot",
                    bot_version="v0.1.2",
                    runtime_language=RuntimeLanguage.PYTHON,
                    entrypoint="bot.py",
                    config_path="",
                    resource_hints={"runtime_adapter": "gsalgo"},
                )
                record = SlotRuntimeRecord(
                    slot_id="slot_01",
                    runner_id=env.node_id,
                    runner_profile="normal",
                    sticky_account_id=command.account_id,
                    terminal_path=str((root / "slots" / "slot_01" / "terminal64.exe").resolve()),
                )

                with self.assertRaisesRegex(RuntimeError, "missing_gsalgo_state_backend_url"):
                    launcher.build_job_payload(command, record)

    def test_gsalgo_runtime_disables_direct_postgres_state_by_default(self) -> None:
        with runner_test_env(max_slots=2, extra_env={"BOT_TRADING_ROOT": ""}) as (env, root):
            source_root = root / "GsAlgo"
            (source_root / "deploy").mkdir(parents=True, exist_ok=True)
            (source_root / "bot.py").write_text("print('bot')\n", encoding="utf-8")
            (source_root / "deploy" / "worker.config.template.json").write_text(
                json.dumps({"mt5": {}}),
                encoding="utf-8",
            )
            with patch.dict(
                os.environ,
                {
                    "BOT_TRADING_ROOT": str(root),
                    "RUNNER_GSALGO_SOURCE_ROOT": "runner://test-node/GsAlgo",
                    "RUNNER_GSALGO_STATE_MODE": "postgres",
                    "RUNNER_GSALGO_POSTGRES_DSN": "postgresql://postgres@localhost:5432/gsalgo",
                    "RUNNER_GSALGO_ALLOW_LOCAL_POSTGRES_DSN": "false",
                },
                clear=False,
            ):
                env.bot_trading_root = str(root)
                process_manager = ProcessManager(env, logging.getLogger("gsalgo-test"))
                launcher = RuntimeLauncher(env, process_manager, logging.getLogger("gsalgo-test"))
                command = build_command(payload={"symbol": "XAUUSD.G"})
                command.bot = BotPackageSpec(
                    bot_name="gsalgo_mt5_bot",
                    bot_version="v0.1.2",
                    runtime_language=RuntimeLanguage.PYTHON,
                    entrypoint="bot.py",
                    config_path="",
                    resource_hints={"runtime_adapter": "gsalgo"},
                )
                record = SlotRuntimeRecord(
                    slot_id="slot_01",
                    runner_id=env.node_id,
                    runner_profile="normal",
                    sticky_account_id=command.account_id,
                    terminal_path=str((root / "slots" / "slot_01" / "terminal64.exe").resolve()),
                )

                with self.assertRaisesRegex(RuntimeError, "direct_gsalgo_postgres_state_disabled"):
                    launcher.build_job_payload(command, record)

    def test_gsalgo_runtime_legacy_direct_postgres_still_validates_dsn_when_enabled(self) -> None:
        with runner_test_env(max_slots=2, extra_env={"BOT_TRADING_ROOT": ""}) as (env, root):
            source_root = root / "GsAlgo"
            (source_root / "deploy").mkdir(parents=True, exist_ok=True)
            (source_root / "bot.py").write_text("print('bot')\n", encoding="utf-8")
            (source_root / "deploy" / "worker.config.template.json").write_text(
                json.dumps({"mt5": {}}),
                encoding="utf-8",
            )
            with patch.dict(
                os.environ,
                {
                    "BOT_TRADING_ROOT": str(root),
                    "RUNNER_GSALGO_SOURCE_ROOT": "runner://test-node/GsAlgo",
                    "RUNNER_GSALGO_STATE_MODE": "postgres",
                    "RUNNER_GSALGO_ALLOW_DIRECT_POSTGRES_STATE": "true",
                    "RUNNER_GSALGO_POSTGRES_DSN": "postgresql://postgres@localhost:5432/gsalgo",
                    "RUNNER_GSALGO_ALLOW_LOCAL_POSTGRES_DSN": "false",
                },
                clear=False,
            ):
                env.bot_trading_root = str(root)
                process_manager = ProcessManager(env, logging.getLogger("gsalgo-test"))
                launcher = RuntimeLauncher(env, process_manager, logging.getLogger("gsalgo-test"))
                command = build_command(payload={"symbol": "XAUUSD.G"})
                command.bot = BotPackageSpec(
                    bot_name="gsalgo_mt5_bot",
                    bot_version="v0.1.2",
                    runtime_language=RuntimeLanguage.PYTHON,
                    entrypoint="bot.py",
                    config_path="",
                    resource_hints={"runtime_adapter": "gsalgo"},
                )
                record = SlotRuntimeRecord(
                    slot_id="slot_01",
                    runner_id=env.node_id,
                    runner_profile="normal",
                    sticky_account_id=command.account_id,
                    terminal_path=str((root / "slots" / "slot_01" / "terminal64.exe").resolve()),
                )

                with self.assertRaisesRegex(RuntimeError, "unsafe_gsalgo_postgres_dsn_localhost"):
                    launcher.build_job_payload(command, record)


if __name__ == "__main__":
    unittest.main()
