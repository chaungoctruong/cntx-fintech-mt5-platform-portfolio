from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

_repo_root = Path(__file__).resolve().parents[2]
if str(_repo_root) not in sys.path:
    sys.path.insert(0, str(_repo_root))

from runner.app.shared.config import RunnerEnv, ensure_required_env, load_env
from runner.models.slot_runtime import SlotRuntimeRecord, SlotState
from runner.mt5_side_bridge import MT5SideBridgeClient
from runner.slot_manager.state_store import SlotStateStore


def _store_for(env: RunnerEnv) -> SlotStateStore:
    return SlotStateStore(env.storage_dir / "slot_registry", env.node_id, os.getenv("RUNNER_PROFILE_CLASS", "normal"))


def _mark_bridge_ready(
    *,
    env: RunnerEnv,
    slot_id: str,
    slot_dir: Path,
    expected_login: str,
    expected_server: str,
    evidence: dict,
) -> None:
    store = _store_for(env)
    terminal_path = str((slot_dir / "terminal64.exe").resolve())
    record = store.load(slot_id) or SlotRuntimeRecord(
        slot_id=slot_id,
        runner_id=env.node_id,
        runner_profile=os.getenv("RUNNER_PROFILE_CLASS", "normal"),
        state=SlotState.WARM_IDLE,
        terminal_path=terminal_path,
    )
    now = time.time()
    record.state = SlotState.WARM_IDLE
    record.terminal_path = terminal_path
    record.metadata.update(
        {
            "runtime_adapter": "mt5_side_bridge",
            "bridge_ready": True,
            "bridge_type": "mt5_ea_file_queue",
            "bridge_ready_at": now,
            "last_bridge_healthcheck_at": now,
            "bridge_heartbeat_at": now - float(evidence.get("heartbeat_age_sec") or 0.0),
            "bridge_account_login_match": True,
            "bridge_server": str(expected_server or "").strip(),
            "bridge_account_login_masked": _mask_login(expected_login),
            "ipc_ready": bool(record.metadata.get("ipc_ready", False)),
        }
    )
    store.save(record)
    manifest_path = slot_dir / "slot_manifest.json"
    manifest = {}
    if manifest_path.is_file():
        try:
            loaded = json.loads(manifest_path.read_text(encoding="utf-8-sig"))
            if isinstance(loaded, dict):
                manifest = loaded
        except Exception:
            manifest = {}
    manifest.update(
        {
            "slot_id": slot_id,
            "runtime_adapter": "mt5_side_bridge",
            "bridge_ready": True,
            "bridge_type": "mt5_ea_file_queue",
            "bridge_ready_at": now,
            "bridge_account_login_match": True,
            "bridge_server": str(expected_server or "").strip(),
            "contains_plaintext_secret": False,
        }
    )
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")


def _mask_login(login: str) -> str:
    text = str(login or "").strip()
    if len(text) <= 4:
        return "***"
    return text[:2] + "***" + text[-2:]


def main() -> int:
    parser = argparse.ArgumentParser(description="Check CNTx MT5-side bridge readiness for one slot.")
    parser.add_argument("--slot-id", required=True)
    parser.add_argument("--slot-dir", required=True)
    parser.add_argument("--expected-login", required=True)
    parser.add_argument("--expected-server", required=True)
    parser.add_argument("--timeout-sec", type=float, default=10.0)
    parser.add_argument("--heartbeat-max-age-sec", type=float, default=15.0)
    parser.add_argument("--mark-registry", action="store_true")
    args = parser.parse_args()

    load_env()
    ensure_required_env()
    env = RunnerEnv()
    slot_dir = Path(args.slot_dir).resolve()
    client = MT5SideBridgeClient(slot_dir, timeout_sec=args.timeout_sec)
    ok, reason, evidence = client.check_ready(
        slot_id=args.slot_id,
        expected_login=args.expected_login,
        expected_server=args.expected_server,
        heartbeat_max_age_sec=args.heartbeat_max_age_sec,
        timeout_sec=args.timeout_sec,
    )
    if ok and args.mark_registry:
        _mark_bridge_ready(
            env=env,
            slot_id=args.slot_id,
            slot_dir=slot_dir,
            expected_login=args.expected_login,
            expected_server=args.expected_server,
            evidence=evidence,
        )
    print(
        json.dumps(
            {
                "slot_id": args.slot_id,
                "bridge_ready": ok,
                "reason": reason,
                "expected_login": _mask_login(args.expected_login),
                "expected_server": args.expected_server,
                "marked_registry": bool(ok and args.mark_registry),
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0 if ok else 2


if __name__ == "__main__":
    raise SystemExit(main())
