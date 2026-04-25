from __future__ import annotations

import argparse
import ctypes
import json
import subprocess
import sys
import time
import uuid
from ctypes import wintypes
from pathlib import Path
from typing import Any


CREATE_NEW_CONSOLE = 0x00000010
CREATE_UNICODE_ENVIRONMENT = 0x00000400
STARTF_USESHOWWINDOW = 0x00000001
SW_SHOWNORMAL = 1

TOKEN_ASSIGN_PRIMARY = 0x0001
TOKEN_DUPLICATE = 0x0002
TOKEN_IMPERSONATE = 0x0004
TOKEN_QUERY = 0x0008
TOKEN_ADJUST_DEFAULT = 0x0080
TOKEN_ADJUST_SESSIONID = 0x0100
TOKEN_FOR_CREATE_PROCESS = (
    TOKEN_ASSIGN_PRIMARY
    | TOKEN_DUPLICATE
    | TOKEN_IMPERSONATE
    | TOKEN_QUERY
    | TOKEN_ADJUST_DEFAULT
    | TOKEN_ADJUST_SESSIONID
)

SecurityImpersonation = 2
TokenPrimary = 1


class STARTUPINFO(ctypes.Structure):
    _fields_ = [
        ("cb", wintypes.DWORD),
        ("lpReserved", wintypes.LPWSTR),
        ("lpDesktop", wintypes.LPWSTR),
        ("lpTitle", wintypes.LPWSTR),
        ("dwX", wintypes.DWORD),
        ("dwY", wintypes.DWORD),
        ("dwXSize", wintypes.DWORD),
        ("dwYSize", wintypes.DWORD),
        ("dwXCountChars", wintypes.DWORD),
        ("dwYCountChars", wintypes.DWORD),
        ("dwFillAttribute", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("wShowWindow", wintypes.WORD),
        ("cbReserved2", wintypes.WORD),
        ("lpReserved2", ctypes.c_void_p),
        ("hStdInput", wintypes.HANDLE),
        ("hStdOutput", wintypes.HANDLE),
        ("hStdError", wintypes.HANDLE),
    ]


class PROCESS_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("hProcess", wintypes.HANDLE),
        ("hThread", wintypes.HANDLE),
        ("dwProcessId", wintypes.DWORD),
        ("dwThreadId", wintypes.DWORD),
    ]


kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
wtsapi32 = ctypes.WinDLL("wtsapi32", use_last_error=True)
userenv = ctypes.WinDLL("userenv", use_last_error=True)

wtsapi32.WTSQueryUserToken.argtypes = [wintypes.ULONG, ctypes.POINTER(wintypes.HANDLE)]
wtsapi32.WTSQueryUserToken.restype = wintypes.BOOL
advapi32.DuplicateTokenEx.restype = wintypes.BOOL
userenv.CreateEnvironmentBlock.restype = wintypes.BOOL
advapi32.CreateProcessAsUserW.restype = wintypes.BOOL


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[2]


def _read_json(path: Path) -> dict[str, Any]:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _last_error(prefix: str) -> OSError:
    code = ctypes.get_last_error()
    return OSError(code, f"{prefix}: {ctypes.FormatError(code).strip()}")


def _close(handle: wintypes.HANDLE | int | None) -> None:
    if handle:
        kernel32.CloseHandle(handle)


def _target_session_id() -> int:
    report = _read_json(_repo_root() / "logs" / "warm_pool_report.json")
    raw = report.get("target_session_id")
    if raw is None:
        policy = _read_json(_repo_root() / "logs" / "mt5_session_policy.json")
        raw = policy.get("target_session_id")
    value = int(raw or 0)
    if value <= 0:
        raise SystemExit(f"invalid_target_session_id:{value}")
    return value


def _launch_with_wts(session_id: int, command_line: str, cwd: Path) -> int:
    user_token = wintypes.HANDLE()
    primary_token = wintypes.HANDLE()
    env_block = ctypes.c_void_p()
    proc_info = PROCESS_INFORMATION()
    try:
        if not wtsapi32.WTSQueryUserToken(wintypes.ULONG(session_id), ctypes.byref(user_token)):
            raise _last_error("WTSQueryUserToken failed")
        if not advapi32.DuplicateTokenEx(
            user_token,
            TOKEN_FOR_CREATE_PROCESS,
            None,
            SecurityImpersonation,
            TokenPrimary,
            ctypes.byref(primary_token),
        ):
            raise _last_error("DuplicateTokenEx failed")
        if not userenv.CreateEnvironmentBlock(ctypes.byref(env_block), primary_token, False):
            raise _last_error("CreateEnvironmentBlock failed")
        startup = STARTUPINFO()
        startup.cb = ctypes.sizeof(STARTUPINFO)
        startup.lpDesktop = "winsta0\\default"
        startup.dwFlags = STARTF_USESHOWWINDOW
        startup.wShowWindow = SW_SHOWNORMAL
        mutable_cmd = ctypes.create_unicode_buffer(command_line)
        ok = advapi32.CreateProcessAsUserW(
            primary_token,
            None,
            mutable_cmd,
            None,
            None,
            False,
            CREATE_NEW_CONSOLE | CREATE_UNICODE_ENVIRONMENT,
            env_block,
            str(cwd),
            ctypes.byref(startup),
            ctypes.byref(proc_info),
        )
        if not ok:
            raise _last_error("CreateProcessAsUserW failed")
        return int(proc_info.dwProcessId)
    finally:
        if env_block:
            userenv.DestroyEnvironmentBlock(env_block)
        _close(proc_info.hThread)
        _close(proc_info.hProcess)
        _close(primary_token)
        _close(user_token)


def _launch_with_schtasks(command_line: str, task_name: str) -> None:
    create = [
        "schtasks",
        "/Create",
        "/TN",
        task_name,
        "/SC",
        "ONCE",
        "/ST",
        "23:59",
        "/TR",
        command_line,
        "/IT",
        "/F",
    ]
    subprocess.run(create, check=True, capture_output=True, text=True)
    subprocess.run(["schtasks", "/Run", "/TN", task_name], check=True, capture_output=True, text=True)


def _delete_task(task_name: str) -> None:
    subprocess.run(["schtasks", "/Delete", "/TN", task_name, "/F"], capture_output=True, text=True, check=False)


def _write_cmd_script(
    slot_id: str,
    timeout_sec: float,
    single_call_timeout_ms: int,
    out_path: Path,
    stdout_path: Path,
) -> Path:
    repo = _repo_root()
    script_path = repo / "runner" / "logs" / f"mt5_runtime_health_{slot_id.replace('-', '_')}_probe.cmd"
    script_path.parent.mkdir(parents=True, exist_ok=True)
    script_path.write_text(
        "\r\n".join(
            [
                "@echo off",
                f'cd /d "{repo}"',
                (
                    f'"{sys.executable}" -m runner.tools.mt5_runtime_health'
                    f" --slot-id {slot_id}"
                    " --probe"
                    f" --timeout-sec {float(timeout_sec)}"
                    f" --single-call-timeout-ms {int(single_call_timeout_ms)}"
                    f' --out "{out_path}"'
                    f' > "{stdout_path}" 2>&1'
                ),
            ]
        )
        + "\r\n",
        encoding="utf-8",
    )
    return script_path


def _wait_for_report(out_path: Path, stdout_path: Path, wait_sec: float) -> dict[str, Any]:
    deadline = time.monotonic() + max(1.0, float(wait_sec))
    while time.monotonic() < deadline:
        if out_path.is_file():
            return {"report_ready": True, "report_path": str(out_path), "stdout_path": str(stdout_path)}
        time.sleep(0.5)
    return {"report_ready": False, "report_path": str(out_path), "stdout_path": str(stdout_path)}


def main() -> int:
    parser = argparse.ArgumentParser(description="Launch one mt5_runtime_health probe in target interactive Session 2.")
    parser.add_argument("--slot-id", default="slot-03")
    parser.add_argument("--timeout-sec", type=float, default=15.0)
    parser.add_argument("--single-call-timeout-ms", type=int, default=5000)
    parser.add_argument("--wait-sec", type=float, default=45.0)
    parser.add_argument("--use-schtasks-fallback", action="store_true")
    parser.add_argument("--task-name", default="")
    args = parser.parse_args()

    repo = _repo_root()
    slot_file_id = str(args.slot_id).replace("-", "_")
    out_path = repo / "runner" / "logs" / f"mt5_runtime_health_{slot_file_id}_probe.json"
    stdout_path = repo / "runner" / "logs" / f"mt5_runtime_health_{slot_file_id}_probe.stdout.log"
    script_path = _write_cmd_script(str(args.slot_id), float(args.timeout_sec), int(args.single_call_timeout_ms), out_path, stdout_path)
    for path in (out_path, stdout_path):
        try:
            path.unlink()
        except OSError:
            pass

    session_id = _target_session_id()
    command_line = f'cmd.exe /c "{script_path}"'
    result: dict[str, Any] = {
        "ok": False,
        "slot_id": args.slot_id,
        "target_session_id": session_id,
        "report_path": str(out_path),
        "stdout_path": str(stdout_path),
        "script_path": str(script_path),
    }
    task_name = str(args.task_name or "").strip() or (r"\HethongSpiderRuntimeHealthOnce_" + uuid.uuid4().hex[:8])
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

    result.update(_wait_for_report(out_path, stdout_path, float(args.wait_sec)))
    if result.get("method") == "schtasks":
        _delete_task(task_name)
        result["task_deleted"] = True
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
