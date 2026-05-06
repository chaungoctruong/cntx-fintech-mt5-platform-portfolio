from __future__ import annotations

import os
import threading
from typing import Any

from .events import _push_event


def _heartbeat_extra_from_job(
    job: dict[str, Any] | None,
    *,
    cmd_type: str,
    prepared: bool = False,
    terminal_path: str = "",
) -> dict[str, Any]:
    j = dict(job or {})
    extra: dict[str, Any] = {
        "cmd_id": j.get("cmd_id"),
        "cmd_type": str(cmd_type or j.get("cmd_type") or "start_bot").strip().lower() or "start_bot",
        "requested_cmd_type": j.get("requested_cmd_type") or j.get("_incoming_cmd_type") or j.get("cmd_type"),
        "created_at": j.get("created_at"),
        "deployment_id": j.get("deployment_id"),
        "telegram_id": j.get("telegram_id"),
        "strategy_id": j.get("strategy_id") or j.get("bot_code"),
        "account_login": j.get("account_login") or j.get("login"),
        "account_server": j.get("account_server") or j.get("server"),
        "runtime_owner_token": j.get("runtime_owner_token") or os.getenv("RUNNER_RUNTIME_OWNER_TOKEN"),
        "runtime_generation": j.get("runtime_generation") or os.getenv("RUNNER_RUNTIME_GENERATION"),
    }
    if terminal_path:
        extra["terminal_path"] = terminal_path
    if prepared:
        extra["prepared"] = True
    return extra


def _heartbeat_loop(
    slot_id: str,
    profile_id: str,
    stop_event: threading.Event,
    interval: float = 5.0,
    extra: dict[str, Any] | None = None,
) -> None:
    while not stop_event.wait(interval):
        payload: dict[str, Any] = {
            "event": "heartbeat",
            "event_type": "heartbeat",
            "slot_id": slot_id,
            "profile_id": profile_id,
            "status": "healthy",
            "node_id": os.getenv("NODE_ID", "WIN_NODE"),
        }
        if extra:
            payload.update(extra)
        _push_event(payload)
