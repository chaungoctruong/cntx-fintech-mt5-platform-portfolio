from __future__ import annotations

import argparse
import concurrent.futures
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

APP = Path(__file__).resolve().parent
REPO_ROOT = APP.parents[1]
LOGS_ROOT = (REPO_ROOT / "logs").resolve()
STORAGE_ROOT = (APP / "storage" / "verification_stress").resolve()

if str(APP) not in sys.path:
    sys.path.insert(0, str(APP))

try:
    from session_shards import current_report_suffix, current_shard_name, suffixed_path
except Exception:
    from runner.app.session_shards import current_report_suffix, current_shard_name, suffixed_path


def _parse_pairs(raw: str) -> list[tuple[str, str]]:
    pairs: list[tuple[str, str]] = []
    seen: set[tuple[str, str]] = set()
    seen_slots: dict[str, str] = {}
    for item in str(raw or "").replace(";", ",").split(","):
        token = str(item or "").strip()
        if not token or ":" not in token:
            continue
        account_id, slot_id = token.split(":", 1)
        account_id = str(account_id or "").strip()
        slot_id = str(slot_id or "").strip()
        if not account_id or not slot_id:
            continue
        existing_account = seen_slots.get(slot_id)
        if existing_account and existing_account != account_id:
            raise ValueError(f"duplicate_slot_id:{slot_id}")
        seen_slots[slot_id] = account_id
        pair = (account_id, slot_id)
        if pair in seen:
            continue
        seen.add(pair)
        pairs.append(pair)
    return pairs


def _report_path(name: str = "") -> Path:
    STORAGE_ROOT.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime())
    suffix = str(name or "").strip() or stamp
    return STORAGE_ROOT / f"{suffix}.json"


def _pause_file(report_suffix: str = "") -> Path:
    return suffixed_path(LOGS_ROOT / "warm_guard.pause", report_suffix)


def _write_pause_file(reason: str, report_suffix: str = "") -> None:
    payload = {
        "created_at": time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime()),
        "pid": os.getpid(),
        "reason": str(reason or "").strip() or "verification_stress",
    }
    _pause_file(report_suffix).write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")


def _run_probe(
    *,
    python_exe: str,
    job_id: int,
    account_id: str,
    slot_id: str,
    timeout_sec: int,
    cleanup_terminal: bool,
    disable_verifier_subprocess: bool,
    post_result: bool,
) -> dict[str, Any]:
    cmd = [
        python_exe,
        "-m",
        "runner.tools.verification_probe",
        "--job-id",
        str(job_id),
        "--account-id",
        str(account_id),
        "--slot-id",
        str(slot_id),
        "--timeout",
        str(timeout_sec),
    ]
    if cleanup_terminal:
        cmd.append("--cleanup-terminal")
    if post_result:
        cmd.append("--post-result")

    child_env = dict(os.environ)
    if disable_verifier_subprocess:
        child_env["RUNNER_VERIFICATION_SUBPROCESS_ENABLED"] = "0"

    started_at = time.time()
    try:
        completed = subprocess.run(
            cmd,
            cwd=str(REPO_ROOT),
            env=child_env,
            capture_output=True,
            text=True,
            timeout=max(timeout_sec + 60, 90),
            check=False,
        )
        stdout = str(completed.stdout or "").strip()
        stderr = str(completed.stderr or "").strip()
        parsed = json.loads(stdout) if stdout else {}
        return {
            "job_id": job_id,
            "account_id": str(account_id),
            "slot_id": str(slot_id),
            "started_at": started_at,
            "finished_at": time.time(),
            "elapsed_sec": round(max(0.0, time.time() - started_at), 3),
            "returncode": int(completed.returncode),
            "stdout_json": parsed if isinstance(parsed, dict) else {"raw": parsed},
            "stderr": stderr,
        }
    except subprocess.TimeoutExpired as exc:
        return {
            "job_id": job_id,
            "account_id": str(account_id),
            "slot_id": str(slot_id),
            "started_at": started_at,
            "finished_at": time.time(),
            "elapsed_sec": round(max(0.0, time.time() - started_at), 3),
            "returncode": -1,
            "stdout_json": {},
            "stderr": f"verification_stress_timeout:{type(exc).__name__}",
        }


def _rewarm_slots(*, python_exe: str, slot_ids: list[str], shard_name: str = "", report_suffix: str = "") -> dict[str, Any]:
    if not slot_ids:
        return {"ran": False, "slot_ids": []}
    cmd = [
        python_exe,
        "-m",
        "runner.app.interactive_prewarm",
        "--slot-ids",
        ",".join(slot_ids),
        "--shard-name",
        str(shard_name or ""),
        "--report-suffix",
        str(report_suffix or ""),
        "--stagger-sec",
        "1",
        "--settle-sec",
        "5",
        "--stable-sec",
        "10",
        "--final-settle-sec",
        "10",
        "--attempts",
        "2",
    ]
    completed = subprocess.run(
        cmd,
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        timeout=180,
        check=False,
    )
    return {
        "ran": True,
        "slot_ids": list(slot_ids),
        "returncode": int(completed.returncode),
        "stdout": str(completed.stdout or "").strip(),
        "stderr": str(completed.stderr or "").strip(),
    }


def _probe_succeeded(item: dict[str, Any], *, require_callback: bool) -> bool:
    if int(item.get("returncode") or 0) != 0:
        return False
    payload = dict(item.get("stdout_json") or {})
    result = dict(payload.get("result") or {})
    if not bool(result.get("verified")):
        return False
    if require_callback:
        callback = dict(payload.get("callback_response") or {})
        if callback.get("ok") is not True:
            return False
    return True


def main() -> int:
    parser = argparse.ArgumentParser(description="Run parallel verification probes inside the workspace and optionally rewarm slots.")
    parser.add_argument("--pairs", required=True, help="Comma-separated account_id:slot_id pairs, e.g. 27:slot-03,26:slot-04")
    parser.add_argument("--timeout", type=int, default=60, help="Per-probe timeout in seconds.")
    parser.add_argument("--parallel", type=int, default=3, help="Max concurrent probes.")
    parser.add_argument("--cleanup-terminal", action="store_true", help="Kill the slot terminal if a probe times out.")
    parser.add_argument("--disable-verifier-subprocess", action="store_true", help="Force AccountVerifier to run without its inner subprocess layer.")
    parser.add_argument("--post-result", action="store_true", help="POST each probe result back through the backend callback path.")
    parser.add_argument("--rewarm-after", action="store_true", help="Run interactive prewarm on all touched slots after the batch.")
    parser.add_argument("--pause-warm-guard", action="store_true", help="Create warm_guard.pause while the batch is running.")
    parser.add_argument("--report-name", default="", help="Optional custom report filename stem.")
    parser.add_argument("--shard-name", default="", help="Optional shard name for product multi-session partitioning.")
    parser.add_argument("--report-suffix", default="", help="Optional suffix for per-shard pause/report files.")
    args = parser.parse_args()

    try:
        pairs = _parse_pairs(args.pairs)
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc
    if not pairs:
        raise SystemExit("No valid account_id:slot_id pairs were provided.")

    pause_path = _pause_file(str(args.report_suffix or ""))
    pause_existed = pause_path.exists()
    if args.pause_warm_guard and not pause_existed:
        _write_pause_file("verification_stress_batch", str(args.report_suffix or ""))

    python_exe = sys.executable
    started_at = time.time()
    base_job_id = int(started_at)
    results: list[dict[str, Any]] = []

    try:
        with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, int(args.parallel))) as pool:
            future_map = {}
            for index, (account_id, slot_id) in enumerate(pairs, start=1):
                job_id = int(f"{base_job_id}{index:02d}")
                future = pool.submit(
                    _run_probe,
                    python_exe=python_exe,
                    job_id=job_id,
                    account_id=account_id,
                    slot_id=slot_id,
                    timeout_sec=max(10, int(args.timeout)),
                    cleanup_terminal=bool(args.cleanup_terminal),
                    disable_verifier_subprocess=bool(args.disable_verifier_subprocess),
                    post_result=bool(args.post_result),
                )
                future_map[future] = (account_id, slot_id, job_id)

            for future in concurrent.futures.as_completed(future_map):
                results.append(future.result())
    finally:
        if args.pause_warm_guard and not pause_existed:
            try:
                pause_path.unlink(missing_ok=True)
            except Exception:
                pass

    results.sort(key=lambda item: int(item.get("job_id") or 0))
    touched_slots = [slot_id for _, slot_id in pairs]
    rewarm_result = (
        _rewarm_slots(
            python_exe=python_exe,
            slot_ids=touched_slots,
            shard_name=str(args.shard_name or ""),
            report_suffix=str(args.report_suffix or ""),
        )
        if args.rewarm_after
        else {"ran": False, "slot_ids": touched_slots}
    )

    summary = {
        "shard_name": current_shard_name(str(args.shard_name or "")),
        "report_suffix": current_report_suffix(str(args.report_suffix or "")),
        "started_at": started_at,
        "finished_at": time.time(),
        "elapsed_sec": round(max(0.0, time.time() - started_at), 3),
        "pairs": [{"account_id": account_id, "slot_id": slot_id} for account_id, slot_id in pairs],
        "parallel": max(1, int(args.parallel)),
        "timeout_sec": max(10, int(args.timeout)),
        "cleanup_terminal": bool(args.cleanup_terminal),
        "disable_verifier_subprocess": bool(args.disable_verifier_subprocess),
        "post_result": bool(args.post_result),
        "pause_warm_guard_requested": bool(args.pause_warm_guard),
        "pause_preexisted": pause_existed,
        "results": results,
        "rewarm": rewarm_result,
    }
    success_count = sum(1 for item in results if _probe_succeeded(item, require_callback=bool(args.post_result)))
    failure_count = len(results) - success_count
    summary["success_count"] = success_count
    summary["failure_count"] = failure_count

    report_path = _report_path(args.report_name)
    report_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    print(json.dumps({"report_path": str(report_path), "summary": summary}, ensure_ascii=False, indent=2, default=str))
    if failure_count > 0:
        return 1
    if args.rewarm_after and int(rewarm_result.get("returncode") or 0) != 0:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
