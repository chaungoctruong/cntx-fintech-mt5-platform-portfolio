from __future__ import annotations

import json
import time
import unittest
from types import SimpleNamespace

from tests.test_support import runner_test_env

from runner.control_plane.bot_catalog import available_bot_codes, available_bot_names, discover_bot_catalog
from runner.control_plane.registration import build_runner_registration_payload
from runner.models.slot_runtime import SlotRuntimeRecord, SlotState


class BotCatalogTests(unittest.TestCase):
    def test_discovers_bot_trading_package_from_bootstrap(self) -> None:
        with runner_test_env(extra_env={"NODE_ID": "runner-win-01"}) as (_env, root):
            bot_root = root / "bot-trading"
            package = bot_root / "XAU-60"
            (package / "app").mkdir(parents=True)
            (package / "strategies").mkdir()
            (package / "config" / "strategies").mkdir(parents=True)
            (package / "app" / "bootstrap.py").write_text(
                "\n".join(
                    [
                        'BOT_ID = "XAU-60"',
                        'BOT_NAME = "XAU-60"',
                        'ENTRYPOINT = "app.runner_impl:run"',
                        'PROFILE_CLASS = "light"',
                    ]
                ),
                encoding="utf-8",
            )
            (package / "app" / "runner_impl.py").write_text("def run(): pass\n", encoding="utf-8")
            (package / "strategies" / "smc_scalper.py").write_text("", encoding="utf-8")
            (package / "config" / "strategies" / "trend_break_trauma.yaml").write_text("name: t\n", encoding="utf-8")

            catalog = discover_bot_catalog(bot_root)

            self.assertEqual(catalog["count"], 1)
            bot = catalog["bots"][0]
            self.assertEqual(bot["bot_id"], "XAU-60")
            self.assertEqual(bot["bot_name"], "XAU-60")
            self.assertEqual(bot["entrypoint"], "app.runner_impl:run")
            self.assertEqual(bot["profile_class"], "light")
            self.assertEqual(bot["package_dir"], "XAU-60")
            self.assertEqual(bot["strategy_tags"], ["smc_scalper", "trend_break_trauma"])
            self.assertEqual(available_bot_codes(catalog), ["XAU-60"])
            self.assertEqual(available_bot_names(catalog), ["XAU-60"])

    def test_discovers_gsalgo_package_from_bot_py(self) -> None:
        with runner_test_env() as (_env, root):
            package = root / "bot-trading" / "GsAlgo"
            (package / "deploy").mkdir(parents=True)
            (package / "bot.py").write_text("def main(): pass\n", encoding="utf-8")
            (package / "VERSION").write_text("v0.1.2\n", encoding="utf-8")
            (package / "deploy" / "worker.config.template.json").write_text("{}", encoding="utf-8")

            catalog = discover_bot_catalog(root / "bot-trading")

            self.assertEqual(catalog["count"], 1)
            bot = catalog["bots"][0]
            self.assertEqual(bot["bot_id"], "GsAlgo")
            self.assertEqual(bot["bot_name"], "GsAlgo")
            self.assertEqual(bot["entrypoint"], "bot.py")
            self.assertEqual(bot["config_path"], "deploy/worker.config.template.json")
            self.assertEqual(bot["version"], "v0.1.2")

    def test_manifest_does_not_leak_secret_fields(self) -> None:
        with runner_test_env() as (_env, root):
            package = root / "bot-trading" / "safe-bot"
            package.mkdir(parents=True)
            (package / "bot.json").write_text(
                json.dumps(
                    {
                        "bot_id": "safe-bot",
                        "bot_name": "Safe Bot",
                        "api_token": "do-not-leak",
                        "resource_hints": {"lookback": 100, "password": "do-not-leak"},
                    }
                ),
                encoding="utf-8",
            )

            catalog = discover_bot_catalog(root / "bot-trading")
            rendered = json.dumps(catalog)

            self.assertIn("Safe Bot", rendered)
            self.assertNotIn("do-not-leak", rendered)
            self.assertNotIn("api_token", rendered)
            self.assertNotIn("password", rendered)

    def test_registration_payload_includes_bot_catalog_for_linux_and_mini_app(self) -> None:
        with runner_test_env(max_slots=1, extra_env={"NODE_ID": "runner-win-01"}) as (env, root):
            bot_root = root / "bot-trading"
            package = bot_root / "XAU-60"
            (package / "app").mkdir(parents=True)
            (package / "app" / "bootstrap.py").write_text(
                'BOT_ID = "XAU-60"\nBOT_NAME = "XAU-60"\nENTRYPOINT = "app.runner_impl:run"\n',
                encoding="utf-8",
            )
            env.bot_trading_root = str(bot_root)
            record = SlotRuntimeRecord(
                slot_id="slot_01",
                runner_id=env.node_id,
                runner_profile="normal",
                state=SlotState.READY,
            )

            payload = build_runner_registration_payload(
                env=env,
                runner_id=env.node_id,
                runner_profile="normal",
                records=[record],
                scale_vps={"accepting_new_accounts": True},
            )

            self.assertEqual(payload["available_bots"], ["XAU-60"])
            self.assertEqual(payload["available_bot_names"], ["XAU-60"])
            self.assertEqual(payload["bot_catalog"]["count"], 1)
            self.assertEqual(payload["capabilities"]["bot_catalog"]["bots"][0]["bot_name"], "XAU-60")

    def test_heartbeat_agent_can_append_bot_catalog(self) -> None:
        from runner.monitoring.heartbeat import HeartbeatAgent

        class CapturePublisher:
            def __init__(self) -> None:
                self.events = []

            def publish_async(self, event) -> None:
                self.events.append(event)

        publisher = CapturePublisher()
        slot_manager = SimpleNamespace(metrics_snapshot=lambda: {"slots_ready": 1})
        agent = HeartbeatAgent(
            publisher,
            slot_manager,
            runner_id="runner-win-01",
            interval_sec=3,
            bot_catalog_provider=lambda: {"source": "bot-trading", "count": 1, "bots": [{"bot_name": "XAU-60"}]},
        )

        agent.start()
        deadline = time.time() + 2.0
        try:
            while not publisher.events and time.time() < deadline:
                time.sleep(0.01)
        finally:
            agent.stop()

        self.assertTrue(publisher.events)
        self.assertEqual(publisher.events[0].payload["bot_catalog"]["bots"][0]["bot_name"], "XAU-60")


if __name__ == "__main__":
    unittest.main()
