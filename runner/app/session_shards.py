from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

APP = Path(__file__).resolve().parent
RUNNER_ROOT = APP.parents[0]


def normalize_slot_name(raw: Any) -> str:
    text = str(raw or "").strip().lower()
    if not text:
        return ""
    digits = ""
    if text.startswith(("slot_", "slot-")):
        digits = text[5:]
    elif text.startswith("slot"):
        digits = text[4:]
    else:
        digits = text
    digits = "".join(ch for ch in digits if ch.isdigit())
    if not digits:
        return ""
    try:
        return f"slot_{int(digits):02d}"
    except Exception:
        return ""


def normalize_shard_name(raw: Any) -> str:
    text = str(raw or "").strip().lower()
    if not text:
        return ""
    text = re.sub(r"[^a-z0-9._-]+", "-", text)
    text = re.sub(r"-{2,}", "-", text).strip("._-")
    return text[:64]


def current_shard_name(explicit: str = "") -> str:
    for raw in (
        explicit,
        os.getenv("HETHONGSPIDER_MT5_SHARD_NAME", ""),
        os.getenv("SPIDER_MT5_SHARD_NAME", ""),
        os.getenv("SESSION_SHARD_ID", ""),
    ):
        value = normalize_shard_name(raw)
        if value:
            return value
    return ""


def current_report_suffix(explicit: str = "") -> str:
    for raw in (
        explicit,
        os.getenv("HETHONGSPIDER_MT5_REPORT_SUFFIX", ""),
        os.getenv("SPIDER_MT5_REPORT_SUFFIX", ""),
        current_shard_name(""),
    ):
        value = normalize_shard_name(raw)
        if value:
            return value
    return ""


def suffixed_path(path: Path, suffix: str = "") -> Path:
    resolved = Path(path)
    token = current_report_suffix(suffix)
    if not token:
        return resolved
    if resolved.suffix:
        return resolved.with_name(f"{resolved.stem}.{token}{resolved.suffix}")
    return resolved.with_name(f"{resolved.name}.{token}")


def default_manifest_path() -> Path:
    explicit = str(os.getenv("SESSION_SHARD_MANIFEST_PATH", "") or "").strip()
    if explicit:
        return Path(explicit).resolve()
    return (RUNNER_ROOT / "session_shards.json").resolve()


def load_shard_manifest(path: str = "") -> dict[str, Any]:
    manifest_path = Path(path).resolve() if str(path or "").strip() else default_manifest_path()
    if not manifest_path.is_file():
        return {"shards": []}
    try:
        payload = json.loads(manifest_path.read_text(encoding="utf-8"))
    except Exception:
        return {"shards": []}
    if not isinstance(payload, dict):
        return {"shards": []}
    shards = payload.get("shards")
    if not isinstance(shards, list):
        payload["shards"] = []
    return payload


def get_shard_config(shard_name: str, manifest_path: str = "") -> dict[str, Any]:
    target = current_shard_name(shard_name)
    if not target:
        return {}
    manifest = load_shard_manifest(manifest_path)
    for entry in list(manifest.get("shards") or []):
        if not isinstance(entry, dict):
            continue
        if normalize_shard_name(entry.get("name")) == target:
            return dict(entry)
    return {}


def shard_slot_ids(shard_name: str = "", manifest_path: str = "") -> list[str]:
    entry = get_shard_config(shard_name, manifest_path)
    raw_slot_ids = list(entry.get("slot_ids") or [])
    selected: list[str] = []
    seen: set[str] = set()
    for raw in raw_slot_ids:
        slot_id = normalize_slot_name(raw)
        if not slot_id or slot_id in seen:
            continue
        seen.add(slot_id)
        selected.append(slot_id)
    return selected


def shard_target_session_id(shard_name: str = "", manifest_path: str = "") -> int | None:
    entry = get_shard_config(shard_name, manifest_path)
    try:
        value = int(str(entry.get("target_session_id") or "").strip())
    except Exception:
        return None
    return value if value > 0 else None
