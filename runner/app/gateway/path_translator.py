# -*- coding: utf-8 -*-
"""Translate Linux paths in payload to Windows using MT5_INSTANCES_DIR + slot + terminal64.exe."""
from __future__ import annotations
import os
import re
from pathlib import Path
from typing import Any

def extract_slot_name_from_path(path: str) -> str | None:
    """From /tmp/mt5_instances/exness/slot_01/terminal64.exe or similar, return slot_01."""
    s = (path or "").strip().replace("\\", "/")
    if not s:
        return None
    parts = [p for p in s.split("/") if p]
    for p in reversed(parts):
        if p.lower() == "terminal64.exe":
            continue
        if re.match(r"slot_\d+", p, re.I):
            return p
    return None

def translate_terminal_path(terminal_path: str, instances_dir: str) -> str:
    """If path starts with /, rewrite to instances_dir + slot_name + terminal64.exe."""
    s = (terminal_path or "").strip()
    if not s:
        return s
    if os.name != "nt":
        return s
    if "\\" in s or (len(s) > 1 and s[1] == ":"):
        return s
    if not s.startswith("/"):
        return s
    slot = extract_slot_name_from_path(s)
    base = (instances_dir or "").strip()
    if not base:
        base = os.getenv("MT5_INSTANCES_DIR", "").strip()
    if not base:
        try:
            base = str(Path(__file__).resolve().parents[2] / "engineer" / "slots")
        except Exception:
            return s
    base_path = Path(base).resolve()
    if slot:
        out = base_path / slot / "terminal64.exe"
        return str(out)
    for prefix in ("/tmp/mt5_instances/", "mt5_instances/", "/tmp/", ""):
        if prefix and s.startswith(prefix):
            rel = s[len(prefix):].lstrip("/")
            break
    else:
        rel = s.lstrip("/")
    if not rel:
        return str(base_path / "terminal64.exe")
    parts = [p for p in rel.split("/") if p and p.lower() != "terminal64.exe"]
    result = base_path
    for p in parts:
        result = result / p
    return str(result / "terminal64.exe")

def translate_payload_paths(payload: dict[str, Any], instances_dir: str = "") -> dict[str, Any]:
    """In-place translate terminal_path (and any path starting with /) in payload. Returns payload."""
    if not isinstance(payload, dict):
        return payload
    key = "terminal_path"
    if key in payload and isinstance(payload[key], str) and payload[key].strip().startswith("/"):
        payload[key] = translate_terminal_path(payload[key], instances_dir)
    return payload