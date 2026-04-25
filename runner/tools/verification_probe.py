"""MANDATORY: Read repository-root AGENTS.md before editing verification/bootstrap behavior."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

_repo_root = Path(__file__).resolve().parents[2]
if str(_repo_root) not in sys.path:
    sys.path.insert(0, str(_repo_root))

try:
    from shared.config import RunnerEnv, ensure_required_env, load_env
    from shared.event_contract import contract_slot_id, normalize_slot_id
    from worker.mt5_surgeon import kill_existing_terminal
except Exception:
    from runner.app.shared.config import RunnerEnv, ensure_required_env, load_env
    from runner.app.shared.event_contract import contract_slot_id, normalize_slot_id
    from runner.app.worker.mt5_surgeon import kill_existing_terminal

from runner.control_plane.client import LinuxBackendClient


def parse_args() -> argparse.Namespace:
    ap = argparse.ArgumentParser(description="Run a timeout-safe account verification probe for the Windows runner")
    ap.add_argument("--job-id", required=True, type=int)
    ap.add_argument("--account-id", required=True, type=int)
    ap.add_argument("--slot-id", default="slot-01")
    ap.add_argument("--timeout", type=int, default=120, help="subprocess timeout in seconds")
    ap.add_argument("--post-result", action="store_true", help="POST the verification result back to backend")
    ap.add_argument("--cleanup-terminal", action="store_true", help="kill the slot terminal if the probe times out")
    return ap.parse_args()


def _payload_file(env: RunnerEnv, job_id: int) -> Path:
    root = (env.storage_dir / "verification_probe").resolve()
    root.mkdir(parents=True, exist_ok=True)
    return root / f"{job_id}.json"


def _trace_file(env: RunnerEnv, job_id: int) -> Path:
    root = (env.storage_dir / "verification_probe").resolve()
    root.mkdir(parents=True, exist_ok=True)
    return root / f"{job_id}.trace.json"


def _build_child_code() -> str:
    return r"""
import json
import sys
from pathlib import Path

job_file = Path(sys.argv[1])
raw = json.loads(job_file.read_text(encoding='utf-8'))

from runner.app.shared.config import RunnerEnv, load_env, ensure_required_env
from runner.control_plane.client import LinuxBackendClient
from runner.control_plane.verification import AccountVerifier
from runner.mt5_adapter.worker_managed import WorkerManagedMT5Adapter

load_env()
ensure_required_env()
env = RunnerEnv()
backend = LinuxBackendClient(env)
bundle = backend.fetch_account_bundle(str(raw['account_id']))
if isinstance(bundle.get('data'), dict):
    bundle = {**bundle['data'], **bundle}
verifier = AccountVerifier(env, execution_adapter=WorkerManagedMT5Adapter(env), slot_manager=None)
result = verifier.verify({**bundle, **raw})
sys.stdout.write(json.dumps(result, ensure_ascii=False))
"""


def _resolve_repo_slot_root(env: RunnerEnv, slot_storage_id: str) -> Path:
    if env.mt5_instances_dir:
        return (Path(env.mt5_instances_dir).resolve() / slot_storage_id).resolve()
    return (_repo_root / "engineer" / "slots" / slot_storage_id).resolve()


def _guarded_terminal_dir(env: RunnerEnv, slot_storage_id: str) -> Path:
    slot_dir = _resolve_repo_slot_root(env, slot_storage_id)
    if not slot_dir.is_dir():
        raise RuntimeError(f"slot_dir_missing:{slot_dir}")
    return slot_dir


def _kill_terminal(env: RunnerEnv, slot_storage_id: str) -> dict[str, Any]:
    slot_dir = _guarded_terminal_dir(env, slot_storage_id)
    kill_existing_terminal(str(slot_dir))
    return {
        "slot_dir": str(slot_dir),
        "runner_owned_guard": True,
    }


def main() -> int:
    args = parse_args()
    load_env()
    ensure_required_env()
    env = RunnerEnv()
    backend = LinuxBackendClient(env)

    slot_contract = contract_slot_id(args.slot_id)
    slot_storage = normalize_slot_id(args.slot_id)
    job_file = _payload_file(env, args.job_id)
    trace_file = _trace_file(env, args.job_id)
    raw = {
        "job_id": int(args.job_id),
        "account_id": str(args.account_id),
        "runner_id": env.node_id,
        "slot_id": slot_contract,
        "trace_id": f"verification-probe-{args.job_id}",
        "payload": {
            "mode": "verify_account",
            "account_id": int(args.account_id),
            "runner_id": env.node_id,
            "slot_id": slot_contract,
        },
    }
    job_file.write_text(json.dumps(raw, ensure_ascii=False, indent=2), encoding="utf-8")
    trace_file.write_text("{}", encoding="utf-8")

    cmd = [sys.executable, "-c", _build_child_code(), str(job_file)]
    result: dict[str, Any]
    timed_out = False
    child_env = dict(os.environ)
    child_env["RUNNER_VERIFICATION_TRACE_FILE"] = str(trace_file)
    try:
        completed = subprocess.run(
            cmd,
            cwd=str(Path(__file__).resolve().parents[2]),
            env=child_env,
            capture_output=True,
            text=True,
            timeout=max(10, int(args.timeout)),
            check=False,
        )
        stdout = (completed.stdout or "").strip()
        if not stdout:
            result = {
                "verified": False,
                "reason": f"verification_subprocess_empty_exit_{completed.returncode}",
                "slot_id": slot_contract,
                "runner_id": env.node_id,
                "stderr": (completed.stderr or "").strip(),
            }
        else:
            result = json.loads(stdout)
    except subprocess.TimeoutExpired:
        timed_out = True
        result = {
            "verified": False,
            "reason": "verification_timeout",
            "slot_id": slot_contract,
            "runner_id": env.node_id,
        }

    try:
        trace_payload = json.loads(trace_file.read_text(encoding="utf-8"))
        if isinstance(trace_payload, dict) and trace_payload:
            result["trace"] = trace_payload
    except Exception:
        pass

    if timed_out and args.cleanup_terminal:
        result["killed_terminal"] = _kill_terminal(env, slot_storage)

    callback_payload = None
    callback_response = None
    if args.post_result:
        ok = bool(result.get("verified"))
        callback_payload = {
            "job_id": int(args.job_id),
            "ok": ok,
            "error_text": None if ok else str(result.get("reason") or "verification_failed"),
            "runner_id": str(result.get("runner_id") or env.node_id),
            "slot_id": str(result.get("slot_id") or slot_contract),
            "payload": {
                k: v
                for k, v in result.items()
                if k not in {"verified", "reason", "runner_id", "slot_id", "account_id", "login", "server", "broker", "password"}
            },
        }
        callback_payload["payload"].setdefault("source", "windows-runner-verification-probe")
        callback_payload["payload"].setdefault("probe_timeout_sec", int(args.timeout))
        callback_payload["payload"].setdefault("job_file", str(job_file))
        callback_payload["payload"].setdefault("trace_file", str(trace_file))
        callback_payload["payload"].setdefault("slot_storage_id", slot_storage)
        callback_response = backend.post_account_verification_result(callback_payload)

    print(
        json.dumps(
            {
                "request": raw,
                "result": result,
                "callback_payload": callback_payload,
                "callback_response": callback_response,
            },
            ensure_ascii=False,
            indent=2,
            default=str,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
