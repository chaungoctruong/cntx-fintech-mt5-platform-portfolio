from __future__ import annotations

import logging
import time
try:
    from enum import StrEnum
except ImportError:  # Python 3.10 compatibility.
    from enum import Enum

    class StrEnum(str, Enum):
        def __str__(self) -> str:
            return str(self.value)
from typing import Any
from uuid import uuid4

from pydantic import BaseModel, Field, model_validator

from runner.models.slot_runtime import RunnerProfileClass


_risk_policy_log = logging.getLogger("runner.schemas.risk_policy")


class RuntimeLanguage(StrEnum):
    PYTHON = "python"
    CPP = "cpp"
    ADAPTER = "adapter"


class CommandType(StrEnum):
    START_BOT = "START_BOT"
    RESERVE_OR_LOGIN_SLOT = "RESERVE_OR_LOGIN_SLOT"
    STOP_BOT = "STOP_BOT"
    UPDATE_BOT_CONFIG = "UPDATE_BOT_CONFIG"
    PLACE_ORDER = "PLACE_ORDER"
    CLOSE_ORDER = "CLOSE_ORDER"
    SYNC_STATE = "SYNC_STATE"


class AccountCredentials(BaseModel):
    account_id: str
    login: str = ""
    password: str = ""
    server: str = ""
    broker: str = ""


class BotPackageSpec(BaseModel):
    bot_name: str
    bot_version: str = ""
    runtime_language: RuntimeLanguage = RuntimeLanguage.PYTHON
    entrypoint: str
    config_path: str = ""
    profile_class: RunnerProfileClass = RunnerProfileClass.NORMAL
    bot_type: str = ""
    execution_owner: str = ""
    windows_role: str = ""
    tradingview_webhook_owner: str = ""
    requires_executor_slot: bool = False
    strategy_tags: list[str] = Field(default_factory=list)
    resource_hints: dict[str, Any] = Field(default_factory=dict)


_RISK_POLICY_DEFAULTS: dict[str, Any] = {
    "max_orders": 20,
    "max_basket": 8,
    "max_order_per_minute": 30,
    "reject_on_violation": True,
}


class RiskPolicy(BaseModel):
    configured: bool = True
    max_orders: int = _RISK_POLICY_DEFAULTS["max_orders"]
    max_basket: int = _RISK_POLICY_DEFAULTS["max_basket"]
    max_order_per_minute: int = _RISK_POLICY_DEFAULTS["max_order_per_minute"]
    reject_on_violation: bool = _RISK_POLICY_DEFAULTS["reject_on_violation"]

    @model_validator(mode="after")
    def _warn_if_system_default(self) -> "RiskPolicy":
        # When backend forgets to attach a tenant-specific risk policy, the
        # command silently falls back to these system defaults. That breaks
        # multi-tenant isolation: every account ends up with the same caps.
        # Emit a single WARNING per command so we can grep audit log later.
        if (
            self.configured
            and self.max_orders == _RISK_POLICY_DEFAULTS["max_orders"]
            and self.max_basket == _RISK_POLICY_DEFAULTS["max_basket"]
            and self.max_order_per_minute == _RISK_POLICY_DEFAULTS["max_order_per_minute"]
            and self.reject_on_violation == _RISK_POLICY_DEFAULTS["reject_on_violation"]
        ):
            log_default_policy = (
                _risk_policy_log.warning
                if "configured" in self.model_fields_set and self.configured
                else _risk_policy_log.info
            )
            log_default_policy(
                "RiskPolicy is the system default — backend may have forgotten to attach a tenant policy",
                extra={
                    "phase": "risk_policy_default_used",
                    "reason": "default_system_policy",
                    "max_orders": self.max_orders,
                    "max_basket": self.max_basket,
                    "max_order_per_minute": self.max_order_per_minute,
                    "hint": (
                        "find the offending command in runner.audit.commands log,"
                        " trace its source service in backend, attach a tenant-aware policy"
                    ),
                },
            )
        return self


class RunnerCommand(BaseModel):
    command_type: CommandType
    account: AccountCredentials
    deployment_id: str
    bot: BotPackageSpec | None = None
    risk_policy: RiskPolicy = Field(default_factory=RiskPolicy)
    payload: dict[str, Any] = Field(default_factory=dict)
    strategy_params: dict[str, Any] = Field(default_factory=dict)
    broker_metadata: dict[str, Any] = Field(default_factory=dict)
    runner_id: str = ""
    runner_profile: RunnerProfileClass = RunnerProfileClass.NORMAL
    slot_id: str = ""
    trace_id: str = Field(default_factory=lambda: uuid4().hex)
    command_id: str = Field(default_factory=lambda: uuid4().hex)
    requested_at: float = Field(default_factory=time.time)

    @model_validator(mode="after")
    def _validate_command(self) -> RunnerCommand:
        if self.command_type == CommandType.START_BOT and self.bot is None:
            raise ValueError("START_BOT requires bot package metadata")
        return self

    @property
    def account_id(self) -> str:
        return str(self.account.account_id or "").strip()

    @property
    def profile_id(self) -> str:
        return self.account_id

    @property
    def login(self) -> str:
        return str(self.account.login or "").strip()

    @property
    def server(self) -> str:
        return str(self.account.server or "").strip()

    def account_queue_key(self) -> str:
        return self.account_id

    def to_payload(self) -> dict[str, Any]:
        return self.model_dump(mode="json")


def is_backend_webhook_signal_bot(command: RunnerCommand) -> bool:
    bot = command.bot
    payload = dict(command.payload or {})
    hints = dict(bot.resource_hints or {}) if bot is not None else {}

    bot_type = _first_string(
        getattr(bot, "bot_type", "") if bot is not None else "",
        hints.get("bot_type"),
        payload.get("bot_type"),
    ).lower()
    execution_owner = _first_string(
        getattr(bot, "execution_owner", "") if bot is not None else "",
        hints.get("execution_owner"),
        payload.get("execution_owner"),
    ).lower()
    windows_role = _first_string(
        getattr(bot, "windows_role", "") if bot is not None else "",
        hints.get("windows_role"),
        payload.get("windows_role"),
    ).lower()
    requires_executor_slot = (
        bool(getattr(bot, "requires_executor_slot", False) if bot is not None else False)
        or _truthy(hints.get("requires_executor_slot"))
        or _truthy(payload.get("requires_executor_slot"))
    )

    if windows_role == "mt5_executor_only":
        return requires_executor_slot
    if requires_executor_slot:
        return True
    if bot_type == "backend_webhook_signal":
        return True
    return execution_owner == "linux_backend" and windows_role in {
        "signal_executor",
        "webhook_signal_executor",
        "backend_webhook_signal_executor",
    }


def is_mt5_executor_only_bot(command: RunnerCommand) -> bool:
    bot = command.bot
    payload = dict(command.payload or {})
    hints = dict(bot.resource_hints or {}) if bot is not None else {}
    windows_role = _first_string(
        getattr(bot, "windows_role", "") if bot is not None else "",
        hints.get("windows_role"),
        payload.get("windows_role"),
    ).lower()
    requires_executor_slot = (
        bool(getattr(bot, "requires_executor_slot", False) if bot is not None else False)
        or _truthy(hints.get("requires_executor_slot"))
        or _truthy(payload.get("requires_executor_slot"))
    )
    return windows_role == "mt5_executor_only" and requires_executor_slot


def _first_string(*values: Any) -> str:
    for value in values:
        text = str(value or "").strip()
        if text:
            return text
    return ""


def _truthy(value: Any) -> bool:
    return str(value or "").strip().lower() in {"1", "true", "yes", "on"}
