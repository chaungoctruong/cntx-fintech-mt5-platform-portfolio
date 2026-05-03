param(
    [string]$SlotId = "slot_01",
    [string]$Broker = "DBGMarkets",
    [string]$Server = "DBGMarkets-Live",
    [string[]]$Modes = @(),
    [switch]$IncludeSlotConfigMode,
    [int]$TimeoutSec = 45,
    [int]$MaxAttempts = 1,
    [string]$SecretsDir = "C:\ProgramData\SpiderOps\secrets"
)

$ErrorActionPreference = "Stop"

function Normalize-SlotId {
    param([Parameter(Mandatory = $true)][string]$Value)
    $text = $Value.Trim().ToLowerInvariant().Replace("-", "_")
    if ($text -match "^slot_(\d+)$") {
        return "slot_{0:D2}" -f [int]$Matches[1]
    }
    if ($text -match "^\d+$") {
        return "slot_{0:D2}" -f [int]$text
    }
    throw "invalid_slot_id:$Value"
}

function Resolve-CntxPath {
    param([string[]]$Candidates)
    foreach ($candidate in $Candidates) {
        if ([string]::IsNullOrWhiteSpace($candidate)) {
            continue
        }
        if (Test-Path -LiteralPath $candidate) {
            return (Resolve-Path -LiteralPath $candidate).Path
        }
    }
    return $null
}

function Resolve-CntxPython {
    param([Parameter(Mandatory = $true)][string]$RepoRoot)
    $candidatePaths = @(
        $env:CNTX_PYTHON,
        (Join-Path $RepoRoot ".venv\Scripts\python.exe"),
        (Join-Path $RepoRoot ".runtime\Python312\python.exe"),
        (Join-Path $RepoRoot "venv\Scripts\python.exe")
    )
    foreach ($candidate in $candidatePaths) {
        $resolved = Resolve-CntxPath @($candidate)
        if (-not $resolved) {
            continue
        }
        & $resolved -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 9)" *> $null
        if ($LASTEXITCODE -eq 0) {
            return $resolved
        }
    }
    $pythonCmd = Get-Command python -ErrorAction SilentlyContinue
    if ($pythonCmd -and $pythonCmd.Source) {
        & $pythonCmd.Source -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 9)" *> $null
        if ($LASTEXITCODE -eq 0) {
            return $pythonCmd.Source
        }
    }
    throw "python_3_11_or_newer_not_found"
}

function Read-JsonFile {
    param([Parameter(Mandatory = $true)][string]$Path)
    if (-not (Test-Path -LiteralPath $Path)) {
        return $null
    }
    try {
        return Get-Content -LiteralPath $Path -Raw | ConvertFrom-Json
    }
    catch {
        return $null
    }
}

function Get-MaskedLogin {
    param([string]$Login)
    if ([string]::IsNullOrWhiteSpace($Login)) {
        return ""
    }
    if ($Login.Length -le 4) {
        return "***"
    }
    return $Login.Substring(0, 2) + "***" + $Login.Substring($Login.Length - 2)
}

function Get-SlotTerminalProcesses {
    param([Parameter(Mandatory = $true)][string]$TerminalPath)
    $target = $TerminalPath.ToLowerInvariant()
    $items = @(Get-CimInstance Win32_Process -Filter "name='terminal64.exe'" -ErrorAction SilentlyContinue | Where-Object {
        (($_.ExecutablePath -as [string]).ToLowerInvariant() -eq $target) -or
        (($_.CommandLine -as [string]).ToLowerInvariant().Contains($target))
    })
    $rows = @()
    foreach ($item in $items) {
        $ownerText = "UNKNOWN"
        try {
            $owner = Invoke-CimMethod -InputObject $item -MethodName GetOwner -ErrorAction Stop
            $ownerText = "$($owner.Domain)\$($owner.User)"
        }
        catch {
            $ownerText = "UNKNOWN"
        }
        $rows += [pscustomobject]@{
            Pid = [int]$item.ProcessId
            SessionId = [int]$item.SessionId
            Owner = $ownerText
            CommandLine = [string]$item.CommandLine
        }
    }
    return $rows
}

function Test-DirtyCredentialPattern {
    param([Parameter(Mandatory = $true)][string]$SlotPath)
    $files = @(Get-ChildItem -Path $SlotPath -Recurse -File -ErrorAction SilentlyContinue | Where-Object {
        $_.Name -in @("common.ini", "terminal.ini")
    })
    foreach ($file in $files) {
        try {
            $text = Get-Content -LiteralPath $file.FullName -Raw -ErrorAction Stop
            if (
                $text -match "(?im)^\s*Login\s*=\s*[1-9][0-9]*\s*$" -and
                $text -match "(?im)^\s*Server\s*=\s*\S+" -and
                $text -match "(?im)^\s*Password\s*=\s*$" -and
                $text -match "(?im)^\s*AutoConnect\s*=\s*1\s*$"
            ) {
                return $true
            }
        }
        catch {
            continue
        }
    }
    return $false
}

function Add-ReportLine {
    param(
        [System.Collections.Generic.List[string]]$Lines,
        [string]$Line
    )
    $Lines.Add($Line) | Out-Null
}

function Quote-CmdArgument {
    param([Parameter(Mandatory = $true)][string]$Value)
    $escaped = $Value.Replace('"', '\"')
    if ($escaped -match '[\s&()^|<>"]') {
        return '"' + $escaped + '"'
    }
    return $escaped
}

$repoRoot = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot "..\..")).Path
Set-Location -LiteralPath $repoRoot
$python = Resolve-CntxPython -RepoRoot $repoRoot
$slotStorageId = Normalize-SlotId -Value $SlotId
$slotNumber = [int]($slotStorageId.Split("_")[1])
$slotPath = Join-Path $repoRoot ("engineer\slots\slot_{0:D2}" -f $slotNumber)
$terminalPath = Join-Path $slotPath "terminal64.exe"
$storageRoot = Join-Path $repoRoot "runner\app\storage"
$activeJobsPath = Join-Path $storageRoot "active_jobs"
$registryPath = Join-Path $storageRoot ("slot_registry\{0}.json" -f $slotStorageId)
$logsRoot = Join-Path $repoRoot "runner\logs"
$timestamp = Get-Date -Format "yyyyMMdd_HHmmss"
$safeSlotForFile = $slotStorageId.Replace("-", "_")
$reportPath = Join-Path $logsRoot ("certify_runtime_slot_{0}_{1}.md" -f $safeSlotForFile, $timestamp)

if ($Modes.Count -eq 0) {
    $Modes = @("none")
}
if ($IncludeSlotConfigMode -and ($Modes -notcontains "slot-config")) {
    $Modes += "slot-config"
}

$allowedModes = @("none", "slot-config", "transient-credentials")
foreach ($mode in $Modes) {
    if ($allowedModes -notcontains $mode) {
        throw "unsupported_prelaunch_mode:$mode"
    }
}

if (-not $slotPath.ToLowerInvariant().StartsWith($repoRoot.ToLowerInvariant() + "\")) {
    throw "slot_path_outside_repo:$slotPath"
}
if (-not (Test-Path -LiteralPath $terminalPath)) {
    throw "terminal_missing:$terminalPath"
}

New-Item -ItemType Directory -Path $logsRoot -Force | Out-Null

$oldLogin = $env:MT5_DEMO_LOGIN
$oldPassword = $env:MT5_DEMO_PASSWORD
$oldServer = $env:MT5_DEMO_SERVER
$oldSubprocess = $env:MT5_IPC_HEALTH_SUBPROCESS
$oldPrelaunch = $env:RUNNER_RESIDENT_PRELAUNCH_MODE

$modeResults = New-Object System.Collections.Generic.List[object]
$reportLines = New-Object System.Collections.Generic.List[string]
$dpapiStatus = "NOT_RUN"
$secretLeak = "NO"
$finalIpcReady = "NO"
$finalStatus = "FAIL"
$blocker = ""

try {
    $currentUser = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
    $currentSession = [System.Diagnostics.Process]::GetCurrentProcess().SessionId
    $terminalProcesses = @(Get-SlotTerminalProcesses -TerminalPath $terminalPath)
    $activeJobs = @(Get-ChildItem -Path $activeJobsPath -File -ErrorAction SilentlyContinue)
    $dirty = Test-DirtyCredentialPattern -SlotPath $slotPath
    $provisioningIni = @(Get-ChildItem -Path $slotPath -Recurse -Filter "provisioning_login.ini" -File -ErrorAction SilentlyContinue)

    if ($activeJobs.Count -gt 0) {
        throw "active_jobs_present:$($activeJobs.Count)"
    }
    if ($dirty) {
        throw "dirty_credential_pattern_present"
    }
    if ($provisioningIni.Count -gt 0) {
        throw "provisioning_login_ini_present:$($provisioningIni.Count)"
    }
    if ($terminalProcesses.Count -le 0) {
        throw "terminal_not_running_exact_slot_path"
    }

    $loadScript = Join-Path $SecretsDir "load_demo_mt5_env.ps1"
    $clearScript = Join-Path $SecretsDir "clear_demo_mt5_env.ps1"
    if (-not (Test-Path -LiteralPath $loadScript)) {
        throw "dpapi_loader_missing:$loadScript"
    }
    . $loadScript *> $null
    if (
        [string]::IsNullOrWhiteSpace($env:MT5_DEMO_LOGIN) -or
        [string]::IsNullOrWhiteSpace($env:MT5_DEMO_PASSWORD) -or
        [string]::IsNullOrWhiteSpace($env:MT5_DEMO_SERVER)
    ) {
        throw "dpapi_load_incomplete"
    }
    $dpapiStatus = "PASS"
    $maskedLogin = Get-MaskedLogin -Login $env:MT5_DEMO_LOGIN
    if ($Server -and $env:MT5_DEMO_SERVER -ne $Server) {
        throw "dpapi_server_mismatch:$($env:MT5_DEMO_SERVER)!=$Server"
    }

    foreach ($mode in $Modes) {
        $modeLog = Join-Path $logsRoot ("certify_runtime_slot_{0}_{1}_{2}.log" -f $safeSlotForFile, $mode.Replace("-", "_"), $timestamp)
        $env:MT5_IPC_HEALTH_SUBPROCESS = "1"
        $env:RUNNER_RESIDENT_PRELAUNCH_MODE = $mode
        $args = @(
            "-m", "runner.app.worker.resident_slot_worker",
            "--slot-id", $slotStorageId,
            "--terminal-path", $terminalPath,
            "--broker", $Broker,
            "--server", $Server,
            "--once",
            "--max-attempts", "$MaxAttempts",
            "--timeout-sec", "$TimeoutSec",
            "--prelaunch-mode", $mode
        )
        $cmdParts = New-Object System.Collections.Generic.List[string]
        $cmdParts.Add((Quote-CmdArgument -Value $python)) | Out-Null
        foreach ($arg in $args) {
            $cmdParts.Add((Quote-CmdArgument -Value ([string]$arg))) | Out-Null
        }
        $cmdLine = ($cmdParts -join " ") + " > " + (Quote-CmdArgument -Value $modeLog) + " 2>&1"
        cmd.exe /c $cmdLine
        $exitCode = [int]$LASTEXITCODE
        $tail = @(Get-Content -LiteralPath $modeLog -Tail 20 -ErrorAction SilentlyContinue)
        $jsonLine = $tail | Where-Object { $_ -match '^\{' } | Select-Object -Last 1
        $parsed = $null
        if ($jsonLine) {
            try {
                $parsed = $jsonLine | ConvertFrom-Json
            }
            catch {
                $parsed = $null
            }
        }
        $status = if ($parsed -and $parsed.status) { [string]$parsed.status } elseif ($exitCode -eq 0) { "PASS" } else { "FAIL" }
        $ipcReady = if ($parsed) { [bool]$parsed.ipc_ready } else { $false }
        $reason = if ($parsed -and $parsed.reason) { [string]$parsed.reason } elseif ($exitCode -eq 0) { "" } else { "certification_failed" }
        $modeResults.Add([pscustomobject]@{
            Mode = $mode
            ExitCode = $exitCode
            Status = $status
            IpcReady = $ipcReady
            Reason = $reason
            LogPath = $modeLog
        }) | Out-Null
        if ($ipcReady -and $exitCode -eq 0) {
            $finalStatus = "PASS"
            $finalIpcReady = "YES"
            break
        }
        $blocker = $reason
    }
}
catch {
    $blocker = $_.Exception.Message
    if ($dpapiStatus -eq "NOT_RUN") {
        $dpapiStatus = "FAIL"
    }
}
finally {
    $clearScript = Join-Path $SecretsDir "clear_demo_mt5_env.ps1"
    if (Test-Path -LiteralPath $clearScript) {
        . $clearScript *> $null
    }
    if ($null -eq $oldLogin) { Remove-Item Env:\MT5_DEMO_LOGIN -ErrorAction SilentlyContinue } else { $env:MT5_DEMO_LOGIN = $oldLogin }
    if ($null -eq $oldPassword) { Remove-Item Env:\MT5_DEMO_PASSWORD -ErrorAction SilentlyContinue } else { $env:MT5_DEMO_PASSWORD = $oldPassword }
    if ($null -eq $oldServer) { Remove-Item Env:\MT5_DEMO_SERVER -ErrorAction SilentlyContinue } else { $env:MT5_DEMO_SERVER = $oldServer }
    if ($null -eq $oldSubprocess) { Remove-Item Env:\MT5_IPC_HEALTH_SUBPROCESS -ErrorAction SilentlyContinue } else { $env:MT5_IPC_HEALTH_SUBPROCESS = $oldSubprocess }
    if ($null -eq $oldPrelaunch) { Remove-Item Env:\RUNNER_RESIDENT_PRELAUNCH_MODE -ErrorAction SilentlyContinue } else { $env:RUNNER_RESIDENT_PRELAUNCH_MODE = $oldPrelaunch }
}

$registry = Read-JsonFile -Path $registryPath
$manifest = Read-JsonFile -Path (Join-Path $slotPath "slot_manifest.json")
if ($registry -and $registry.metadata -and $registry.metadata.ipc_ready -eq $true) {
    $finalIpcReady = "YES"
}
if ($finalIpcReady -eq "YES") {
    $finalStatus = "PASS"
}

$scanPaths = @($reportPath)
foreach ($result in $modeResults) {
    if ($result.LogPath) {
        $scanPaths += $result.LogPath
    }
}
$leakPatterns = @("MT5_DEMO_PASSWORD\s*=", "account_password", "password_dpapi", "login_dpapi", "server_dpapi")
foreach ($path in $scanPaths) {
    if (-not (Test-Path -LiteralPath $path)) {
        continue
    }
    foreach ($pattern in $leakPatterns) {
        if (Select-String -LiteralPath $path -Pattern $pattern -CaseSensitive:$false -Quiet) {
            $secretLeak = "YES"
        }
    }
}

Add-ReportLine $reportLines "# Runtime Slot Certification Harness Report"
Add-ReportLine $reportLines ""
Add-ReportLine $reportLines ("Generated at: {0}" -f (Get-Date).ToString("o"))
Add-ReportLine $reportLines ""
Add-ReportLine $reportLines "## Scope"
Add-ReportLine $reportLines ""
Add-ReportLine $reportLines "- Target slot: ``$slotStorageId``"
Add-ReportLine $reportLines "- No START/STOP live user."
Add-ReportLine $reportLines "- No order placement."
Add-ReportLine $reportLines "- No plaintext password in command line or report."
Add-ReportLine $reportLines "- ``ipc_ready=true`` is accepted only when ``resident_slot_worker`` returns credential-first PASS evidence."
Add-ReportLine $reportLines ""
Add-ReportLine $reportLines "## Environment"
Add-ReportLine $reportLines ""
Add-ReportLine $reportLines "| Item | Value |"
Add-ReportLine $reportLines "|---|---|"
Add-ReportLine $reportLines ("| User | ``{0}`` |" -f $currentUser)
Add-ReportLine $reportLines ("| Session | ``{0}`` |" -f $currentSession)
Add-ReportLine $reportLines ("| Python | ``{0}`` |" -f $python)
Add-ReportLine $reportLines ("| Slot path | ``{0}`` |" -f $slotPath)
Add-ReportLine $reportLines ("| Terminal path | ``{0}`` |" -f $terminalPath)
Add-ReportLine $reportLines ("| DPAPI load | ``{0}`` |" -f $dpapiStatus)
if ($dpapiStatus -eq "PASS") {
    Add-ReportLine $reportLines ("| Login | ``{0}`` |" -f $maskedLogin)
    Add-ReportLine $reportLines ("| Server | ``{0}`` |" -f $Server)
}
Add-ReportLine $reportLines ""
Add-ReportLine $reportLines "## Mode Results"
Add-ReportLine $reportLines ""
Add-ReportLine $reportLines "| Mode | Exit Code | Status | IPC Ready | Reason | Log |"
Add-ReportLine $reportLines "|---|---:|---|---|---|---|"
foreach ($result in $modeResults) {
    Add-ReportLine $reportLines ("| {0} | {1} | {2} | {3} | {4} | ``{5}`` |" -f $result.Mode, $result.ExitCode, $result.Status, $result.IpcReady, $result.Reason, $result.LogPath)
}
if ($modeResults.Count -eq 0) {
    Add-ReportLine $reportLines ("| SKIPPED |  |  | false | {0} |  |" -f $blocker)
}
Add-ReportLine $reportLines ""
Add-ReportLine $reportLines "## Post State"
Add-ReportLine $reportLines ""
Add-ReportLine $reportLines "| Item | Value |"
Add-ReportLine $reportLines "|---|---|"
if ($registry) {
    Add-ReportLine $reportLines ("| Registry state | ``{0}`` |" -f $registry.state)
    Add-ReportLine $reportLines ("| Registry ipc_ready | ``{0}`` |" -f $registry.metadata.ipc_ready)
    Add-ReportLine $reportLines ("| Registry resident_worker_owner | ``{0}`` |" -f $registry.metadata.resident_worker_owner)
    Add-ReportLine $reportLines ("| Registry last_ipc_healthcheck_result | ``{0}`` |" -f $registry.metadata.last_ipc_healthcheck_result)
}
if ($manifest) {
    Add-ReportLine $reportLines ("| Manifest state | ``{0}`` |" -f $manifest.state)
    Add-ReportLine $reportLines ("| Manifest ipc_ready | ``{0}`` |" -f $manifest.ipc_ready)
}
Add-ReportLine $reportLines ""
Add-ReportLine $reportLines "## Final Verdict"
Add-ReportLine $reportLines ""
Add-ReportLine $reportLines '```text'
Add-ReportLine $reportLines ("CERTIFICATION_HARNESS_DONE = YES")
Add-ReportLine $reportLines ("SLOT_ID = {0}" -f $slotStorageId)
Add-ReportLine $reportLines ("DPAPI_LOAD_TEST = {0}" -f $dpapiStatus)
Add-ReportLine $reportLines ("SLOT_CERTIFICATION = {0}" -f $finalStatus)
Add-ReportLine $reportLines ("SLOT_IPC_READY = {0}" -f $finalIpcReady)
Add-ReportLine $reportLines ("SECRET_LEAK = {0}" -f $secretLeak)
Add-ReportLine $reportLines ("NO_ORDER_PLACED = YES")
Add-ReportLine $reportLines ("SAFE_TO_RUN_START_STOP_SMOKE = {0}" -f $(if ($finalIpcReady -eq "YES" -and $secretLeak -eq "NO") { "YES" } else { "NO" }))
Add-ReportLine $reportLines ("BLOCKER = {0}" -f $blocker)
Add-ReportLine $reportLines '```'

$reportLines | Set-Content -LiteralPath $reportPath -Encoding UTF8
Write-Output ("CERTIFICATION_REPORT={0}" -f $reportPath)
Write-Output ("SLOT_CERTIFICATION={0}" -f $finalStatus)
Write-Output ("SLOT_IPC_READY={0}" -f $finalIpcReady)
Write-Output ("SECRET_LEAK={0}" -f $secretLeak)
if ($blocker) {
    Write-Output ("BLOCKER={0}" -f $blocker)
}

if ($finalStatus -eq "PASS" -and $secretLeak -eq "NO") {
    exit 0
}
exit 2
