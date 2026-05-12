param(
    [ValidateSet("Audit", "Probe", "ApiOwned")]
    [string]$Mode = "Audit",
    [string]$SlotId = "slot_01",
    [int]$ProfileId = 9,
    [int]$IpcTimeoutSec = 45,
    [string]$OutFile = "",
    [switch]$KeepTerminal
)

$ErrorActionPreference = "Stop"
$Repo = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$SlotDir = Join-Path $Repo "engineer\slots\$SlotId"
$TerminalPath = Join-Path $SlotDir "terminal64.exe"
$ActiveJobPath = Join-Path $Repo "runner\app\storage\active_jobs\$ProfileId.json"

function Mask-Login([string]$value) {
    if ($value -match '^(\d{2})\d+(\d{2})$') { return "$($Matches[1])***$($Matches[2])" }
    return $value
}

function Safe-Cmd([string]$cmd) {
    $cmd = $cmd -replace '/password:[^\s"]+', '/password:<redacted>'
    $cmd = $cmd -replace '/login:\d+', '/login:52***64'
    return $cmd
}

function Owner-Score([string]$cmd) {
    $score = 0
    if ($cmd -match '/portable') { $score += 1 }
    if ($cmd -match '/config:') { $score += 2 }
    if ($cmd -match '/login:') { $score += 4 }
    if ($cmd -match '/password:') { $score += 4 }
    if ($cmd -match '/server:') { $score += 4 }
    if ($cmd -match '/nobanner') { $score += 1 }
    return $score
}

function Decode-Origin([string]$path) {
    try {
        $bytes = [IO.File]::ReadAllBytes($path)
        foreach ($enc in @([Text.Encoding]::Unicode, [Text.Encoding]::UTF8, [Text.Encoding]::Default)) {
            try {
                $text = $enc.GetString($bytes).Trim([char]0, [char]65279, "`r", "`n", " ")
                if ($text) { return $text }
            } catch {}
        }
    } catch {}
    return ""
}

function Get-Terminals {
    Get-CimInstance Win32_Process -Filter "name='terminal64.exe'" -ErrorAction SilentlyContinue |
        ForEach-Object {
            $cmd = [string]$_.CommandLine
            [pscustomobject]@{
                process_id = $_.ProcessId
                session_id = $_.SessionId
                path = $_.ExecutablePath
                is_target_slot = ([string]$_.ExecutablePath).Equals($TerminalPath, [StringComparison]::OrdinalIgnoreCase)
                owner_score = Owner-Score $cmd
                command_line = Safe-Cmd $cmd
            }
        }
}

function Get-SlotAppDataHashes {
    $root = Join-Path $env:APPDATA "MetaQuotes\Terminal"
    if (!(Test-Path $root)) { return @() }
    Get-ChildItem $root -Directory -ErrorAction SilentlyContinue | ForEach-Object {
        $origin = Join-Path $_.FullName "origin.txt"
        if (!(Test-Path $origin)) { return }
        $text = Decode-Origin $origin
        if ($text -and $text.Replace("/", "\").Equals($SlotDir.Replace("/", "\"), [StringComparison]::OrdinalIgnoreCase)) {
            [pscustomobject]@{
                hash = $_.Name
                origin = $text
                modified = $_.LastWriteTime.ToString("s")
                has_logs = Test-Path (Join-Path $_.FullName "logs")
                has_config = Test-Path (Join-Path $_.FullName "config")
            }
        }
    }
}

function Get-AuditObject {
    $active = $null
    if (Test-Path $ActiveJobPath) {
        try {
            $job = Get-Content $ActiveJobPath -Raw | ConvertFrom-Json
            $active = [pscustomobject]@{
                deployment_id = $job.deployment_id
                slot_id = $job.slot_id
                runtime_state = $job.runtime_state
                interactive_worker_pid = $job.interactive_worker_pid
                runtime_worker_pid = $job.runtime_worker_pid
                last_failure_reason = $job.last_failure_reason
            }
        } catch {
            $active = "unreadable"
        }
    }

    $terms = @(Get-Terminals)
    [pscustomobject]@{
        mode = "Audit"
        timestamp = (Get-Date).ToString("s")
        slot_id = $SlotId
        slot_dir = $SlotDir
        active_job = $active
        terminal_count = $terms.Count
        terminals = $terms
        appdata_hashes = @(Get-SlotAppDataHashes)
    }
}

function Resolve-ProbePython {
    foreach ($candidate in @(
        $env:RUNNER_MT5_WORKER_PYTHON,
        $env:RUNNER_WORKER_PYTHON,
        $env:RUNNER_NODE_PYTHON,
        "C:\Python312\python.exe",
        (Join-Path $Repo ".venv\Scripts\python.exe")
    )) {
        if ($candidate -and (Test-Path $candidate)) {
            return (Resolve-Path $candidate).Path
        }
    }
    throw "No usable Python interpreter found for MT5 probe"
}

function Invoke-Probe {
    if (Test-Path $ActiveJobPath) {
        throw "Refusing probe while active job exists: $ActiveJobPath"
    }
    if (!(Test-Path $TerminalPath)) {
        throw "terminal64.exe missing: $TerminalPath"
    }

    $py = Resolve-ProbePython
    $probe = @'
import configparser
import json
import logging
import os
import sys
import time
from pathlib import Path

repo = Path(os.environ["CNTX_PROBE_REPO"]).resolve()
slot_dir = Path(os.environ["CNTX_PROBE_SLOT_DIR"]).resolve()
terminal_path = Path(os.environ["CNTX_PROBE_TERMINAL"]).resolve()
timeout_sec = float(os.environ.get("CNTX_PROBE_TIMEOUT_SEC", "45"))
keep_terminal = os.environ.get("CNTX_PROBE_KEEP_TERMINAL", "0") == "1"

sys.path.insert(0, str(repo))

from runner.app.worker.mt5_surgeon import (  # noqa: E402
    cleanup_mt5_runtime_state,
    cleanup_stale_mt5_ipc_artifacts,
    kill_existing_terminal,
    purge_appdata_hashes_for_slot,
    wait_for_slot_processes_stopped,
)
from runner.app.worker.bot_runner.mt5_core import (  # noqa: E402
    _latest_terminal_log_cursor,
    _spawn_mt5_subprocess,
    _wait_for_terminal_log_ready,
    check_mt5_ipc_health,
)


def read_text(path: Path) -> str:
    data = path.read_bytes()
    for enc in ("utf-16le", "utf-8-sig", "utf-8"):
        try:
            return data.decode(enc, errors="ignore")
        except Exception:
            pass
    return data.decode(errors="ignore")


def ini_value(text: str, key: str) -> str:
    wanted = key.lower()
    for line in text.splitlines():
        if "=" not in line:
            continue
        left, right = line.split("=", 1)
        if left.strip().lower() == wanted:
            return right.strip()
    return ""


def mask_login(value: object) -> str:
    text = str(value or "")
    if len(text) >= 4 and text.isdigit():
        return text[:2] + "***" + text[-2:]
    return text


class ProbeLogger:
    def __init__(self):
        self.events = []
        self._logger = logging.getLogger("mt5_slot_lifecycle_probe")
        self._logger.setLevel(logging.INFO)

    def _add(self, level, msg, *args):
        try:
            text = str(msg) % args if args else str(msg)
        except Exception:
            text = str(msg)
        text = text.replace(str(password), "<redacted>") if "password" in globals() else text
        text = text.replace(str(login), mask_login(login)) if "login" in globals() else text
        self.events.append({"level": level, "message": text})

    def info(self, msg, *args, **kwargs): self._add("INFO", msg, *args)
    def warning(self, msg, *args, **kwargs): self._add("WARNING", msg, *args)
    def error(self, msg, *args, **kwargs): self._add("ERROR", msg, *args)
    def debug(self, msg, *args, **kwargs): self._add("DEBUG", msg, *args)
    def exception(self, msg, *args, **kwargs): self._add("ERROR", msg, *args)


config_path = slot_dir / "Config" / "config.ini"
if not config_path.exists():
    config_path = slot_dir / "config" / "config.ini"
text = read_text(config_path)
login = ini_value(text, "Login")
password = ini_value(text, "Password")
server = ini_value(text, "Server")
if not login or not password or not server:
    raise RuntimeError("slot config is missing Login/Password/Server")

log = ProbeLogger()
result = {
    "mode": "Probe",
    "slot_dir": str(slot_dir),
    "terminal_path": str(terminal_path),
    "login_masked": mask_login(login),
    "server": server,
    "started_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
}

try:
    kill_existing_terminal(slot_dir)
    result["processes_stopped_before"] = wait_for_slot_processes_stopped(slot_dir, timeout_sec=8)
    result["appdata_purged_before"] = len(purge_appdata_hashes_for_slot(slot_dir))
    result["runtime_removed_before"] = len(cleanup_mt5_runtime_state(slot_dir))
    result["stale_removed_before"] = len(cleanup_stale_mt5_ipc_artifacts(slot_dir))

    spawned = _spawn_mt5_subprocess(
        str(terminal_path),
        str(slot_dir),
        str(config_path),
        log,
        login=login,
        password=password,
        server=server,
    )
    result["spawned"] = bool(spawned)
    result["appdata_hashes_after_spawn"] = len(list((Path(os.environ.get("APPDATA", "")) / "MetaQuotes" / "Terminal").glob("*"))) if os.environ.get("APPDATA") else None

    log_ready = _wait_for_terminal_log_ready(
        str(slot_dir),
        log,
        login=login,
        server=server,
        cursor=_latest_terminal_log_cursor(str(slot_dir)),
    )
    result["terminal_log_ready"] = bool(log_ready)
    # The production runner uses a subprocess guard, but this diagnostic itself is
    # generated as a temporary script. Windows multiprocessing spawn would re-run
    # that temp __main__ without a guard and can exit with code 1 before testing
    # MT5 at all. Use this disposable probe process for the actual IPC call.
    os.environ["MT5_IPC_HEALTH_SUBPROCESS"] = "0"
    ipc = check_mt5_ipc_health(
        terminal_path=str(terminal_path),
        login=login,
        password=password,
        server=server,
        timeout_sec=timeout_sec,
        max_retries=0,
        log=log,
    )
    result["ipc"] = ipc.to_dict()
finally:
    if not keep_terminal:
        kill_existing_terminal(slot_dir)
        result["processes_stopped_after"] = wait_for_slot_processes_stopped(slot_dir, timeout_sec=8)
        result["appdata_purged_after"] = len(purge_appdata_hashes_for_slot(slot_dir))
    result["events"] = log.events[-80:]

print(json.dumps(result, ensure_ascii=False, indent=2))
'@

    $tmp = Join-Path $env:TEMP ("mt5_slot_lifecycle_probe_{0}.py" -f ([guid]::NewGuid().ToString("N")))
    Set-Content -LiteralPath $tmp -Value $probe -Encoding UTF8
    try {
        $env:CNTX_PROBE_REPO = $Repo
        $env:CNTX_PROBE_SLOT_DIR = $SlotDir
        $env:CNTX_PROBE_TERMINAL = $TerminalPath
        $env:CNTX_PROBE_TIMEOUT_SEC = [string]$IpcTimeoutSec
        $env:CNTX_PROBE_KEEP_TERMINAL = $(if ($KeepTerminal) { "1" } else { "0" })
        & $py $tmp
    } finally {
        Remove-Item -LiteralPath $tmp -Force -ErrorAction SilentlyContinue
    }
}

function Invoke-ApiOwnedProbe {
    if (Test-Path $ActiveJobPath) {
        throw "Refusing probe while active job exists: $ActiveJobPath"
    }
    if (!(Test-Path $TerminalPath)) {
        throw "terminal64.exe missing: $TerminalPath"
    }

    $py = Resolve-ProbePython
    $probe = @'
import json
import os
import sys
import time
from pathlib import Path

repo = Path(os.environ["CNTX_PROBE_REPO"]).resolve()
slot_dir = Path(os.environ["CNTX_PROBE_SLOT_DIR"]).resolve()
terminal_path = Path(os.environ["CNTX_PROBE_TERMINAL"]).resolve()
timeout_sec = float(os.environ.get("CNTX_PROBE_TIMEOUT_SEC", "60"))
keep_terminal = os.environ.get("CNTX_PROBE_KEEP_TERMINAL", "0") == "1"

sys.path.insert(0, str(repo))

from runner.app.worker.mt5_surgeon import (  # noqa: E402
    cleanup_mt5_runtime_state,
    cleanup_stale_mt5_ipc_artifacts,
    kill_existing_terminal,
    purge_appdata_hashes_for_slot,
    wait_for_slot_processes_stopped,
)
from runner.app.worker.bot_runner._deps import mt5  # noqa: E402


def read_text(path: Path) -> str:
    data = path.read_bytes()
    for enc in ("utf-16le", "utf-8-sig", "utf-8"):
        try:
            return data.decode(enc, errors="ignore")
        except Exception:
            pass
    return data.decode(errors="ignore")


def ini_value(text: str, key: str) -> str:
    wanted = key.lower()
    for line in text.splitlines():
        if "=" not in line:
            continue
        left, right = line.split("=", 1)
        if left.strip().lower() == wanted:
            return right.strip()
    return ""


def mask_login(value: object) -> str:
    text = str(value or "")
    if len(text) >= 4 and text.isdigit():
        return text[:2] + "***" + text[-2:]
    return text


config_path = slot_dir / "Config" / "config.ini"
if not config_path.exists():
    config_path = slot_dir / "config" / "config.ini"
text = read_text(config_path)
login = ini_value(text, "Login")
password = ini_value(text, "Password")
server = ini_value(text, "Server")
if not login or not password or not server:
    raise RuntimeError("slot config is missing Login/Password/Server")

result = {
    "mode": "ApiOwned",
    "slot_dir": str(slot_dir),
    "terminal_path": str(terminal_path),
    "login_masked": mask_login(login),
    "server": server,
    "started_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
}

try:
    kill_existing_terminal(slot_dir)
    result["processes_stopped_before"] = wait_for_slot_processes_stopped(slot_dir, timeout_sec=8)
    result["appdata_purged_before"] = len(purge_appdata_hashes_for_slot(slot_dir))
    result["runtime_removed_before"] = len(cleanup_mt5_runtime_state(slot_dir))
    result["stale_removed_before"] = len(cleanup_stale_mt5_ipc_artifacts(slot_dir))

    start = time.monotonic()
    ok = False
    last_error = None
    try:
        ok = bool(mt5.initialize(
            path=terminal_path.resolve().as_posix(),
            login=int(login),
            password=str(password),
            server=str(server),
            timeout=max(1000, int(timeout_sec * 1000)),
            portable=True,
        ))
        last_error = mt5.last_error()
    except Exception as exc:
        last_error = str(exc)
    elapsed = round(time.monotonic() - start, 3)
    result["initialize_ok"] = ok
    result["initialize_elapsed_sec"] = elapsed
    result["last_error"] = str(last_error).replace(str(password), "<redacted>")

    terminal_info = mt5.terminal_info() if ok else None
    account_info = mt5.account_info() if ok else None
    result["terminal_info_present"] = terminal_info is not None
    result["account_info_present"] = account_info is not None
    result["account_login_masked"] = mask_login(getattr(account_info, "login", "")) if account_info is not None else ""
    result["account_server"] = str(getattr(account_info, "server", "")) if account_info is not None else ""
    result["terminal_connected"] = bool(getattr(terminal_info, "connected", False)) if terminal_info is not None else False
finally:
    try:
        mt5.shutdown()
    except Exception:
        pass
    if not keep_terminal:
        kill_existing_terminal(slot_dir)
        result["processes_stopped_after"] = wait_for_slot_processes_stopped(slot_dir, timeout_sec=8)
        result["appdata_purged_after"] = len(purge_appdata_hashes_for_slot(slot_dir))

print(json.dumps(result, ensure_ascii=False, indent=2))
'@

    $tmp = Join-Path $env:TEMP ("mt5_api_owned_probe_{0}.py" -f ([guid]::NewGuid().ToString("N")))
    Set-Content -LiteralPath $tmp -Value $probe -Encoding UTF8
    try {
        $env:CNTX_PROBE_REPO = $Repo
        $env:CNTX_PROBE_SLOT_DIR = $SlotDir
        $env:CNTX_PROBE_TERMINAL = $TerminalPath
        $env:CNTX_PROBE_TIMEOUT_SEC = [string]$IpcTimeoutSec
        $env:CNTX_PROBE_KEEP_TERMINAL = $(if ($KeepTerminal) { "1" } else { "0" })
        & $py $tmp
    } finally {
        Remove-Item -LiteralPath $tmp -Force -ErrorAction SilentlyContinue
    }
}

$result = if ($Mode -eq "Audit") {
    Get-AuditObject | ConvertTo-Json -Depth 8
} elseif ($Mode -eq "Probe") {
    Invoke-Probe
} else {
    Invoke-ApiOwnedProbe
}

if ($OutFile) {
    $parent = Split-Path -Parent $OutFile
    if ($parent) { New-Item -ItemType Directory -Force -Path $parent | Out-Null }
    Set-Content -LiteralPath $OutFile -Value $result -Encoding UTF8
}

$result
