"""Read-only MT5 telemetry observer built on the trading_telemetry contract."""

from trading_telemetry_agent.config import AgentConfig
from trading_telemetry_agent.fake_mt5 import FakeMT5
from trading_telemetry_agent.mt5_gateway import initialize_existing_terminal, load_mt5_module
from trading_telemetry_agent.poller import TradingTelemetryAgent
from trading_telemetry_agent.state import AgentState, DetectedChange, MT5Snapshot

__all__ = [
    "AgentConfig",
    "AgentState",
    "DetectedChange",
    "FakeMT5",
    "MT5Snapshot",
    "TradingTelemetryAgent",
    "initialize_existing_terminal",
    "load_mt5_module",
]
