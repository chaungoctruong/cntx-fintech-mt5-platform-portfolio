from __future__ import annotations

from pathlib import Path

from runner.app.shared.event_contract import normalize_slot_id

_REQUEST_RESPONSE_PATTERNS = ("*.json", "*.json.*", "*.processing")
_SNAPSHOT_PATTERNS = ("*.json", "*.json.*")


def _unlink_pattern(base_dir: Path, pattern: str) -> None:
    for path in base_dir.glob(pattern):
        try:
            path.unlink(missing_ok=True)
        except Exception:
            pass


def clear_slot_execution_artifacts(env, slot_id: str) -> None:
    norm_slot = normalize_slot_id(slot_id)
    if not norm_slot:
        return

    for base_dir in (
        env.execution_requests_dir(norm_slot),
        env.execution_responses_dir(norm_slot),
    ):
        for pattern in _REQUEST_RESPONSE_PATTERNS:
            _unlink_pattern(base_dir, pattern)

    snapshots_dir = env.execution_snapshots_dir()
    for pattern in _SNAPSHOT_PATTERNS:
        _unlink_pattern(snapshots_dir, f"{norm_slot}{pattern[1:]}")
