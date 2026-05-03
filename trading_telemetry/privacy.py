"""Privacy and secret-safety helpers for telemetry payloads."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any


FORBIDDEN_KEYS = frozenset(
    {
        "password",
        "pass",
        "secret",
        "token",
        "access_token",
        "refresh_token",
        "api_key",
        "private_key",
        "broker_password",
        "mt5_password",
        "investor_password",
    }
)

_FORBIDDEN_COMPACT_KEYS = frozenset(key.replace("_", "") for key in FORBIDDEN_KEYS)


def _normalize_key(key: str) -> str:
    normalized = re.sub(r"[^a-z0-9]+", "_", key.lower()).strip("_")
    return re.sub(r"_+", "_", normalized)


def _is_forbidden_key(key: Any) -> bool:
    normalized = _normalize_key(str(key))
    compact = normalized.replace("_", "")
    return normalized in FORBIDDEN_KEYS or compact in _FORBIDDEN_COMPACT_KEYS


def _iter_secret_paths(data: Any, path: str = ""):
    if isinstance(data, Mapping):
        for key, value in data.items():
            key_text = str(key)
            current_path = f"{path}.{key_text}" if path else key_text
            if _is_forbidden_key(key_text):
                yield current_path
            yield from _iter_secret_paths(value, current_path)
        return

    if isinstance(data, Sequence) and not isinstance(data, (str, bytes, bytearray)):
        for index, item in enumerate(data):
            current_path = f"{path}[{index}]" if path else f"[{index}]"
            yield from _iter_secret_paths(item, current_path)


def contains_secret_key(data: dict) -> bool:
    """Return True when a dict/list tree contains a forbidden secret key."""
    return any(_iter_secret_paths(data))


def sanitize_payload(data: dict, *, drop_keys: bool = False) -> dict:
    """Return a sanitized copy of a payload.

    By default, forbidden keys are kept and their values are replaced with "[REDACTED]".
    When drop_keys=True, forbidden keys are omitted entirely. The emitter uses drop_keys=True
    so secret-looking key names do not leave the worker process.
    """

    def sanitize_value(value: Any) -> Any:
        if isinstance(value, Mapping):
            sanitized = {}
            for key, nested in value.items():
                if _is_forbidden_key(key):
                    if drop_keys:
                        continue
                    sanitized[key] = "[REDACTED]"
                    continue
                sanitized[key] = sanitize_value(nested)
            return sanitized

        if isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
            return [sanitize_value(item) for item in value]

        return value

    if not isinstance(data, Mapping):
        raise TypeError("telemetry payload must be a dict")
    return sanitize_value(data)


def assert_no_secrets(data: dict) -> None:
    """Raise ValueError when a payload contains forbidden secret keys."""
    secret_paths = list(_iter_secret_paths(data))
    if secret_paths:
        joined = ", ".join(secret_paths)
        raise ValueError(f"telemetry payload contains forbidden secret keys: {joined}")
