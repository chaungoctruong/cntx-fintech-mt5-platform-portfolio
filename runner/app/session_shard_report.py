from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Any

APP = Path(__file__).resolve().parent
RUNNER_ROOT = APP.parents[0]
LOGS_ROOT = APP.parents[1] / "logs"
if str(APP) not in sys.path:
    sys.path.insert(0, str(APP))

try:
    from session_shards import current_report_suffix, default_manifest_path, load_shard_manifest, normalize_shard_name, suffixed_path
except Exception:
    from runner.app.session_shards import (
        current_report_suffix,
        default_manifest_path,
        load_shard_manifest,
        normalize_shard_name,
        suffixed_path,
    )


def _read_json(path: Path) -> dict[str, Any]:
    try:
        if path.is_file():
            payload = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(payload, dict):
                return payload
    except Exception:
        pass
    return {}


def _report_path() -> Path:
    return (LOGS_ROOT / "session_shard_report.json").resolve()


def _shard_file(name: str, base_filename: str) -> Path:
    return suffixed_path((LOGS_ROOT / base_filename).resolve(), name)


def build_report(manifest_path: str = "") -> dict[str, Any]:
    resolved_manifest_path = Path(manifest_path).resolve() if str(manifest_path or "").strip() else default_manifest_path()
    manifest = load_shard_manifest(str(resolved_manifest_path))
    shards = list(manifest.get("shards") or [])

    shard_rows: list[dict[str, Any]] = []
    total_expected_slots = 0
    total_running_slots = 0
    global_missing_slots: list[str] = []

    for entry in shards:
        if not isinstance(entry, dict):
            continue
        shard_name = normalize_shard_name(entry.get("name"))
        if not shard_name:
            continue
        slot_ids = [str(item or "").strip() for item in list(entry.get("slot_ids") or []) if str(item or "").strip()]
        expected_slots = len(slot_ids)
        warm_pool_report = _read_json(_shard_file(shard_name, "warm_pool_report.json"))
        guard_status = _read_json(_shard_file(shard_name, "warm_slot_guard_status.json"))
        session_policy = _read_json(_shard_file(shard_name, "mt5_session_policy.json"))
        prewarm_report = _read_json(_shard_file(shard_name, "interactive_prewarm_report.json"))

        running_slots = int(warm_pool_report.get("running_slots") or 0)
        missing_slots = list(warm_pool_report.get("missing_slots") or [])
        total_expected_slots += expected_slots
        total_running_slots += running_slots
        global_missing_slots.extend(missing_slots)

        shard_rows.append(
            {
                "shard_name": shard_name,
                "report_suffix": current_report_suffix(shard_name),
                "expected_slots": expected_slots,
                "slot_ids": slot_ids,
                "target_session_id": warm_pool_report.get("target_session_id") or session_policy.get("target_session_id"),
                "running_slots": running_slots,
                "missing_slots": missing_slots,
                "missing_count": len(missing_slots),
                "out_of_policy_slots": list(warm_pool_report.get("out_of_policy_slots") or []),
                "guard_repair_slots": list(guard_status.get("repair_slots") or []),
                "guard_running_slots": int(guard_status.get("running_slots") or 0),
                "guard_missing_slots": list(guard_status.get("missing_slots") or []),
                "last_policy_source": str(session_policy.get("source") or ""),
                "last_prewarm_running_count": int(prewarm_report.get("running_count") or 0),
                "last_prewarm_failed_count": int(prewarm_report.get("failed_count") or 0),
                "healthy": running_slots >= expected_slots and len(list(warm_pool_report.get("out_of_policy_slots") or [])) == 0,
            }
        )

    payload = {
        "generated_at": time.time(),
        "manifest_path": str(resolved_manifest_path),
        "default_shard": str(manifest.get("default_shard") or ""),
        "total_shards": len(shard_rows),
        "total_expected_slots": total_expected_slots,
        "total_running_slots": total_running_slots,
        "total_missing_slots": max(0, total_expected_slots - total_running_slots),
        "all_healthy": total_expected_slots > 0 and total_running_slots >= total_expected_slots and all(
            bool(row.get("healthy")) for row in shard_rows
        ),
        "missing_slots": global_missing_slots,
        "shards": shard_rows,
    }
    return payload


def main() -> int:
    parser = argparse.ArgumentParser(description="Aggregate product-style warm-pool status across session shards.")
    parser.add_argument("--manifest-path", default="", help="Optional explicit path to session shard manifest JSON.")
    parser.add_argument("--pretty", action="store_true", help="Pretty-print JSON to stdout.")
    args = parser.parse_args()

    payload = build_report(str(args.manifest_path or ""))
    report_path = _report_path()
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    if args.pretty:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(json.dumps(payload, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
