from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
import uuid
from pathlib import Path
from typing import Any

from runner.app.runner_live_status import _current_process_session_id, _policy_target_session_id, _session_is_allowed
from runner.app.shared.config import RunnerEnv, ensure_required_env, load_env


ALLOWED_ACTIONS = {"status", "parking_seed_canary", "attach_probe", "runtime_health_probe", "stop_bridge"}


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[2]


def _storage_dir(env: RunnerEnv) -> Path:
    return Path(env.storage_dir).resolve()


def _requests_dir(env: RunnerEnv) -> Path:
    path = _storage_dir(env) / "session2_operator_requests"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _responses_dir(env: RunnerEnv) -> Path:
    path = _storage_dir(env) / "session2_operator_responses"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _log_path(env: RunnerEnv) -> Path:
    return Path(env.logs_dir).resolve() / "session2_operator_bridge.log"


def _read_json(path: Path) -> dict[str, Any]:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    tmp.replace(path)


def _append_log(env: RunnerEnv, payload: dict[str, Any]) -> None:
    line = json.dumps(payload, ensure_ascii=False, default=str)
    path = _log_path(env)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(line + "\n")


def _redact(text: str) -> str:
    password = str(os.getenv("PARKING_PASSWORD") or "")
    if password:
        text = text.replace(password, "<redacted>")
    return text


def _target_session_id() -> int | None:
    return _policy_target_session_id([_repo_root() / "engineer" / "slots"])


def _parking_env_status() -> dict[str, Any]:
    return {
        "parking_enabled": os.getenv("PARKING_ENABLED", ""),
        "parking_login": os.getenv("PARKING_LOGIN", ""),
        "parking_server": os.getenv("PARKING_SERVER", ""),
        "parking_password": "<present>" if os.getenv("PARKING_PASSWORD") else "<missing>",
        "parking_is_sticky_owner": os.getenv("PARKING_IS_STICKY_OWNER", ""),
        "parking_allow_trading": os.getenv("PARKING_ALLOW_TRADING", ""),
        "parking_disable_algo": os.getenv("PARKING_DISABLE_ALGO", ""),
    }


def _base_status(env: RunnerEnv) -> dict[str, Any]:
    current_session_id = _current_process_session_id()
    target_session_id = _target_session_id()
    warm_pool = _read_json(_repo_root() / "logs" / "warm_pool_report.json")
    return {
        "ok": True,
        "bridge_pid": os.getpid(),
        "current_session_id": current_session_id,
        "target_session_id": target_session_id,
        "session_allowed": _session_is_allowed(current_session_id, target_session_id),
        "requests_dir": str(_requests_dir(env)),
        "responses_dir": str(_responses_dir(env)),
        "parking_env": _parking_env_status(),
        "warm_guard_pause_present": (_repo_root() / "logs" / "warm_guard.pause").is_file(),
        "warm_pool": {
            "running_slots": warm_pool.get("running_slots"),
            "missing_slots": warm_pool.get("missing_slots"),
            "target_session_id": warm_pool.get("target_session_id"),
            "out_of_policy_count": len(warm_pool.get("out_of_policy_terminals") or []),
        },
    }


def _run_command(cmd: list[str], *, timeout_sec: float, env: dict[str, str] | None = None) -> dict[str, Any]:
    started = time.monotonic()
    try:
        completed = subprocess.run(
            cmd,
            cwd=str(_repo_root()),
            capture_output=True,
            text=True,
            timeout=max(1.0, float(timeout_sec)),
            check=False,
            env=env or os.environ.copy(),
        )
        return {
            "ok": int(completed.returncode) == 0,
            "exit_code": int(completed.returncode),
            "elapsed_ms": int((time.monotonic() - started) * 1000),
            "stdout": _redact(str(completed.stdout or "")),
            "stderr": _redact(str(completed.stderr or "")),
        }
    except subprocess.TimeoutExpired as exc:
        return {
            "ok": False,
            "exit_code": None,
            "elapsed_ms": int((time.monotonic() - started) * 1000),
            "timeout_sec": float(timeout_sec),
            "stdout": _redact(str(exc.stdout or "")),
            "stderr": _redact(str(exc.stderr or "")),
            "error": "operator_subprocess_timeout",
        }


def _handle_parking_seed_canary(request: dict[str, Any]) -> dict[str, Any]:
    if not (_repo_root() / "logs" / "warm_guard.pause").is_file():
        return {"ok": False, "error": "warm_guard_pause_missing"}
    password = str(os.getenv("PARKING_PASSWORD") or "")
    if not password:
        return {"ok": False, "error": "parking_password_missing_in_bridge_process"}
    script = _repo_root() / "runner" / "tools" / "run_parking_seed_canary.ps1"
    cmd = [
        "powershell.exe",
        "-NoProfile",
        "-ExecutionPolicy",
        "Bypass",
        "-File",
        str(script),
        "-UseExistingEnvOnly",
    ]
    if bool(request.get("all_eligible", True)):
        cmd.append("-AllEligibleSlots")
    else:
        slot_ids = request.get("slot_ids") or []
        if isinstance(slot_ids, str):
            slot_ids = [slot_ids]
        if slot_ids:
            cmd.append("-SlotIds")
            cmd.extend(str(item) for item in slot_ids)
    if bool(request.get("relaunch_slot", True)):
        cmd.append("-RelaunchSlot")
    if bool(request.get("continue_on_failure", False)):
        cmd.append("-ContinueOnFailure")
    timeout_sec = float(request.get("timeout_sec") or 900.0)
    env = os.environ.copy()
    env.update(
        {
            "PARKING_ENABLED": "true",
            "PARKING_LOGIN": "415572012",
            "PARKING_SERVER": "Exness-MT5Trial14",
            "PARKING_IS_STICKY_OWNER": "false",
            "PARKING_ALLOW_TRADING": "false",
            "PARKING_DISABLE_ALGO": "true",
            "PARKING_PASSWORD": password,
        }
    )
    result = _run_command(cmd, timeout_sec=timeout_sec, env=env)
    result["command"] = [part if part != password else "<redacted>" for part in cmd]
    return result


def _handle_attach_probe(request: dict[str, Any]) -> dict[str, Any]:
    slot_id = str(request.get("slot_id") or "slot-03").strip()
    timeout_sec = float(request.get("timeout_sec") or 15.0)
    single_ms = int(request.get("single_call_timeout_ms") or 5000)
    cmd = [
        sys.executable,
        "-m",
        "runner.tools.mt5_attach_probe",
        "--slot-id",
        slot_id,
        "--timeout-sec",
        str(timeout_sec),
        "--single-call-timeout-ms",
        str(single_ms),
    ]
    result = _run_command(cmd, timeout_sec=timeout_sec + 5.0)
    result["command"] = cmd
    return result


def _handle_runtime_health_probe(request: dict[str, Any]) -> dict[str, Any]:
    slot_id = str(request.get("slot_id") or "slot-03").strip()
    timeout_sec = float(request.get("timeout_sec") or 15.0)
    single_ms = int(request.get("single_call_timeout_ms") or 5000)
    out_path = _repo_root() / "runner" / "logs" / f"mt5_runtime_health_{slot_id.replace('-', '_')}_probe.json"
    cmd = [
        sys.executable,
        "-m",
        "runner.tools.mt5_runtime_health",
        "--slot-id",
        slot_id,
        "--probe",
        "--timeout-sec",
        str(timeout_sec),
        "--single-call-timeout-ms",
        str(single_ms),
        "--out",
        str(out_path),
    ]
    result = _run_command(cmd, timeout_sec=timeout_sec + 10.0)
    result["command"] = cmd
    result["report_path"] = str(out_path)
    return result


def _handle_request(env: RunnerEnv, request: dict[str, Any]) -> tuple[dict[str, Any], bool]:
    action = str(request.get("action") or "").strip()
    request_id = str(request.get("request_id") or "").strip() or uuid.uuid4().hex
    base = {
        "request_id": request_id,
        "action": action,
        "processed_at": time.time(),
        "bridge_pid": os.getpid(),
        "current_session_id": _current_process_session_id(),
        "target_session_id": _target_session_id(),
    }
    if action not in ALLOWED_ACTIONS:
        return {**base, "ok": False, "error": "action_not_allowed"}, False
    if action == "status":
        return {**base, **_base_status(env)}, False
    if action == "stop_bridge":
        return {**base, "ok": True, "stopping": True}, True
    if action == "parking_seed_canary":
        return {**base, **_handle_parking_seed_canary(request)}, False
    if action == "attach_probe":
        return {**base, **_handle_attach_probe(request)}, False
    if action == "runtime_health_probe":
        return {**base, **_handle_runtime_health_probe(request)}, False
    return {**base, "ok": False, "error": "unhandled_action"}, False


def _claim_request(path: Path) -> Path | None:
    claimed = path.with_suffix(path.suffix + ".processing")
    try:
        path.replace(claimed)
        return claimed
    except OSError:
        return None


def _run_loop(env: RunnerEnv, *, poll_sec: float) -> int:
    requests = _requests_dir(env)
    responses = _responses_dir(env)
    status_path = Path(env.logs_dir).resolve() / "session2_operator_bridge_status.json"
    _write_json(status_path, _base_status(env))
    _append_log(env, {"event": "bridge_started", **_base_status(env)})
    stopping = False
    while not stopping:
        for path in sorted(requests.glob("*.json")):
            claimed = _claim_request(path)
            if claimed is None:
                continue
            request = _read_json(claimed)
            request_id = str(request.get("request_id") or claimed.stem.replace(".json", "")).strip() or uuid.uuid4().hex
            _append_log(env, {"event": "request_started", "request_id": request_id, "action": request.get("action")})
            try:
                response, stopping = _handle_request(env, {**request, "request_id": request_id})
            except Exception as exc:
                response = {
                    "request_id": request_id,
                    "action": request.get("action"),
                    "ok": False,
                    "error": f"{type(exc).__name__}:{exc}",
                    "processed_at": time.time(),
                }
            _write_json(responses / f"{request_id}.json", response)
            _append_log(
                env,
                {
                    "event": "request_completed",
                    "request_id": request_id,
                    "action": request.get("action"),
                    "ok": bool(response.get("ok")),
                    "error": response.get("error", ""),
                },
            )
            try:
                claimed.unlink()
            except OSError:
                pass
            if stopping:
                break
        _write_json(status_path, _base_status(env))
        if stopping:
            break
        time.sleep(max(0.2, float(poll_sec)))
    _append_log(env, {"event": "bridge_stopped", "bridge_pid": os.getpid(), "stopped_at": time.time()})
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Session 2 allowlisted operator bridge for MT5 runner maintenance.")
    parser.add_argument("--poll-sec", type=float, default=1.0)
    args = parser.parse_args()
    load_env()
    ensure_required_env()
    env = RunnerEnv()
    current_session_id = _current_process_session_id()
    target_session_id = _target_session_id()
    if current_session_id is None or int(current_session_id or 0) <= 0:
        raise SystemExit("session2_operator_bridge_requires_interactive_session")
    if target_session_id is not None and not _session_is_allowed(current_session_id, target_session_id):
        raise SystemExit(f"session2_operator_bridge_session_mismatch current={current_session_id} target={target_session_id}")
    if not os.getenv("PARKING_PASSWORD"):
        raise SystemExit("session2_operator_bridge_requires_process_env_PARKING_PASSWORD")
    return _run_loop(env, poll_sec=float(args.poll_sec))


if __name__ == "__main__":
    raise SystemExit(main())
