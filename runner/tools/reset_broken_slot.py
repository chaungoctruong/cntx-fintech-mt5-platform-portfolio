"""Manually reset a BROKEN slot back to READY so it can accept a fresh START_BOT.

Use only when:
- The slot is BROKEN with failure_category=mt5 AND mt5_recovery_attempts has been exhausted.
- There is NO live bot worker on this slot (worker_pid is dead).
- The slot terminal is alive and supervised by warm_slot_guard.

This tool does NOT:
- Touch any other slot.
- Spawn or kill any process.
- Modify trading config.
- Modify active_jobs/<account>.json (left for the next START_BOT path to overwrite).
- Touch Redis or DB.
- Call order_send / position_close / order_modify.

Usage (dry-run by default):
    python runner\\tools\\reset_broken_slot.py --slot slot_02 --dry-run
    python runner\\tools\\reset_broken_slot.py --slot slot_02
    python runner\\tools\\reset_broken_slot.py --slots slot_02,slot_03,slot_04,slot_05,slot_10 --apply

Live ACTIVE slots are blocked: the tool refuses to touch any slot whose worker_pid
is alive, or whose state is ACTIVE/PREPARING/VERIFYING/STOPPING.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from runner.app.shared.config import RunnerEnv, ensure_required_env, load_env  # noqa: E402
from runner.models.slot_runtime import (  # noqa: E402
    SlotFailureCategory,
    SlotRuntimeRecord,
    SlotState,
    SlotStateMachine,
)
from runner.slot_manager.state_store import SlotStateStore  # noqa: E402

PROTECTED_STATES = {
    SlotState.ACTIVE,
    SlotState.PREPARING,
    SlotState.VERIFYING,
    SlotState.STOPPING,
}

LIVE_FORBIDDEN_SLOTS = {"slot_06", "slot_07", "slot_08", "slot_09"}

RECOVERY_KEYS_TO_CLEAR = (
    "interactive_handoff_pending",
    "interactive_handoff_requested_at",
    "interactive_handoff_deadline_at",
    "interactive_handoff_target_session_id",
    "interactive_handoff_error",
)

RECOVERY_KEYS_TO_RESET = {
    "mt5_recovery_status": "",
    "mt5_recovery_attempts": 0,
    "mt5_recovery_retry_after": 0.0,
    "mt5_recovery_last_failed_at": 0.0,
    "last_mt5_recovery_error": "",
    "last_mt5_recovery_reason": "",
}


def _is_pid_alive(pid: int) -> bool:
    if not pid or pid <= 0:
        return False
    try:
        import psutil

        return bool(psutil.pid_exists(int(pid)))
    except Exception:
        return False


def _classify(record: SlotRuntimeRecord) -> tuple[bool, str]:
    if record.slot_id in LIVE_FORBIDDEN_SLOTS:
        return False, f"slot_in_live_forbidden_set:{record.slot_id}"
    if record.state in PROTECTED_STATES:
        return False, f"slot_state_protected:{record.state.value}"
    if record.state != SlotState.BROKEN:
        return False, f"slot_not_broken:{record.state.value}"
    pid = int(record.worker_pid or 0)
    if pid > 0 and _is_pid_alive(pid):
        return False, f"worker_alive:pid={pid}"
    return True, "eligible"


def _show_record(record: SlotRuntimeRecord) -> dict:
    binding = record.binding.to_dict() if record.binding else None
    return {
        "slot_id": record.slot_id,
        "state": record.state.value,
        "sticky_account_id": record.sticky_account_id,
        "account_id": record.account_id,
        "deployment_id": record.deployment_id,
        "worker_pid": record.worker_pid,
        "failure_category": record.failure_category,
        "last_reason": record.last_reason,
        "last_error": record.last_error,
        "binding_present": bool(binding),
        "metadata_recovery": {k: record.metadata.get(k) for k in (
            "mt5_recovery_status",
            "mt5_recovery_attempts",
            "mt5_recovery_retry_after",
            "last_mt5_recovery_error",
            "interactive_handoff_pending",
        )},
    }


def reset_record(record: SlotRuntimeRecord, store: SlotStateStore, *, dry_run: bool) -> dict:
    before = _show_record(record)

    record.clear_binding(keep_sticky=True)

    for key in RECOVERY_KEYS_TO_CLEAR:
        record.metadata.pop(key, None)
    for key in (
        "warm_guard_recovery_status",
        "warm_guard_recovery_requested_at",
        "warm_guard_recovery_reason",
        "warm_guard_recovery_job_id",
        "warm_guard_recovery_trace_id",
    ):
        record.metadata.pop(key, None)

    record.heartbeat_at = 0.0
    record.worker_pid = None

    persist = (lambda r: None) if dry_run else store.save

    machine = SlotStateMachine(record, persist=persist, emit=None)
    if machine.can_transition(SlotState.REBUILDING):
        machine.transition(
            SlotState.REBUILDING,
            reason="manual_reset_broken_slot",
            error="",
            failure_category="",
        )
        machine = SlotStateMachine(record, persist=persist, emit=None)
    if machine.can_transition(SlotState.READY):
        machine.transition(
            SlotState.READY,
            reason="manual_reset_broken_slot_complete",
            error="",
            failure_category="",
        )

    after = _show_record(record)
    return {"slot_id": record.slot_id, "before": before, "after": after, "applied": not dry_run}


def main() -> int:
    parser = argparse.ArgumentParser(description="Reset a BROKEN slot back to READY (sticky preserved).")
    parser.add_argument("--slot", default="", help="Single slot id, e.g. slot_02.")
    parser.add_argument("--slots", default="", help="Comma-separated slot ids.")
    parser.add_argument("--apply", action="store_true", help="Apply changes (otherwise dry-run only).")
    parser.add_argument("--dry-run", action="store_true", help="Force dry-run (default behavior).")
    parser.add_argument(
        "--report",
        default=str(Path(__file__).resolve().parents[1] / "logs" / "reset_broken_slot.json"),
        help="Where to write the JSON report.",
    )
    args = parser.parse_args()

    if args.apply and args.dry_run:
        print("[ERROR] cannot pass both --apply and --dry-run", flush=True)
        return 2
    dry_run = not args.apply

    targets: list[str] = []
    if args.slot:
        targets.append(args.slot.strip())
    if args.slots:
        targets.extend([s.strip() for s in args.slots.split(",") if s.strip()])
    if not targets:
        print("[ERROR] no slot specified. Use --slot slot_02 or --slots slot_02,slot_03", flush=True)
        return 2

    load_env()
    ensure_required_env()
    env = RunnerEnv()
    profile = str(os.getenv("RUNNER_PROFILE_CLASS") or "normal").strip().lower() or "normal"
    store = SlotStateStore(env.storage_dir / "slot_registry", env.node_id, profile)

    out = {
        "started_at_utc": datetime.now(timezone.utc).isoformat(),
        "dry_run": dry_run,
        "targets": targets,
        "results": [],
    }

    for slot_id in targets:
        record = store.load(slot_id)
        if record is None:
            print(f"[SKIP] {slot_id} not found in slot_registry", flush=True)
            out["results"].append({"slot_id": slot_id, "status": "not_found"})
            continue

        ok, reason = _classify(record)
        if not ok:
            print(f"[REFUSE] {slot_id} reason={reason}", flush=True)
            print(f"         current={json.dumps(_show_record(record), ensure_ascii=False)}", flush=True)
            out["results"].append({"slot_id": slot_id, "status": "refused", "reason": reason, "snapshot": _show_record(record)})
            continue

        diff = reset_record(record, store, dry_run=dry_run)
        diff["status"] = "reset_dry_run" if dry_run else "reset_applied"
        out["results"].append(diff)
        print(f"[{'DRY-RUN' if dry_run else 'APPLIED'}] {slot_id}", flush=True)
        print(f"  BEFORE: {json.dumps(diff['before'], ensure_ascii=False)}", flush=True)
        print(f"  AFTER : {json.dumps(diff['after'], ensure_ascii=False)}", flush=True)

    Path(args.report).parent.mkdir(parents=True, exist_ok=True)
    Path(args.report).write_text(json.dumps(out, indent=2), encoding="utf-8")
    print(f"\n[REPORT] saved: {args.report}", flush=True)
    if dry_run:
        print("\n[NOTE] this was a DRY-RUN. Re-run with --apply to persist changes.", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
