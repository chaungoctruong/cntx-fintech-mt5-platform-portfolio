# -*- coding: utf-8 -*-
"""
Slot discovery: resolve MT5 instances directory and discover terminal64 paths.
Windows path-safe. Used by WindowsSlotManager.
Fixes double-nesting spider/spider: BASE_DIR is the root that contains 'engineer'.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any


def get_base_dir(this_file: Path) -> Path:
    """
    Resolve project root (directory that contains 'engineer') to avoid spider/spider double-nesting.
    Walks up from this_file until a directory containing an 'engineer' subdir is found.
    This base is used elsewhere for dynamic bot_code path: engineer/<bot_code>/src.
    """
    this_file = Path(this_file).resolve()
    for p in this_file.parents:
        try:
            engineer_dir = p / "engineer"
            if engineer_dir.exists() and engineer_dir.is_dir():
                return p.resolve()
        except (OSError, RuntimeError):
            continue
    return this_file.parents[2] if len(this_file.parents) > 2 else this_file.parent


def get_candidate_instances_dirs(configured_dir: str, this_file: Path) -> list[Path]:
    """Build list of candidate paths for MT5 instances (configured + relative to this_file)."""
    candidates: list[Path] = []
    seen: set[str] = set()

    def _add(path_like: Any) -> None:
        try:
            p = Path(str(path_like)).expanduser().resolve()
        except Exception:
            return
        key = str(p).lower()
        if key in seen:
            return
        seen.add(key)
        candidates.append(p)

    if (configured_dir or "").strip():
        _add(configured_dir.strip())

    base_dir = get_base_dir(this_file)
    suffixes = (
        ("engineer", "slots"),
        ("engines", "slots"),
        ("MT5_Instances",),
    )
    for suffix in suffixes:
        _add(base_dir.joinpath(*suffix))
    max_depth = min(5, len(this_file.parents))
    for i in range(max_depth):
        base = this_file.parents[i]
        for suffix in suffixes:
            _add(base.joinpath(*suffix))

    return candidates


def resolve_instances_dir(configured_dir: str, terminal_exe: str, this_file: Path) -> Path:
    """
    Resolve the MT5 instances directory (first candidate that exists and contains terminal_exe).
    Raises RuntimeError if not found.
    """
    candidates = get_candidate_instances_dirs(configured_dir, this_file)
    for cand in candidates:
        try:
            if not cand.exists() or not cand.is_dir():
                continue
            if any(x.is_file() for x in cand.rglob(terminal_exe)):
                return cand
        except Exception:
            continue

    raise RuntimeError(
        f"MT5_INSTANCES_DIR not found or has no {terminal_exe}: configured={configured_dir}"
    )


def discover_terminal_paths(base: Path, terminal_exe: str) -> list[Path]:
    """Discover all terminal executable paths under base (e.g. slot_01/terminal64.exe)."""
    results: list[Path] = []
    seen: set[str] = set()
    for candidate in sorted(base.rglob(terminal_exe)):
        try:
            resolved = candidate.resolve()
            key = str(resolved).lower()
            if key in seen or not resolved.is_file():
                continue
            seen.add(key)
            results.append(resolved)
        except Exception:
            continue
    return results
