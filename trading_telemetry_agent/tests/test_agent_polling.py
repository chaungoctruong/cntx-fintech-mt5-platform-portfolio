from __future__ import annotations

import unittest

from trading_telemetry import build_base_event_context
from trading_telemetry_agent.config import AgentConfig
from trading_telemetry_agent.fake_mt5 import FakeMT5
from trading_telemetry_agent.poller import TradingTelemetryAgent


class AgentPollingTests(unittest.TestCase):
    def make_agent(self, fake_mt5: FakeMT5, *, emit_baseline: bool = False) -> TradingTelemetryAgent:
        context = build_base_event_context(
            account_id="account_demo",
            deployment_id="deployment_demo",
            bot_id="observed-mt5",
            runner_id="runner_win_01",
            slot_id="slot_001",
            mt5_login="12345678",
            broker_server="DemoBroker-Server",
        )
        config = AgentConfig(
            symbols=("EURUSD",),
            timeframe="M15",
            emit_baseline=emit_baseline,
            sink="noop",
        )
        return TradingTelemetryAgent(mt5_client=fake_mt5, context=context, config=config)

    def test_detects_new_order_position_and_deal_after_baseline(self) -> None:
        fake_mt5 = FakeMT5()
        agent = self.make_agent(fake_mt5)

        baseline = agent.poll_once()
        self.assertEqual([event["event_type"] for event in baseline], ["HEARTBEAT"])

        fake_mt5.orders = [
            {"ticket": 9001, "symbol": "EURUSD", "volume_initial": 0.03, "price_open": 1.1}
        ]
        fake_mt5.positions = [
            {"ticket": 7001, "symbol": "EURUSD", "volume": 0.03, "price_open": 1.1}
        ]
        fake_mt5.history_deals = [
            {
                "ticket": 8001,
                "order": 9001,
                "position_id": 7001,
                "symbol": "EURUSD",
                "volume": 0.03,
                "price": 1.1001,
            }
        ]

        events = agent.poll_once()
        event_types = [event["event_type"] for event in events]

        self.assertIn("HEARTBEAT", event_types)
        self.assertIn("ORDER_SENT", event_types)
        self.assertIn("POSITION_OPENED", event_types)
        self.assertIn("ORDER_FILLED", event_types)

    def test_detects_position_update_and_close(self) -> None:
        fake_mt5 = FakeMT5(
            positions=[
                {
                    "ticket": 7001,
                    "symbol": "EURUSD",
                    "volume": 0.03,
                    "price_open": 1.1,
                    "profit": 1.0,
                }
            ]
        )
        agent = self.make_agent(fake_mt5)
        agent.poll_once()

        fake_mt5.positions = [
            {
                "ticket": 7001,
                "symbol": "EURUSD",
                "volume": 0.03,
                "price_open": 1.1,
                "price_current": 1.101,
                "profit": 3.0,
            }
        ]
        updated_events = agent.poll_once()
        self.assertIn("POSITION_UPDATED", [event["event_type"] for event in updated_events])

        fake_mt5.positions = []
        closed_events = agent.poll_once()
        self.assertIn("POSITION_CLOSED", [event["event_type"] for event in closed_events])

    def test_baseline_can_emit_existing_inventory(self) -> None:
        fake_mt5 = FakeMT5(
            positions=[{"ticket": 7001, "symbol": "EURUSD", "volume": 0.03, "price_open": 1.1}]
        )
        agent = self.make_agent(fake_mt5, emit_baseline=True)

        events = agent.poll_once()

        self.assertIn("POSITION_OPENED", [event["event_type"] for event in events])


if __name__ == "__main__":
    unittest.main()
