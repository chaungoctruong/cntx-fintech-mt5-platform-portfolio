from __future__ import annotations

import sys
from datetime import datetime, timedelta, timezone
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
    correlation_id = new_correlation_id("trade")
    symbol = "EURUSD"
    timeframe = "M15"
    now = datetime.now(timezone.utc)

    emitter.emit_signal_generated(
        symbol=symbol,
        timeframe=timeframe,
        correlation_id=correlation_id,
        direction="buy",
        confidence=0.76,
        reason="trend_pullback_confirmation",
        indicators={"ema_fast": 1.0821, "ema_slow": 1.0804, "rsi": 57.8},
        market_snapshot={"bid": 1.0821, "ask": 1.0823, "spread": 0.0002, "regime": "trend"},
        risk_snapshot={"risk_percent": 0.5, "intended_lot": 0.03},
    )
    emitter.emit_order_intent(
        symbol=symbol,
        timeframe=timeframe,
        correlation_id=correlation_id,
        direction="buy",
        lot=0.03,
        entry_type="market",
        expected_price=1.0823,
        sl=1.0801,
        tp=1.0865,
        reason="signal_accepted_by_risk",
        confidence=0.76,
        risk_percent=0.5,
    )
    emitter.emit_order_sent(
        symbol=symbol,
        timeframe=timeframe,
        correlation_id=correlation_id,
        mt5_order_ticket=90010001,
        requested_price=1.0823,
        requested_lot=0.03,
        requested_sl=1.0801,
        requested_tp=1.0865,
        sent_at=now,
        latency_ms=42,
        broker_response={"retcode": 10009, "comment": "Request completed"},
    )
    emitter.emit_order_filled(
        symbol=symbol,
        timeframe=timeframe,
        correlation_id=correlation_id,
        mt5_order_ticket=90010001,
        mt5_deal_ticket=80020001,
        fill_price=1.08232,
        fill_lot=0.03,
        slippage=0.00002,
        commission=-0.21,
        swap=0.0,
        filled_at=now + timedelta(milliseconds=120),
    )
    emitter.emit_position_closed(
        symbol=symbol,
        timeframe=timeframe,
        correlation_id=correlation_id,
        mt5_position_ticket=70030001,
        open_price=1.08232,
        close_price=1.0865,
        volume=0.03,
        pnl_amount=12.54,
        pnl_percent=0.42,
        opened_at=now + timedelta(milliseconds=120),
        closed_at=now + timedelta(minutes=48),
        exit_reason="take_profit",
    )
    emitter.emit_trade_outcome(
        symbol=symbol,
        timeframe=timeframe,
        correlation_id=correlation_id,
        pnl_amount=12.54,
        pnl_percent=0.42,
        win_loss="win",
        duration_seconds=2880,
        max_favorable_excursion=13.2,
        max_adverse_excursion=-2.1,
        exit_reason="take_profit",
        entry_regime="trend",
        exit_regime="trend",
        spread_at_entry=0.0002,
        slippage_total=0.00002,
    )


if __name__ == "__main__":
    main()
