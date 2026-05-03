from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from trading_telemetry import build_base_event_context
from trading_telemetry_agent.config import AgentConfig
from trading_telemetry_agent.fake_mt5 import FakeMT5
from trading_telemetry_agent.poller import TradingTelemetryAgent


def main() -> None:
    fake_mt5 = FakeMT5(
        orders=[
            {
                "ticket": 90010001,
                "symbol": "EURUSD",
                "volume_initial": 0.03,
                "price_open": 1.0823,
                "sl": 1.0801,
                "tp": 1.0865,
                "time_setup": 1777770000,
            }
        ],
        positions=[
            {
                "ticket": 70030001,
                "symbol": "EURUSD",
                "volume": 0.03,
                "price_open": 1.0823,
                "price_current": 1.0833,
                "profit": 3.0,
                "time": 1777770000,
                "time_update": 1777770300,
            }
        ],
        history_deals=[
            {
                "ticket": 80020001,
                "order": 90010001,
                "position_id": 70030001,
                "symbol": "EURUSD",
                "volume": 0.03,
                "price": 1.08232,
                "commission": -0.21,
                "swap": 0.0,
                "profit": 0.0,
                "time": 1777770001,
            }
        ],
    )
    context = build_base_event_context(
        account_id="account_demo",
        deployment_id="deployment_demo",
        bot_id="observed-mt5",
        runner_id="runner_win_01",
        slot_id="slot_001",
        mt5_login="12345678",
        broker_server="DemoBroker-Server",
    )
    config = AgentConfig(symbols=("EURUSD",), timeframe="M15", emit_baseline=True, sink="stdout")
    agent = TradingTelemetryAgent(mt5_client=fake_mt5, context=context, config=config)
    agent.poll_once()


if __name__ == "__main__":
    main()
