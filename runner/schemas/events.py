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

from pydantic import BaseModel, Field


class EventType(StrEnum):
    HEARTBEAT = "HEARTBEAT"
    BOT_STARTED = "BOT_STARTED"
    BOT_STOPPED = "BOT_STOPPED"
    ORDER_SENT = "ORDER_SENT"
    ORDER_FILLED = "ORDER_FILLED"
    ORDER_REJECTED = "ORDER_REJECTED"
    POSITION_UPDATED = "POSITION_UPDATED"
    SLOT_DEGRADED = "SLOT_DEGRADED"
    SLOT_BROKEN = "SLOT_BROKEN"
    RUNTIME_LOG = "RUNTIME_LOG"
    SLOT_STATE_CHANGED = "SLOT_STATE_CHANGED"
    COMMAND_REJECTED = "COMMAND_REJECTED"
    LOGIN_SLOT_FAILED = "LOGIN_SLOT_FAILED"
    SLOT_PRE_START_CLEAN_BEGIN = "SLOT_PRE_START_CLEAN_BEGIN"
    SLOT_PRE_START_CLEAN_DONE = "SLOT_PRE_START_CLEAN_DONE"
    SLOT_TERMINAL_KILL_BEGIN = "SLOT_TERMINAL_KILL_BEGIN"
    SLOT_TERMINAL_KILL_DONE = "SLOT_TERMINAL_KILL_DONE"
    SLOT_TERMINAL_KILL_FAILED = "SLOT_TERMINAL_KILL_FAILED"
    SLOT_ARTIFACT_CLEANUP_DONE = "SLOT_ARTIFACT_CLEANUP_DONE"
    SLOT_IPC_READY = "SLOT_IPC_READY"
    BOT_WORKER_STARTED = "BOT_WORKER_STARTED"
    BOT_STOP_REQUESTED = "BOT_STOP_REQUESTED"
    BOT_WORKER_STOPPED = "BOT_WORKER_STOPPED"
    IPC_1003_RECOVERY_BEGIN = "IPC_1003_RECOVERY_BEGIN"
    IPC_1003_RECOVERY_FAILED = "IPC_1003_RECOVERY_FAILED"
    SIGNAL_EXECUTOR_PREPARING = "SIGNAL_EXECUTOR_PREPARING"
    SIGNAL_EXECUTOR_READY = "SIGNAL_EXECUTOR_READY"
    BOT_LISTENING = "BOT_LISTENING"
    SIGNAL_EXECUTOR_STOPPING = "SIGNAL_EXECUTOR_STOPPING"
    SIGNAL_EXECUTOR_STOPPED = "SIGNAL_EXECUTOR_STOPPED"
    SIGNAL_EXECUTOR_BROKEN = "SIGNAL_EXECUTOR_BROKEN"


class RunnerEvent(BaseModel):
    event_type: EventType
    event_id: str = Field(default_factory=lambda: uuid4().hex)
    trace_id: str = ""
    command_id: str = ""
    account_id: str = ""
    deployment_id: str = ""
    runner_id: str = ""
    slot_id: str = ""
    command_type: str = ""
    state: str = ""
    status: str = ""
    reason: str = ""
    error: str = ""
    message: str = ""
    created_at: float = Field(default_factory=time.time)
    payload: dict[str, Any] = Field(default_factory=dict)

    def to_payload(self) -> dict[str, Any]:
        data = self.model_dump(mode="json")
        payload = dict(data.pop("payload") or {})
        payload.update(data)
        return payload
