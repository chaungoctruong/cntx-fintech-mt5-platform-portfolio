from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from trading_telemetry import TelemetryEmitter, build_base_event_context, new_correlation_id


def main() -> None:
    context = build_base_event_context(
        customer_id="customer_demo",
        account_id="account_demo",
        deployment_id="deployment_demo",
        bot_id="ema_research_bot",
        bot_version="1.0.0",
        runner_id="runner_win_01",
        slot_id="slot_001",
        mt5_login="12345678",
        broker_server="DemoBroker-Server",
    )
    emitter = TelemetryEmitter(context, sink="stdout")
    emitter.emit_signal_generated(
        symbol="XAUUSD",
        timeframe="M15",
        correlation_id=new_correlation_id("trade"),
        direction="buy",
        confidence=0.72,
        reason="ema_cross_with_pullback",
        indicators={
            "ema_fast": 2361.25,
            "ema_slow": 2358.7,
            "rsi": 58.2,
            "atr": 4.1,
        },
        market_snapshot={
            "bid": 2361.2,
            "ask": 2361.38,
            "spread": 0.18,
            "session": "London",
            "regime": "trend",
        },
        risk_snapshot={
            "risk_percent": 0.5,
            "intended_lot": 0.03,
            "max_daily_loss_remaining": 120.0,
        },
    )


if __name__ == "__main__":
    main()
