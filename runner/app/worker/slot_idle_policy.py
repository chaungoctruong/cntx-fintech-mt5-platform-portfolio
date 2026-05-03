from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

try:
    from runner.models.slot_contract import slot_storage_id
except Exception:
    def slot_storage_id(slot_id: Any) -> str:
        raw = str(slot_id or "").strip().replace("-", "_")
        if raw.lower().startswith("slot_"):
            try:
                return f"slot_{int(raw.split('_', 1)[1]):02d}"
            except Exception:
                return raw
        return raw


_LEGACY_STANDBY_PREFIX = "park" + "ing_"
_LEGACY_STANDBY_METADATA_KEYS = {
    _LEGACY_STANDBY_PREFIX + "state",
    _LEGACY_STANDBY_PREFIX + "login",
    _LEGACY_STANDBY_PREFIX + "server",
    _LEGACY_STANDBY_PREFIX + "is_sticky_owner",
    _LEGACY_STANDBY_PREFIX + "allow_trading",
    _LEGACY_STANDBY_PREFIX + "updated_at",
    _LEGACY_STANDBY_PREFIX + "reason",
    _LEGACY_STANDBY_PREFIX + "terminal_path",
}


def _storage_dir(cfg: Any) -> Path | None:
    raw = getattr(cfg, "storage_dir", None)
    if not raw:
        return None
    try:
        path = Path(raw).resolve()
    except Exception:
        return None
    return path


def _slot_registry_path(cfg: Any, slot_id: str) -> Path | None:
    storage = _storage_dir(cfg)
    if storage is None:
        return None
    return storage / "slot_registry" / f"{slot_storage_id(slot_id)}.json"


def _read_json(path: Path | None) -> dict[str, Any]:
    if path is None or not path.is_file():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _active_jobs_dir(cfg: Any) -> Path | None:
    try:
        getter = getattr(cfg, "active_jobs_dir", None)
        if callable(getter):
            return Path(getter()).resolve()
    except Exception:
        pass
    storage = _storage_dir(cfg)
    if storage is None:
        return None
    return storage / "active_jobs"


def _normalize_slot(raw: Any) -> str:
    return slot_storage_id(str(raw or "").strip())


def standby_credentials_available(cfg: Any) -> bool:
    return False


def slot_user_reservation_reason(cfg: Any, slot_id: str) -> str:
    storage_slot = _normalize_slot(slot_id)
    payload = _read_json(_slot_registry_path(cfg, storage_slot))
    if payload:
        sticky = str(payload.get("sticky_account_id") or "").strip()
        if sticky:
            return "sticky_account_id_present"
        binding = payload.get("binding") or {}
        if isinstance(binding, dict) and str(binding.get("account_id") or "").strip():
            return "active_binding_present"
        state = str(payload.get("state") or "").strip().upper()
        if state in {"PREPARING", "VERIFYING", "ACTIVE", "STOPPING", "REBUILDING"}:
            return f"slot_state_{state.lower()}"

    jobs_dir = _active_jobs_dir(cfg)
    if jobs_dir and jobs_dir.is_dir():
        for path in jobs_dir.glob("*.json"):
            job = _read_json(path)
            if not job:
                continue
            job_slot = _normalize_slot(job.get("slot_id") or job.get("slot") or "")
            if job_slot != storage_slot:
                continue
            if str(job.get("account_id") or job.get("profile_id") or "").strip():
                return "active_job_present"
            if str(job.get("deployment_id") or "").strip():
                return "active_deployment_present"
    return ""


def slot_allows_standby_account(cfg: Any, slot_id: str) -> tuple[bool, str]:
    return False, "idle_template_cleanup"


def clear_legacy_standby_state(
    cfg: Any,
    slot_id: str,
    state: str,
    *,
    reason: str = "",
    terminal_path: str = "",
) -> None:
    path = _slot_registry_path(cfg, slot_id)
    if path is None or not path.is_file():
        return
    payload = _read_json(path)
    if not payload:
        return
    metadata = dict(payload.get("metadata") or {})
    for key in _LEGACY_STANDBY_METADATA_KEYS:
        metadata.pop(key, None)
    payload["metadata"] = metadata
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)
