from __future__ import annotations

import unittest
from typing import Any

from trading_telemetry import build_base_event_context
from trading_telemetry.privacy import contains_secret_key
from trading_telemetry_agent.config import AgentConfig
from trading_telemetry_agent.fake_mt5 import FakeMT5
from trading_telemetry_agent.poller import TradingTelemetryAgent


def payload_has_secret(events: list[dict[str, Any]]) -> bool:
    return any(contains_secret_key(event.get("payload", {})) for event in events)


class AgentPrivacyTests(unittest.TestCase):
    def test_account_secret_is_removed_from_heartbeat_payload(self) -> None:
        fake_mt5 = FakeMT5(account={"login": "12345678", "password": "should-not-emit"})
        context = build_base_event_context(account_id="account_demo", slot_id="slot_001")
        config = AgentConfig(symbols=("EURUSD",), sink="noop")
        agent = TradingTelemetryAgent(mt5_client=fake_mt5, context=context, config=config)

        events = agent.poll_once()

        self.assertFalse(payload_has_secret(events))
        heartbeat = events[0]
        self.assertNotIn("password", heartbeat["payload"]["account_snapshot"])

    def test_nested_secret_in_order_is_removed_before_emit(self) -> None:
        fake_mt5 = FakeMT5(
            orders=[
                {
                    "ticket": 9001,
                    "symbol": "EURUSD",
                    "volume_initial": 0.03,
                    "extra": {"token": "should-not-emit"},
                }
            ]
        )
        context = build_base_event_context(account_id="account_demo", slot_id="slot_001")
        config = AgentConfig(sink="noop", emit_baseline=True)
        agent = TradingTelemetryAgent(mt5_client=fake_mt5, context=context, config=config)

        events = agent.poll_once()

        self.assertFalse(payload_has_secret(events))


if __name__ == "__main__":
    unittest.main()
