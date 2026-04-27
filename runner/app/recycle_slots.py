from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from dataclasses import asdict, dataclass
from pathlib import Path

APP = Path(__file__).resolve().parent
if str(APP) not in sys.path:
    sys.path.insert(0, str(APP))

try:
    from interactive_prewarm import _selected_slot_names
    from session_shards import current_report_suffix, current_shard_name, suffixed_path
    from shared.config import RunnerEnv, ensure_required_env, load_env
    from worker.mt5_surgeon import (
        cleanup_mt5_runtime_state,
        cleanup_stale_mt5_ipc_artifacts,
        kill_existing_terminal,
    )
except Exception:
    from runner.app.interactive_prewarm import _selected_slot_names
    from runner.app.session_shards import current_report_suffix, current_shard_name, suffixed_path
    from runner.app.shared.config import RunnerEnv, ensure_required_env, load_env
    from runner.app.worker.mt5_surgeon import (
        cleanup_mt5_runtime_state,
        cleanup_stale_mt5_ipc_artifacts,
        kill_existing_terminal,
    )


@dataclass
class SlotRecycleResult:
    slot_id: str
    terminal_path: str
    killed: bool = False
    skipped: bool = False
    skip_reason: str = ""
    runtime_removed: int = 0
    stale_removed: int = 0
    error: str = ""


def _default_slots_root(env: RunnerEnv) -> Path:
    base = str(getattr(env, "mt5_instances_dir", "") or "").strip()
    if base:
        return Path(base).resolve()
    return (APP.parents[1] / "engineer" / "slots").resolve()


def _slot_names(max_slots: int) -> list[str]:
    return [f"slot_{i:02d}" for i in range(1, max_slots + 1)]


def _write_report(report_path: Path, payload: dict) -> None:
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def _slot_key(value: object) -> str:
    raw = str(value or "").strip().lower().replace("-", "_")
    if raw.isdigit():
        return f"slot_{int(raw):02d}"
    if raw.startswith("slot_"):
        tail = raw.split("slot_", 1)[1]
        if tail.isdigit():
            return f"slot_{int(tail):02d}"
    return raw


def _read_json(path: Path) -> dict:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}
    return payload if isinstance(payload, dict) else {}


def _slot_has_live_work(env: RunnerEnv, slot_id: str) -> tuple[bool, str]:
    target = _slot_key(slot_id)
    checks = (
        ("active_job_present", env.active_jobs_dir()),
        ("pending_job_present", env.pending_jobs_dir()),
        ("pending_verification_present", env.interactive_verification_requests_dir()),
    )
    for reason, directory in checks:
        if not directory.is_dir():
            continue
        for path in directory.glob("*.json"):
            payload = _read_json(path)
            payload_slot = _slot_key(payload.get("slot_id") or payload.get("assigned_slot_id") or "")
            # Maintenance recycle must fail closed when a live-work record cannot be tied to a slot.
            if not payload_slot and reason in {"active_job_present", "pending_job_present"}:
                return True, f"{reason}:unknown_slot:{path.name}"
            if payload_slot == target:
                return True, f"{reason}:{path.name}"
    return False, ""


def _recycle_one(slot_dir: Path, env: RunnerEnv) -> SlotRecycleResult:
    terminal = slot_dir / "terminal64.exe"
    result = SlotRecycleResult(slot_id=slot_dir.name, terminal_path=str(terminal))

    if not terminal.is_file():
        result.error = "missing_terminal"
        return result

    has_work, reason = _slot_has_live_work(env, slot_dir.name)
    if has_work:
        result.skipped = True
        result.skip_reason = reason
        return result

    try:
        kill_existing_terminal(slot_dir)
        result.killed = True
        result.runtime_removed = len(cleanup_mt5_runtime_state(slot_dir))
        result.stale_removed = len(cleanup_stale_mt5_ipc_artifacts(slot_dir))
    except Exception as exc:
        result.error = f"{type(exc).__name__}:{exc}"

    return result


def main() -> int:
    load_env()
    ensure_required_env()
    env = RunnerEnv()

    parser = argparse.ArgumentParser(description="Recycle hethongspider slot terminals safely.")
    parser.add_argument("--slots", type=int, default=int(env.max_slots), help="Number of slots to recycle.")
    parser.add_argument("--slot-ids", default="", help="Comma-separated explicit slot ids, e.g. slot_01,slot_03,5")
    parser.add_argument("--shard-name", default="", help="Optional shard name for product multi-session partitioning.")
    parser.add_argument("--report-suffix", default="", help="Optional suffix for per-shard recycle reports.")
    parser.add_argument("--reopen", action="store_true", help="Reopen slots with the interactive prewarm flow after cleanup.")
    parser.add_argument("--stagger-sec", type=float, default=2.0, help="Pause between slot cleanup operations.")
    parser.add_argument("--reopen-stagger-sec", type=float, default=4.0, help="Pause between reopen slot launches.")
    parser.add_argument("--reopen-settle-sec", type=float, default=8.0, help="Initial liveness settle time for reopen.")
    parser.add_argument("--reopen-stable-sec", type=float, default=10.0, help="Extra stability window for reopen.")
    parser.add_argument("--reopen-final-settle-sec", type=float, default=20.0, help="Global final settle after reopen batch.")
    parser.add_argument("--reopen-attempts", type=int, default=2, help="Launch attempts per reopened slot.")
    args = parser.parse_args()

    slots_root = _default_slots_root(env)
    effective_slot_ids = str(args.slot_ids or ",".join(list(getattr(env, "session_shard_slot_ids", []) or [])))
    selected_slots = _selected_slot_names(int(env.max_slots), int(args.slots), effective_slot_ids)
    report_path = suffixed_path(
        (APP.parents[1] / "logs" / "weekly_recycle_report.json").resolve(),
        str(args.report_suffix or ""),
    )
    payload: dict[str, object] = {
        "shard_name": current_shard_name(str(args.shard_name or "")),
        "report_suffix": current_report_suffix(str(args.report_suffix or "")),
        "slots_root": str(slots_root),
        "requested_slots": len(selected_slots),
        "requested_slot_ids": list(selected_slots),
        "reopen": bool(args.reopen),
        "stagger_sec": float(args.stagger_sec),
        "started_at": time.time(),
        "results": [],
    }

    print(f"Recycle start root={slots_root}")
    results: list[SlotRecycleResult] = []
    for slot_name in selected_slots:
        slot_dir = slots_root / slot_name
        if not slot_dir.is_dir():
            result = SlotRecycleResult(
                slot_id=slot_name,
                terminal_path=str(slot_dir / "terminal64.exe"),
                error="missing_slot_dir",
            )
        else:
            result = _recycle_one(slot_dir, env)
        results.append(result)
        if result.skipped:
            print(f"[skip] {result.slot_id} reason={result.skip_reason}")
        elif result.error:
            print(f"[warn] {result.slot_id} error={result.error}")
        else:
            print(
                f"[ok] {result.slot_id} killed={result.killed} runtime_removed={result.runtime_removed} stale_removed={result.stale_removed}"
            )
        time.sleep(float(args.stagger_sec))

    payload["results"] = [asdict(item) for item in results]
    payload["finished_at"] = time.time()
    _write_report(report_path, payload)
    print(f"Report={report_path}")

    if args.reopen:
        cmd = [
            sys.executable,
            "-m",
            "runner.app.interactive_prewarm",
            "--slot-ids",
            ",".join(selected_slots),
            "--slots",
            str(len(selected_slots)),
            "--shard-name",
            str(args.shard_name or ""),
            "--report-suffix",
            str(args.report_suffix or ""),
            "--stagger-sec",
            str(max(0.1, float(args.reopen_stagger_sec))),
            "--settle-sec",
            str(max(0.1, float(args.reopen_settle_sec))),
            "--stable-sec",
            str(max(0.0, float(args.reopen_stable_sec))),
            "--final-settle-sec",
            str(max(0.1, float(args.reopen_final_settle_sec))),
            "--attempts",
            str(max(1, int(args.reopen_attempts))),
        ]
        print("Reopen with interactive prewarm...")
        return subprocess.call(cmd, cwd=str(APP.parents[1]))

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
