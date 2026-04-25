"""Persisted slot health markers for zero-kill policy (manual admin recycle)."""
from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any

try:
    from shared.event_contract import normalize_slot_id
except Exception:
    from runner.app.shared.event_contract import normalize_slot_id

__all__ = ["normalize_slot_id", "write_slot_unhealthy", "is_slot_unhealthy"]


def write_slot_unhealthy(env: Any, slot_id: str, reason: str, extra: dict[str, Any] | None = None) -> Path | None:
    norm = normalize_slot_id(slot_id)
    if not norm:
        return None
    p = env.slot_unhealthy_dir().resolve() / f"{norm}.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    payload: dict[str, Any] = {
        "slot_id": norm,
        "reason": reason,
        "ts": time.time(),
        "node_id": getattr(env, "node_id", "") or os.getenv("NODE_ID", ""),
    }
    if extra:
        for k, v in extra.items():
            if v is not None:
                payload[k] = v
    tmp = p.with_suffix(".json.tmp")
    with open(tmp, "w", encoding="utf-8") as fp:
        json.dump(payload, fp, ensure_ascii=False)
    tmp.replace(p)
    return p


def is_slot_unhealthy(env: Any, slot_id: str) -> bool:
    norm = normalize_slot_id(slot_id)
    if not norm:
        return False
    return (env.slot_unhealthy_dir().resolve() / f"{norm}.json").is_file()
