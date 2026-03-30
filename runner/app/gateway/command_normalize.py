"""Canonical MT5 runner command types and alias normalization (single source of truth)."""

from __future__ import annotations

# incoming alias -> canonical internal cmd_type stored in job JSON / logs
_ALIAS_TO_CANONICAL: dict[str, str] = {
    "prepare_account": "prepare_account",
    "start_bot": "start_bot",
    "stop_bot": "stop_bot",
    "soft_detach": "soft_detach",
    "disconnect_account": "soft_detach",
    "disconnect": "soft_detach",
    "delete_profile": "profile_purge",
    "remove_profile": "profile_purge",
    "delete_account": "profile_purge",
    "unlink": "profile_purge",
    "purge_profile": "profile_purge",
    "profile_purge": "profile_purge",
}

SUPPORTED_CANONICAL: frozenset[str] = frozenset(_ALIAS_TO_CANONICAL.values())


def normalize_command_type(incoming: str) -> tuple[str, str]:
    """
    Returns (canonical_cmd_type, incoming_lowered).
    Unknown names pass through lowercased so callers can mark [CMD_UNSUPPORTED].
    """
    inc = str(incoming or "").strip().lower()
    if not inc:
        return "", ""
    canon = _ALIAS_TO_CANONICAL.get(inc, inc)
    return canon, inc


def pending_job_filename(canonical: str, profile_id: str) -> str:
    """Deterministic pending_jobs filename (basename only)."""
    pid = str(profile_id or "").strip()
    if canonical in {"prepare_account", "start_bot"}:
        return f"{pid}.json"
    if canonical == "stop_bot":
        return f"stop_{pid}.json"
    if canonical == "soft_detach":
        return f"soft_detach_{pid}.json"
    if canonical == "profile_purge":
        return f"purge_{pid}.json"
    return f"{pid}.json"
