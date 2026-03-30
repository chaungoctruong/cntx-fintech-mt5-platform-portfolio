from __future__ import annotations

import os
from typing import Any

from .env_helpers import _runner_env_storage
from .events import _push_event


def _mark_slot_unhealthy(
    slot_id: str,
    reason: str,
    log,
    profile_id: str = "",
    terminal_path: str = "",
    extra: dict[str, Any] | None = None,
) -> None:
    try:
        from shared.slot_health import normalize_slot_id, write_slot_unhealthy
    except ImportError:
        from runner.app.shared.slot_health import normalize_slot_id, write_slot_unhealthy
    try:
        env = _runner_env_storage()
        norm = normalize_slot_id(slot_id)
        merged: dict[str, Any] = {"profile_id": profile_id or "", "terminal_path": terminal_path or ""}
        if extra:
            merged.update(extra)
        write_slot_unhealthy(env, norm, reason, merged)
        _push_event(
            {
                "event": "slot_unhealthy",
                "event_type": "slot_unhealthy",
                "slot_id": norm,
                "reason": reason,
                "profile_id": profile_id,
                "node_id": os.getenv("NODE_ID", ""),
                "terminal_path": terminal_path,
            }
        )
        log.error("[SLOT_HEALTH] marked unhealthy slot_id=%s reason=%s", norm, reason)
    except Exception as e:
        log.warning("[SLOT_HEALTH] mark failed slot_id=%s err=%s", slot_id, e)
