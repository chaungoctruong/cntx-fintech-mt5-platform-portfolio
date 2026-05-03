param(
    [string]$TerminalPaths = "",
    [double]$PollSec = 10,
    [switch]$Once,
    [bool]$Minimize = $true
)

$ErrorActionPreference = "Stop"

$runnerRoot = (Resolve-Path (Join-Path $PSScriptRoot ".")).Path
$repoRoot = (Resolve-Path (Join-Path $runnerRoot "..")).Path
$envFile = Join-Path $repoRoot ".env"
$logPath = Join-Path $repoRoot "logs\verify_terminal_guard.log"
$statusPath = Join-Path $repoRoot "logs\verify_terminal_guard_status.json"
$historyPath = Join-Path $repoRoot "logs\verify_terminal_guard_history.jsonl"

function Write-GuardLog {
    param([string]$Message)
    $parent = Split-Path $logPath -Parent
    if (-not (Test-Path -LiteralPath $parent)) {
        New-Item -ItemType Directory -Path $parent -Force | Out-Null
    }
    Add-Content -LiteralPath $logPath -Value ("{0} {1}" -f (Get-Date).ToString("o"), [string]$Message)
}

function Get-EnvFileValue {
    param([string]$Name)
    if (-not (Test-Path -LiteralPath $envFile)) {
        return ""
    }
    $line = Get-Content -LiteralPath $envFile -ErrorAction SilentlyContinue |
        Where-Object { $_ -match ("^\s*" + [regex]::Escape($Name) + "\s*=") } |
        Select-Object -Last 1
    if ([string]::IsNullOrWhiteSpace($line)) {
        return ""
    }
    return (($line -split "=", 2)[1]).Trim()
}

function Get-ConfiguredTerminalPaths {
    $raw = [string]$TerminalPaths
    if ([string]::IsNullOrWhiteSpace($raw)) {
        $raw = Get-EnvFileValue -Name "RUNNER_TEMPLATE_TERMINAL_PATH_POOL_DBGMARKETS"
    }
    if ([string]::IsNullOrWhiteSpace($raw)) {
        $single = Get-EnvFileValue -Name "RUNNER_TEMPLATE_TERMINAL_PATH_DBGMARKETS"
        if (-not [string]::IsNullOrWhiteSpace($single)) {
            $raw = $single
        }
    }
    if ([string]::IsNullOrWhiteSpace($raw)) {
        $single = Get-EnvFileValue -Name "RUNNER_TEMPLATE_TERMINAL_PATH"
        if (-not [string]::IsNullOrWhiteSpace($single)) {
            $raw = $single
        }
    }

    $paths = @()
    foreach ($item in $raw.Split(";", [System.StringSplitOptions]::RemoveEmptyEntries)) {
        $trimmed = $item.Trim()
        if (-not [string]::IsNullOrWhiteSpace($trimmed)) {
            $paths += $trimmed
        }
    }
    return $paths
}

function Get-RunnerStorageRoot {
    $raw = Get-EnvFileValue -Name "RUNNER_STORAGE_DIR"
    if (-not [string]::IsNullOrWhiteSpace($raw)) {
        return $raw
    }
    return (Join-Path $repoRoot "runner\app\storage")
}

function Test-ProcessAlive {
    param([int]$ProcessId)
    if ($ProcessId -le 0) {
        return $false
    }
    try {
        $proc = Get-Process -Id $ProcessId -ErrorAction Stop
        return [bool]$proc
    }
    catch {
        return $false
    }
}

function Test-TemplateTerminalLockHeld {
    param([string]$TerminalPath)

    $lockRoot = Join-Path (Get-RunnerStorageRoot) "control_plane\template_terminal_locks"
    if (-not (Test-Path -LiteralPath $lockRoot)) {
        return $false
    }

    $resolved = (Resolve-Path -LiteralPath $TerminalPath -ErrorAction Stop).Path.ToLowerInvariant()
    foreach ($lock in Get-ChildItem -LiteralPath $lockRoot -Filter "*.lock" -File -ErrorAction SilentlyContinue) {
        try {
            $payload = Get-Content -LiteralPath $lock.FullName -Raw -ErrorAction Stop | ConvertFrom-Json
            $lockedPath = [string]$payload.terminal_path
            if ([string]::IsNullOrWhiteSpace($lockedPath)) {
                continue
            }
            $lockedResolved = (Resolve-Path -LiteralPath $lockedPath -ErrorAction Stop).Path.ToLowerInvariant()
            if ($lockedResolved -ne $resolved) {
                continue
            }
            $ownerPid = [int]($payload.pid)
            if (Test-ProcessAlive -ProcessId $ownerPid) {
                return $true
            }
        }
        catch {
            continue
        }
    }
    return $false
}

function Get-ExactTerminalProcess {
    param([string]$TerminalPath)
    $resolved = (Resolve-Path -LiteralPath $TerminalPath -ErrorAction Stop).Path
    return Get-CimInstance Win32_Process -Filter "name='terminal64.exe'" |
        Where-Object { $_.ExecutablePath -eq $resolved } |
        Select-Object -First 1
}

function Start-VerifyTerminal {
    param([string]$TerminalPath)
    $resolved = (Resolve-Path -LiteralPath $TerminalPath -ErrorAction Stop).Path
    $slotDir = Split-Path $resolved -Parent
    $windowStyle = if ($Minimize) { "Minimized" } else { "Normal" }
    $proc = Start-Process `
        -FilePath $resolved `
        -ArgumentList @("/portable", "/nobanner") `
        -WorkingDirectory $slotDir `
        -WindowStyle $windowStyle `
        -PassThru
    return $proc
}

function Invoke-GuardCycle {
    $sessionId = (Get-Process -Id $PID).SessionId
    $observedAt = (Get-Date).ToString("o")
    $paths = Get-ConfiguredTerminalPaths
    $rows = @()

    if ($sessionId -le 0) {
        throw "verify_terminal_guard_requires_interactive_session current=$sessionId"
    }

    foreach ($path in $paths) {
        $row = [ordered]@{
            terminal_path = $path
            running = $false
            pid = 0
            session_id = $sessionId
            action = "none"
            error = ""
        }
        try {
            if (-not (Test-Path -LiteralPath $path)) {
                $row.action = "missing_path"
                $row.error = "terminal64.exe_missing"
                $rows += [pscustomobject]$row
                continue
            }
            $proc = Get-ExactTerminalProcess -TerminalPath $path
            if ($proc) {
                $row.running = $true
                $row.pid = [int]$proc.ProcessId
                $row.session_id = [int]$proc.SessionId
                $row.action = "already_running"
                $rows += [pscustomobject]$row
                continue
            }
            if (Test-TemplateTerminalLockHeld -TerminalPath $path) {
                $row.action = "verification_lock_held"
                $rows += [pscustomobject]$row
                continue
            }
            $started = Start-VerifyTerminal -TerminalPath $path
            Start-Sleep -Milliseconds 750
            $proc = Get-ExactTerminalProcess -TerminalPath $path
            $row.running = [bool]$proc
            $row.pid = if ($proc) { [int]$proc.ProcessId } else { [int]$started.Id }
            $row.session_id = if ($proc) { [int]$proc.SessionId } else { $sessionId }
            $row.action = if ($proc) { "started" } else { "start_requested" }
            Write-GuardLog ("started path={0} pid={1}" -f $path, $row.pid)
        }
        catch {
            $row.action = "error"
            $row.error = ([string]($_ | Out-String)).Trim()
        }
        $rows += [pscustomobject]$row
    }

    $payload = [ordered]@{
        observed_at = $observedAt
        guard_pid = $PID
        session_id = $sessionId
        terminal_count = $paths.Count
        running_count = @($rows | Where-Object { $_.running }).Count
        terminals = $rows
    }
    $json = $payload | ConvertTo-Json -Depth 6
    $parent = Split-Path $statusPath -Parent
    if (-not (Test-Path -LiteralPath $parent)) {
        New-Item -ItemType Directory -Path $parent -Force | Out-Null
    }
    Set-Content -LiteralPath $statusPath -Value $json -Encoding UTF8
    Add-Content -LiteralPath $historyPath -Value ($json -replace "`r?`n", "")
    return $payload
}

Write-GuardLog ("start poll_sec={0} once={1}" -f $PollSec, [bool]$Once)

while ($true) {
    $result = Invoke-GuardCycle
    Write-Host ("[verify-guard] running={0}/{1}" -f $result.running_count, $result.terminal_count)
    if ($Once) {
        break
    }
    Start-Sleep -Seconds ([Math]::Max(1.0, [double]$PollSec))
}
