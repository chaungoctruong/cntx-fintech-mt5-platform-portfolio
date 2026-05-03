"""Correlation ID helpers for joining a full trade lifecycle."""

from __future__ import annotations

import re
from uuid import uuid4


_CORRELATION_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,199}$")


def _safe_token(value: str) -> str:
    token = re.sub(r"[^A-Za-z0-9_.:-]+", "_", value.strip())
    token = token.strip("_.:-")
    return token or "trade"


def new_correlation_id(prefix: str = "trade") -> str:
    """Create a new correlation ID for a trade or bot lifecycle."""
    safe_prefix = _safe_token(prefix)
    return f"{safe_prefix}_{uuid4().hex}"


def derive_child_correlation_id(parent_id: str, suffix: str) -> str:
    """Create a deterministic child correlation ID under a parent lifecycle ID."""
    if not validate_correlation_id(parent_id):
        raise ValueError("parent correlation_id is invalid")
    safe_suffix = _safe_token(suffix)
    child_id = f"{parent_id}.{safe_suffix}"
    if not validate_correlation_id(child_id):
        raise ValueError("derived correlation_id is invalid or too long")
    return child_id


def validate_correlation_id(correlation_id: str) -> bool:
    """Return True when the ID is non-empty and safe for logs, queues, and DB indexes."""
    if not isinstance(correlation_id, str):
        return False
    value = correlation_id.strip()
    return bool(value and _CORRELATION_RE.fullmatch(value))
