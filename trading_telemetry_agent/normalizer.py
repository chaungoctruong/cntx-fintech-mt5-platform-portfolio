"""Helpers for converting MT5 objects into JSON-safe dictionaries."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from trading_telemetry.privacy import sanitize_payload


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def to_plain_dict(value: Any) -> dict[str, Any]:
    """Convert dict, namedtuple, dataclass-like, or MT5 object into a plain dict."""
    if value is None:
        return {}
    if isinstance(value, dict):
        raw = dict(value)
    elif hasattr(value, "_asdict"):
        raw = dict(value._asdict())
    elif hasattr(value, "__dict__"):
        raw = dict(value.__dict__)
    else:
        raw = {"value": str(value)}
    return sanitize_payload({str(key): normalize_value(nested) for key, nested in raw.items()}, drop_keys=True)


def normalize_value(value: Any) -> Any:
    if isinstance(value, datetime):
        return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
    if isinstance(value, dict) or hasattr(value, "_asdict") or hasattr(value, "__dict__"):
        return to_plain_dict(value)
    if isinstance(value, (list, tuple, set)):
        return [normalize_value(item) for item in value]
    return value


def sequence_to_dicts(values: Any) -> list[dict[str, Any]]:
    if values is None:
        return []
    return [to_plain_dict(item) for item in values]


def first_present(record: dict[str, Any], *keys: str, default: Any = None) -> Any:
    for key in keys:
        if key in record and record[key] is not None:
            return record[key]
    return default


def record_id(record: dict[str, Any], *keys: str) -> str | None:
    value = first_present(record, *keys)
    if value is None:
        return None
    return str(value)


def record_time(record: dict[str, Any], *keys: str, default: datetime | None = None) -> datetime:
    value = first_present(record, *keys)
    if isinstance(value, datetime):
        return value.astimezone(timezone.utc)
    if isinstance(value, (int, float)):
        return datetime.fromtimestamp(value, tz=timezone.utc)
    if isinstance(value, str):
        try:
            return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(timezone.utc)
        except ValueError:
            pass
    return default or utc_now()
