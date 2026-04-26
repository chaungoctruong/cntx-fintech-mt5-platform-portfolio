from __future__ import annotations

import json
import re
import time
from dataclasses import asdict, dataclass, is_dataclass
from datetime import date, datetime, time as dt_time, timezone
from pathlib import Path
from typing import Any

UTC = timezone.utc

_SCHEMA_VERSION = 1
_SAFE_ID_RE = re.compile(r"[^A-Za-z0-9._-]+")


@dataclass(slots=True)
class SnapshotEnvelope:
    snapshot_key: str
    profile_id: str
    account_id: str
    deployment_id: str
    strategy_id: str
    bot_version: str
    slot_id: str
    reason: str
    saved_at: float
    saved_at_iso: str
    snapshot: Any
    schema_version: int = _SCHEMA_VERSION

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "snapshot_key": self.snapshot_key,
            "profile_id": self.profile_id,
            "account_id": self.account_id,
            "deployment_id": self.deployment_id,
            "strategy_id": self.strategy_id,
            "bot_version": self.bot_version,
            "slot_id": self.slot_id,
            "reason": self.reason,
            "saved_at": self.saved_at,
            "saved_at_iso": self.saved_at_iso,
            "snapshot": self.snapshot,
        }

    def metadata(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "snapshot_key": self.snapshot_key,
            "profile_id": self.profile_id,
            "account_id": self.account_id,
            "deployment_id": self.deployment_id,
            "strategy_id": self.strategy_id,
            "bot_version": self.bot_version,
            "slot_id": self.slot_id,
            "reason": self.reason,
            "saved_at": self.saved_at,
            "saved_at_iso": self.saved_at_iso,
            "available": True,
        }


def _default_snapshot_dir() -> Path:
    return (Path(__file__).resolve().parents[1] / "app" / "storage" / "runtime_snapshots").resolve()


def _job_value(job: dict[str, Any], *keys: str) -> str:
    for key in keys:
        value = str(job.get(key) or "").strip()
        if value:
            return value
    return ""


def _sanitize_id(value: str) -> str:
    cleaned = _SAFE_ID_RE.sub("_", str(value or "").strip())
    cleaned = cleaned.strip("._-")
    if not cleaned:
        cleaned = "default"
    return cleaned[:120]


def snapshot_key_for_job(job: dict[str, Any]) -> str:
    deployment_id = _job_value(job, "deployment_id")
    profile_id = _job_value(job, "profile_id")
    account_id = _job_value(job, "account_id")
    strategy_id = _job_value(job, "strategy_id", "bot_code", "bot_name")
    if deployment_id:
        return _sanitize_id(f"deployment_{deployment_id}")
    if profile_id:
        return _sanitize_id(f"profile_{profile_id}")
    if account_id or strategy_id:
        return _sanitize_id(f"account_{account_id}_{strategy_id}")
    return "default"


def snapshot_path_for_job(job: dict[str, Any], base_dir: str | Path | None = None) -> Path:
    root = Path(base_dir).resolve() if base_dir is not None else _default_snapshot_dir()
    return root / f"{snapshot_key_for_job(job)}.json"


def _normalize_snapshot(value: Any) -> Any:
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, (datetime, date, dt_time)):
        return value.isoformat()
    if is_dataclass(value):
        return _normalize_snapshot(asdict(value))

    model_dump = getattr(value, "model_dump", None)
    if callable(model_dump):
        return _normalize_snapshot(model_dump(mode="json"))

    as_dict = getattr(value, "dict", None)
    if callable(as_dict):
        return _normalize_snapshot(as_dict())

    if isinstance(value, dict):
        return {str(key): _normalize_snapshot(item) for key, item in value.items()}

    if isinstance(value, (list, tuple, set)):
        return [_normalize_snapshot(item) for item in value]

    if hasattr(value, "__dict__"):
        return _normalize_snapshot(vars(value))

    raise TypeError(f"snapshot value {type(value).__name__} is not JSON-safe")


def _envelope_from_job(job: dict[str, Any], snapshot: Any, reason: str) -> SnapshotEnvelope:
    saved_at = time.time()
    return SnapshotEnvelope(
        snapshot_key=snapshot_key_for_job(job),
        profile_id=_job_value(job, "profile_id"),
        account_id=_job_value(job, "account_id"),
        deployment_id=_job_value(job, "deployment_id"),
        strategy_id=_job_value(job, "strategy_id", "bot_code", "bot_name"),
        bot_version=_job_value(job, "bot_version"),
        slot_id=_job_value(job, "slot_id"),
        reason=str(reason or "").strip() or "runtime",
        saved_at=saved_at,
        saved_at_iso=datetime.fromtimestamp(saved_at, UTC).isoformat().replace("+00:00", "Z"),
        snapshot=_normalize_snapshot(snapshot),
    )


def save_snapshot_envelope(
    job: dict[str, Any],
    snapshot: Any,
    *,
    reason: str,
    base_dir: str | Path | None = None,
) -> SnapshotEnvelope:
    envelope = _envelope_from_job(job, snapshot, reason)
    path = snapshot_path_for_job(job, base_dir=base_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(envelope.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)
    return envelope


def _load_raw_snapshot(path: Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None
    return payload if isinstance(payload, dict) else None


def _matches(saved: str, current: str) -> bool:
    return not (saved and current and saved != current)


def _is_compatible(payload: dict[str, Any], job: dict[str, Any]) -> bool:
    checks = (
        ("deployment_id", _job_value(job, "deployment_id")),
        ("account_id", _job_value(job, "account_id")),
        ("strategy_id", _job_value(job, "strategy_id", "bot_code", "bot_name")),
        ("bot_version", _job_value(job, "bot_version")),
    )
    for key, current in checks:
        saved = str(payload.get(key) or "").strip()
        if not _matches(saved, current):
            return False
    return True


def load_snapshot_envelope(
    job: dict[str, Any],
    *,
    base_dir: str | Path | None = None,
) -> SnapshotEnvelope | None:
    payload = _load_raw_snapshot(snapshot_path_for_job(job, base_dir=base_dir))
    if not payload or not _is_compatible(payload, job):
        return None
    return SnapshotEnvelope(
        snapshot_key=str(payload.get("snapshot_key") or snapshot_key_for_job(job)),
        profile_id=str(payload.get("profile_id") or ""),
        account_id=str(payload.get("account_id") or ""),
        deployment_id=str(payload.get("deployment_id") or ""),
        strategy_id=str(payload.get("strategy_id") or ""),
        bot_version=str(payload.get("bot_version") or ""),
        slot_id=str(payload.get("slot_id") or ""),
        reason=str(payload.get("reason") or ""),
        saved_at=float(payload.get("saved_at") or 0.0),
        saved_at_iso=str(payload.get("saved_at_iso") or ""),
        snapshot=payload.get("snapshot"),
        schema_version=int(payload.get("schema_version") or _SCHEMA_VERSION),
    )


def peek_snapshot_metadata(
    job: dict[str, Any],
    *,
    base_dir: str | Path | None = None,
) -> dict[str, Any] | None:
    envelope = load_snapshot_envelope(job, base_dir=base_dir)
    return envelope.metadata() if envelope is not None else None
