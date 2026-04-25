from __future__ import annotations

import argparse
import json
import uuid
from pathlib import Path

from runner.tools.launch_runtime_health_probe_session import (
    _delete_task,
    _launch_with_schtasks,
    _launch_with_wts,
    _repo_root,
    _target_session_id,
)


def _write_cmd_script(slot_id: str, timeout_sec: float, single_call_timeout_ms: int, out_json: Path, out_csv: Path, stdout_path: Path) -> Path:
    repo = _repo_root()
    script_path = repo / "runner" / "logs" / f"account_credential_matrix_{slot_id.replace('-', '_')}.cmd"
    script_path.parent.mkdir(parents=True, exist_ok=True)
    script_path.write_text(
        "\r\n".join(
            [
                "@echo off",
                f'cd /d "{repo}"',
                (
                    f'"{Path(__import__("sys").executable)}" -m runner.tools.account_credential_matrix'
                    f" --slot-id {slot_id}"
                    f" --timeout-sec {float(timeout_sec)}"
                    f" --single-call-timeout-ms {int(single_call_timeout_ms)}"
                    f' --out-json "{out_json}"'
                    f' --out-csv "{out_csv}"'
                    f' > "{stdout_path}" 2>&1'
                ),
            ]
        )
        + "\r\n",
        encoding="utf-8",
    )
    return script_path


def _wait_for_report(out_json: Path, out_csv: Path, stdout_path: Path, wait_sec: float) -> dict[str, object]:
    import time

    deadline = time.monotonic() + max(1.0, float(wait_sec))
    while time.monotonic() < deadline:
        if out_json.is_file() and out_csv.is_file():
            return {
                "report_ready": True,
                "report_json": str(out_json),
                "report_csv": str(out_csv),
                "stdout_path": str(stdout_path),
            }
        time.sleep(0.5)
    return {
        "report_ready": False,
        "report_json": str(out_json),
        "report_csv": str(out_csv),
        "stdout_path": str(stdout_path),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Launch account credential matrix inside target interactive Session 2.")
    parser.add_argument("--slot-id", default="slot-01")
    parser.add_argument("--timeout-sec", type=float, default=15.0)
    parser.add_argument("--single-call-timeout-ms", type=int, default=5000)
    parser.add_argument("--wait-sec", type=float, default=240.0)
    parser.add_argument("--use-schtasks-fallback", action="store_true")
    parser.add_argument("--task-name", default="")
    args = parser.parse_args()

    repo = _repo_root()
    stamp = __import__("time").strftime("%Y%m%d_%H%M%S")
    out_json = repo / "runner" / "logs" / f"account_credential_matrix_{stamp}.json"
    out_csv = repo / "runner" / "logs" / f"account_credential_matrix_{stamp}.csv"
    stdout_path = repo / "runner" / "logs" / f"account_credential_matrix_{stamp}.stdout.log"
    script_path = _write_cmd_script(str(args.slot_id), float(args.timeout_sec), int(args.single_call_timeout_ms), out_json, out_csv, stdout_path)
    for path in (out_json, out_csv, stdout_path):
        try:
            path.unlink()
        except OSError:
            pass

    session_id = _target_session_id()
    command_line = f'cmd.exe /c "{script_path}"'
    result: dict[str, object] = {
        "ok": False,
        "slot_id": args.slot_id,
        "target_session_id": session_id,
        "report_json": str(out_json),
        "report_csv": str(out_csv),
        "stdout_path": str(stdout_path),
        "script_path": str(script_path),
    }
    task_name = str(args.task_name or "").strip() or (r"\HethongSpiderCredentialMatrixOnce_" + uuid.uuid4().hex[:8])
    try:
        pid = _launch_with_wts(session_id, command_line, repo)
        result.update({"ok": True, "method": "WTSQueryUserToken/CreateProcessAsUserW", "pid": pid})
    except Exception as exc:
        result.update({"method": "WTSQueryUserToken/CreateProcessAsUserW", "error": str(exc)})
        if not args.use_schtasks_fallback:
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 1
        try:
            _launch_with_schtasks(command_line, task_name)
            result.update({"ok": True, "method": "schtasks", "task_name": task_name, "error": ""})
        except Exception as task_exc:
            result.update({"ok": False, "method": "schtasks", "task_name": task_name, "error": str(task_exc)})
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 1

    result.update(_wait_for_report(out_json, out_csv, stdout_path, float(args.wait_sec)))
    if result.get("method") == "schtasks":
        _delete_task(task_name)
        result["task_deleted"] = True
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
