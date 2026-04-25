from __future__ import annotations

import argparse
import ctypes
import json
import subprocess
import sys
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

advapi32.DuplicateTokenEx.argtypes = [
    wintypes.HANDLE,
    wintypes.DWORD,
    ctypes.c_void_p,
    wintypes.DWORD,
    wintypes.DWORD,
    ctypes.POINTER(wintypes.HANDLE),
]
advapi32.DuplicateTokenEx.restype = wintypes.BOOL

userenv.CreateEnvironmentBlock.argtypes = [ctypes.POINTER(ctypes.c_void_p), wintypes.HANDLE, wintypes.BOOL]
userenv.CreateEnvironmentBlock.restype = wintypes.BOOL
userenv.DestroyEnvironmentBlock.argtypes = [ctypes.c_void_p]
userenv.DestroyEnvironmentBlock.restype = wintypes.BOOL

advapi32.CreateProcessAsUserW.argtypes = [
    wintypes.HANDLE,
    wintypes.LPCWSTR,
    wintypes.LPWSTR,
    ctypes.c_void_p,
    ctypes.c_void_p,
    wintypes.BOOL,
    wintypes.DWORD,
    ctypes.c_void_p,
    wintypes.LPCWSTR,
    ctypes.POINTER(STARTUPINFO),
    ctypes.POINTER(PROCESS_INFORMATION),
]
advapi32.CreateProcessAsUserW.restype = wintypes.BOOL


def _last_error(prefix: str) -> OSError:
    code = ctypes.get_last_error()
    return OSError(code, f"{prefix}: {ctypes.FormatError(code).strip()}")


def _close(handle: wintypes.HANDLE | int | None) -> None:
    if handle:
        kernel32.CloseHandle(handle)


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[2]


def _read_json(path: Path) -> dict[str, Any]:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _target_session_id() -> int:
    report = _read_json(_repo_root() / "logs" / "warm_pool_report.json")
    raw = report.get("target_session_id")
    if raw is None:
        policy = _read_json(_repo_root() / "logs" / "mt5_session_policy.json")
        raw = policy.get("target_session_id")
    try:
        value = int(raw)
    except Exception as exc:
        raise SystemExit(f"cannot_resolve_target_session_id:{exc}") from exc
    if value <= 0:
        raise SystemExit(f"invalid_target_session_id:{value}")
    return value


def _current_session_id() -> int:
    return int(kernel32.ProcessIdToSessionId(kernel32.GetCurrentProcessId(), ctypes.byref(wintypes.DWORD())) or 0)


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
    run = ["schtasks", "/Run", "/TN", task_name]
    subprocess.run(create, check=True)
    subprocess.run(run, check=True)


def main() -> int:
    parser = argparse.ArgumentParser(description="Open the parking seed wrapper in the interactive MT5 session.")
    parser.add_argument("--all-eligible", action="store_true", default=True)
    parser.add_argument("--relaunch-slot", action="store_true", default=True)
    parser.add_argument("--continue-on-failure", action="store_true")
    parser.add_argument("--use-schtasks-fallback", action="store_true")
    parser.add_argument("--task-name", default="")
    args = parser.parse_args()

    repo = _repo_root()
    script = repo / "runner" / "tools" / "run_parking_seed_canary.ps1"
    if not script.is_file():
        raise SystemExit(f"missing_wrapper:{script}")
    session_id = _target_session_id()
    ps_args = [
        "powershell.exe",
        "-NoExit",
        "-ExecutionPolicy",
        "Bypass",
        "-File",
        f'"{script}"',
    ]
    if args.all_eligible:
        ps_args.append("-AllEligibleSlots")
    if args.relaunch_slot:
        ps_args.append("-RelaunchSlot")
    if args.continue_on_failure:
        ps_args.append("-ContinueOnFailure")
    command_line = " ".join(ps_args)
    try:
        pid = _launch_with_wts(session_id, command_line, repo)
        print(json.dumps({"ok": True, "method": "WTSQueryUserToken/CreateProcessAsUserW", "session_id": session_id, "pid": pid}))
        return 0
    except Exception as exc:
        if not args.use_schtasks_fallback:
            print(json.dumps({"ok": False, "method": "WTSQueryUserToken/CreateProcessAsUserW", "session_id": session_id, "error": str(exc)}))
            return 1
        task_name = str(args.task_name or "").strip() or (r"\HethongSpiderParkingSeedOnce_" + uuid.uuid4().hex[:8])
        _launch_with_schtasks(command_line, task_name)
        print(json.dumps({"ok": True, "method": "schtasks", "session_id": session_id, "task_name": task_name}))
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
