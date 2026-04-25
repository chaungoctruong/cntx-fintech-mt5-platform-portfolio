from __future__ import annotations

from typing import Any

from runner.models.slot_runtime import RunnerProfileClass
from runner.schemas.commands import (
    AccountCredentials,
    BotPackageSpec,
    CommandType,
    RiskPolicy,
    RunnerCommand,
    RuntimeLanguage,
)
from runner.schemas.events import EventType, RunnerEvent


def sample_start_bot_command() -> RunnerCommand:
    return RunnerCommand(
        command_type=CommandType.START_BOT,
        account=AccountCredentials(
            account_id="mt5-acc-10001",
            login="10001",
            password="secret-password",
            server="Exness-MT5Real6",
            broker="Exness",
        ),
        deployment_id="deploy-20260422-0001",
        bot=BotPackageSpec(
            bot_name="ema-dca-bot",
            bot_version="2026.04.22",
            runtime_language=RuntimeLanguage.PYTHON,
            entrypoint="bot-trading/python/ema_dca/main.py",
            config_path="bot-trading/configs/ema_dca/default.json",
            profile_class=RunnerProfileClass.NORMAL,
            strategy_tags=["ema", "dca", "basket"],
            resource_hints={"lookback": 300, "indicators": 4},
        ),
        risk_policy=RiskPolicy(
            max_orders=20,
            max_basket=6,
            max_modify_per_minute=80,
            max_order_per_minute=30,
            reject_on_violation=True,
        ),
        strategy_params={
            "symbol": "XAUUSDm",
            "timeframe": "M5",
            "ema_fast": 20,
            "ema_slow": 100,
        },
        broker_metadata={
            "broker": "Exness",
            "adapter_mode": "auto",
            "mock_execution_adapter": False,
        },
        runner_profile=RunnerProfileClass.NORMAL,
        runner_id="runner-node-win-01",
    )


def sample_stop_bot_command() -> RunnerCommand:
    base = sample_start_bot_command()
    return RunnerCommand(
        command_type=CommandType.STOP_BOT,
        account=base.account,
        deployment_id=base.deployment_id,
        risk_policy=base.risk_policy,
        runner_profile=base.runner_profile,
        runner_id=base.runner_id,
    )


def sample_place_order_command() -> RunnerCommand:
    base = sample_start_bot_command()
    return RunnerCommand(
        command_type=CommandType.PLACE_ORDER,
        account=base.account,
        deployment_id=base.deployment_id,
        risk_policy=base.risk_policy,
        runner_profile=base.runner_profile,
        runner_id=base.runner_id,
        payload={
            "symbol": "XAUUSDm",
            "volume": 0.1,
            "type": "buy",
            "sl": 3298.0,
            "tp": 3312.0,
            "comment": "linux-backend-order-request",
        },
    )


def sample_modify_order_command() -> RunnerCommand:
    base = sample_start_bot_command()
    return RunnerCommand(
        command_type=CommandType.MODIFY_ORDER,
        account=base.account,
        deployment_id=base.deployment_id,
        risk_policy=base.risk_policy,
        runner_profile=base.runner_profile,
        runner_id=base.runner_id,
        payload={
            "position": 123456789,
            "sl": 3300.0,
            "tp": 3315.0,
            "comment": "linux-backend-modify-request",
        },
    )


def sample_close_order_command() -> RunnerCommand:
    base = sample_start_bot_command()
    return RunnerCommand(
        command_type=CommandType.CLOSE_ORDER,
        account=base.account,
        deployment_id=base.deployment_id,
        risk_policy=base.risk_policy,
        runner_profile=base.runner_profile,
        runner_id=base.runner_id,
        payload={
            "position": 123456789,
            "comment": "linux-backend-close-request",
        },
    )


def sample_sync_state_command() -> RunnerCommand:
    base = sample_start_bot_command()
    return RunnerCommand(
        command_type=CommandType.SYNC_STATE,
        account=base.account,
        deployment_id=base.deployment_id,
        risk_policy=base.risk_policy,
        runner_profile=base.runner_profile,
        runner_id=base.runner_id,
        payload={},
    )


def sample_bot_started_event() -> RunnerEvent:
    cmd = sample_start_bot_command()
    return RunnerEvent(
        event_type=EventType.BOT_STARTED,
        trace_id=cmd.trace_id,
        command_id=cmd.command_id,
        account_id=cmd.account_id,
        deployment_id=cmd.deployment_id,
        runner_id="runner-node-win-01",
        slot_id="slot-01",
        command_type=cmd.command_type.value,
        state="allocated",
        payload={
            "terminal_path": "C:/runner/slots/slot_01/terminal64.exe",
            "worker_pid": 9120,
            "adapter_pid": 9121,
            "profile_class": "normal",
            "runner_state": "ACTIVE",
            "storage_slot_id": "slot_01",
        },
    )


def sample_heartbeat_event() -> RunnerEvent:
    return RunnerEvent(
        event_type=EventType.HEARTBEAT,
        runner_id="runner-node-win-01",
        slot_id="slot-01",
        account_id="mt5-acc-10001",
        deployment_id="deploy-20260422-0001",
        payload={
            "state_sync": "ok",
            "worker_pid": 9120,
            "slots_total": 32,
            "slots_active": 7,
        },
    )


def sample_position_updated_event() -> RunnerEvent:
    return RunnerEvent(
        event_type=EventType.POSITION_UPDATED,
        runner_id="runner-node-win-01",
        slot_id="slot-01",
        account_id="mt5-acc-10001",
        deployment_id="deploy-20260422-0001",
        payload={
            "terminal_running": True,
            "account_id": "mt5-acc-10001",
            "positions": [
                {
                    "ticket": 123456789,
                    "symbol": "XAUUSDm",
                    "volume": 0.1,
                    "price_open": 3302.5,
                }
            ],
            "orders": [],
        },
    )


def sample_order_filled_event() -> RunnerEvent:
    return RunnerEvent(
        event_type=EventType.ORDER_FILLED,
        trace_id="trace-linux-order-01",
        command_id="cmd-linux-order-01",
        account_id="mt5-acc-10001",
        deployment_id="deploy-20260422-0001",
        runner_id="runner-node-win-01",
        slot_id="slot-01",
        command_type=CommandType.PLACE_ORDER.value,
        message="Order filled by adapter",
        payload={
            "ticket": 123456789,
            "result": {"retcode": "MOCK_DONE"},
        },
    )


def sample_order_rejected_event() -> RunnerEvent:
    return RunnerEvent(
        event_type=EventType.ORDER_REJECTED,
        trace_id="trace-linux-order-02",
        command_id="cmd-linux-order-02",
        account_id="mt5-acc-10001",
        deployment_id="deploy-20260422-0001",
        runner_id="runner-node-win-01",
        slot_id="slot-01",
        command_type=CommandType.PLACE_ORDER.value,
        reason="risk_guard_blocked",
        message="PLACE_ORDER rejected: risk_guard_blocked",
        payload={"basket_count": 7},
    )


def sample_runtime_log_event() -> RunnerEvent:
    return RunnerEvent(
        event_type=EventType.RUNTIME_LOG,
        trace_id="trace-linux-log-01",
        command_id="cmd-linux-log-01",
        account_id="mt5-acc-10001",
        deployment_id="deploy-20260422-0001",
        runner_id="runner-node-win-01",
        slot_id="slot-01",
        command_type=CommandType.MODIFY_ORDER.value,
        message="Order modification applied",
        payload={
            "execution_seq": 3,
            "event_type": "RUNTIME_LOG",
            "accepted": True,
            "payload": {"ticket": 123456789, "retcode": "MOCK_MODIFIED"},
        },
    )


def contract_examples() -> dict[str, Any]:
    return {
        "commands": {
            "START_BOT": sample_start_bot_command().to_payload(),
            "STOP_BOT": sample_stop_bot_command().to_payload(),
            "PLACE_ORDER": sample_place_order_command().to_payload(),
            "MODIFY_ORDER": sample_modify_order_command().to_payload(),
            "CLOSE_ORDER": sample_close_order_command().to_payload(),
            "SYNC_STATE": sample_sync_state_command().to_payload(),
        },
        "events": {
            "BOT_STARTED": sample_bot_started_event().to_payload(),
            "HEARTBEAT": sample_heartbeat_event().to_payload(),
            "POSITION_UPDATED": sample_position_updated_event().to_payload(),
            "ORDER_FILLED": sample_order_filled_event().to_payload(),
            "ORDER_REJECTED": sample_order_rejected_event().to_payload(),
            "RUNTIME_LOG": sample_runtime_log_event().to_payload(),
        },
    }
