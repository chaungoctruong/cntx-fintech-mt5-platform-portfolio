from __future__ import annotations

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


class RuntimeLanguage(StrEnum):
    PYTHON = "python"
    CPP = "cpp"
    ADAPTER = "adapter"


class CommandType(StrEnum):
    START_BOT = "START_BOT"
    STOP_BOT = "STOP_BOT"
    UPDATE_BOT_CONFIG = "UPDATE_BOT_CONFIG"
    PLACE_ORDER = "PLACE_ORDER"
    MODIFY_ORDER = "MODIFY_ORDER"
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
    strategy_tags: list[str] = Field(default_factory=list)
    resource_hints: dict[str, Any] = Field(default_factory=dict)


class RiskPolicy(BaseModel):
    max_orders: int = 20
    max_basket: int = 8
    max_modify_per_minute: int = 60
    max_order_per_minute: int = 30
    reject_on_violation: bool = True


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
