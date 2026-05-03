"""CLI entrypoint for the read-only telemetry agent."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from trading_telemetry import build_base_event_context
from trading_telemetry_agent.config import AgentConfig
from trading_telemetry_agent.mt5_gateway import initialize_existing_terminal, load_mt5_module
from trading_telemetry_agent.poller import TradingTelemetryAgent


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Read-only MT5 telemetry observer")
    parser.add_argument("--live", action="store_true", help="Use live MetaTrader5 module")
    parser.add_argument("--terminal-path", default=None)
    parser.add_argument("--symbol", action="append", default=[])
    parser.add_argument("--timeframe", default=None)
    parser.add_argument("--poll-interval-seconds", type=float, default=1.0)
    parser.add_argument("--history-lookback-minutes", type=int, default=60)
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--emit-baseline", action="store_true")
    parser.add_argument("--sink", choices=["stdout", "file", "noop"], default="stdout")
    parser.add_argument("--file-path", default=None)
    parser.add_argument("--customer-id", default=None)
    parser.add_argument("--account-id", default=None)
    parser.add_argument("--deployment-id", default=None)
    parser.add_argument("--bot-id", default="observed-mt5")
    parser.add_argument("--bot-version", default=None)
    parser.add_argument("--runner-id", default=None)
    parser.add_argument("--slot-id", default=None)
    parser.add_argument("--mt5-login", default=None)
    parser.add_argument("--broker-server", default=None)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if not args.live:
        print("Refusing to run without --live. Use examples/run_fake_agent_once.py for mock mode.")
        return 2

    mt5 = load_mt5_module(required=True)
    initialized = initialize_existing_terminal(mt5, terminal_path=args.terminal_path)
    if not initialized:
        print("MetaTrader5 initialize failed for observer mode", file=sys.stderr)
        return 1

    context = build_base_event_context(
        customer_id=args.customer_id,
        account_id=args.account_id,
        deployment_id=args.deployment_id,
        bot_id=args.bot_id,
        bot_version=args.bot_version,
        runner_id=args.runner_id,
        slot_id=args.slot_id,
        mt5_login=args.mt5_login,
        broker_server=args.broker_server,
    )
    config = AgentConfig(
        symbols=tuple(args.symbol),
        timeframe=args.timeframe,
        poll_interval_seconds=args.poll_interval_seconds,
        history_lookback_minutes=args.history_lookback_minutes,
        emit_baseline=args.emit_baseline,
        sink=args.sink,
        file_path=Path(args.file_path) if args.file_path else None,
    )
    agent = TradingTelemetryAgent(mt5_client=mt5, context=context, config=config)
    if args.once:
        agent.poll_once()
        return 0
    agent.run_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
