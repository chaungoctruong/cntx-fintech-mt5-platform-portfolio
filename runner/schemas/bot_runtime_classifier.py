from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Any


class BotRuntimeKind(str, Enum):
    WINDOWS_PYTHON_MT5 = "windows_python_mt5"
    BACKEND_WEBHOOK_SIGNAL = "backend_webhook_signal"
    MT5_EXECUTOR_ONLY = "mt5_executor_only"
    MT5_EA_RUNTIME = "mt5_ea_runtime"
    WINDOWS_RUNNER = "windows_runner"
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class BotRuntimeClassification:
    kind: BotRuntimeKind
    bot_type: str
    execution_owner: str
    windows_role: str
    catalog_lane: str
    requires_executor_slot: bool

    @property
    def is_backend_signal_executor(self) -> bool:
        return self.kind in {
            BotRuntimeKind.BACKEND_WEBHOOK_SIGNAL,
            BotRuntimeKind.MT5_EXECUTOR_ONLY,
        }

    @property
    def is_mt5_executor_only(self) -> bool:
        return self.kind is BotRuntimeKind.MT5_EXECUTOR_ONLY

    @property
    def is_mt5_ea_runtime(self) -> bool:
        return self.kind is BotRuntimeKind.MT5_EA_RUNTIME


def classify_bot_runtime(command: Any) -> BotRuntimeClassification:
    command_data = _mapping(command)
    if command_data:
        bot = None
        payload = _mapping(command_data.get("payload") or {})
        hints = _mapping(command_data.get("resource_hints") or {})
        get_value = command_data.get
    else:
        bot = getattr(command, "bot", None)
        payload = _mapping(getattr(command, "payload", {}) or {})
        hints = _mapping(getattr(bot, "resource_hints", {}) if bot is not None else {})

        def get_value(name: str, default: Any = "") -> Any:
            return getattr(bot, name, default) if bot is not None else default

    bot_type = _first_string(
        get_value("bot_type", ""),
        hints.get("bot_type"),
        payload.get("bot_type"),
    ).lower()
    execution_owner = _first_string(
        get_value("execution_owner", ""),
        hints.get("execution_owner"),
        payload.get("execution_owner"),
    ).lower()
    windows_role = _first_string(
        get_value("windows_role", ""),
        hints.get("windows_role"),
        payload.get("windows_role"),
    ).lower()
    catalog_lane = _first_string(
        get_value("catalog_lane", ""),
        hints.get("catalog_lane"),
        hints.get("lane"),
        payload.get("catalog_lane"),
        payload.get("lane"),
    ).lower()
    requires_executor_slot = (
        _truthy(get_value("requires_executor_slot", False))
        or _truthy(hints.get("requires_executor_slot"))
        or _truthy(payload.get("requires_executor_slot"))
    )

    if (
        bot_type in {"mt5_ea_runtime", "direct_mt5_ea", "mt5_ea"}
        or windows_role == "mt5_ea_runtime"
        or catalog_lane == "bot_ea"
    ):
        return BotRuntimeClassification(
            kind=BotRuntimeKind.MT5_EA_RUNTIME,
            bot_type=bot_type,
            execution_owner=execution_owner,
            windows_role=windows_role,
            catalog_lane=catalog_lane,
            requires_executor_slot=requires_executor_slot,
        )

    # A Windows Python MT5 bot needs a slot, but its strategy code runs on the
    # Windows runner. Do not treat that as a backend webhook signal executor.
    if bot_type in {"windows_python_mt5_runtime", "python_mt5_runtime"} or windows_role == "python_mt5_runtime":
        return BotRuntimeClassification(
            kind=BotRuntimeKind.WINDOWS_PYTHON_MT5,
            bot_type=bot_type,
            execution_owner=execution_owner,
            windows_role=windows_role,
            catalog_lane=catalog_lane,
            requires_executor_slot=requires_executor_slot,
        )

    if windows_role == "mt5_executor_only" and requires_executor_slot:
        return BotRuntimeClassification(
            kind=BotRuntimeKind.MT5_EXECUTOR_ONLY,
            bot_type=bot_type,
            execution_owner=execution_owner,
            windows_role=windows_role,
            catalog_lane=catalog_lane,
            requires_executor_slot=requires_executor_slot,
        )

    if bot_type == "backend_webhook_signal":
        return BotRuntimeClassification(
            kind=BotRuntimeKind.BACKEND_WEBHOOK_SIGNAL,
            bot_type=bot_type,
            execution_owner=execution_owner,
            windows_role=windows_role,
            catalog_lane=catalog_lane,
            requires_executor_slot=requires_executor_slot,
        )

    if execution_owner == "linux_backend" and windows_role in {
        "signal_executor",
        "webhook_signal_executor",
        "backend_webhook_signal_executor",
    }:
        return BotRuntimeClassification(
            kind=BotRuntimeKind.BACKEND_WEBHOOK_SIGNAL,
            bot_type=bot_type,
            execution_owner=execution_owner,
            windows_role=windows_role,
            catalog_lane=catalog_lane,
            requires_executor_slot=requires_executor_slot,
        )

    if execution_owner == "windows_runner":
        return BotRuntimeClassification(
            kind=BotRuntimeKind.WINDOWS_RUNNER,
            bot_type=bot_type,
            execution_owner=execution_owner,
            windows_role=windows_role,
            catalog_lane=catalog_lane,
            requires_executor_slot=requires_executor_slot,
        )

    return BotRuntimeClassification(
        kind=BotRuntimeKind.UNKNOWN,
        bot_type=bot_type,
        execution_owner=execution_owner,
        windows_role=windows_role,
        catalog_lane=catalog_lane,
        requires_executor_slot=requires_executor_slot,
    )


def _mapping(value: Any) -> dict[str, Any]:
    return dict(value) if isinstance(value, dict) else {}


def _first_string(*values: Any) -> str:
    for value in values:
        text = str(value or "").strip()
        if text:
            return text
    return ""


def _truthy(value: Any) -> bool:
    return str(value or "").strip().lower() in {"1", "true", "yes", "on"}
