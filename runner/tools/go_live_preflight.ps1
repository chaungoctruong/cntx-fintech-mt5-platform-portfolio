param(
    [string]$Broker = "DBGMarkets",
    [string]$SlotPath = "C:\hatang\engineer\bridge_demo\slot_bridge_01",
    [string]$ExpectedLogin = "",
    [bool]$DryRun = $true,
    [bool]$NoOrder = $true,
    [bool]$RequireBridgeHeartbeat = $true,
    [int]$TimeoutSec = 90,
    [string]$Server = "DBGMarkets-Live",
    [string]$Symbol = "XAUUSD",
    [double]$Volume = 0.01,
    [bool]$LaunchTerminal = $false
)

# TRACK STATUS: LOCKED_FALLBACK
#
# This preflight is a gatekeeper, not a production promotion script. It may prove
# that a Bridge demo/template is ready for further review, but ACCEPTING_USERS
# must remain false unless a human explicitly enables the runner elsewhere.
# Do not add live START/STOP, real order placement, Linux backend calls, UI
# automation, or Python MT5 IPC to this script.

$ErrorActionPreference = "Stop"
Set-StrictMode -Version Latest

function Mask-Login {
    param([string]$Value)
    $text = ([string]$Value).Trim()
    if ([string]::IsNullOrWhiteSpace($text)) {
        return ""
    }
    if ($text.Length -le 4) {
        return "***"
    }
    return $text.Substring(0, 2) + "***" + $text.Substring($text.Length - 2)
}

function Convert-ToSafeFilePart {
    param([string]$Value)
    $safe = ([string]$Value).Trim()
    if ([string]::IsNullOrWhiteSpace($safe)) {
        return "unknown"
    }
    return ($safe -replace '[^A-Za-z0-9_.-]', '_')
}

function Resolve-CntxPython {
    param([Parameter(Mandatory = $true)][string]$RepoRoot)
    $candidates = @(
        (Join-Path $RepoRoot ".venv\Scripts\python.exe"),
        (Join-Path $RepoRoot "venv\Scripts\python.exe"),
        $env:CNTX_PYTHON
    )
    foreach ($candidate in $candidates) {
        if ([string]::IsNullOrWhiteSpace($candidate)) {
            continue
        }
        if (-not (Test-Path -LiteralPath $candidate)) {
            continue
        }
        & $candidate -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 9)" *> $null
        if ($LASTEXITCODE -eq 0) {
            return (Resolve-Path -LiteralPath $candidate).Path
        }
    }
    throw "python_3_11_or_newer_not_found"
}

function Test-DirtyCredentialPattern {
    param([Parameter(Mandatory = $true)][string]$Root)
    $files = @(Get-ChildItem -LiteralPath $Root -Recurse -File -ErrorAction SilentlyContinue | Where-Object {
        $_.Name -in @("common.ini", "terminal.ini", "config.ini")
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

function Get-TerminalProcesses {
    param([Parameter(Mandatory = $true)][string]$TerminalPath)
    $target = $TerminalPath.ToLowerInvariant()
    $items = @(Get-CimInstance Win32_Process -Filter "name='terminal64.exe'" -ErrorAction SilentlyContinue | Where-Object {
        (($_.ExecutablePath -as [string]).ToLowerInvariant() -eq $target) -or
        (($_.CommandLine -as [string]).ToLowerInvariant().Contains($target))
    })
    return $items
}

function Add-Gate {
    param(
        [Parameter(Mandatory = $true)][string]$Gate,
        [Parameter(Mandatory = $true)][string]$Result,
        [Parameter(Mandatory = $true)][string]$Evidence,
        [Parameter(Mandatory = $true)][string]$Risk
    )
    $script:Gates.Add([ordered]@{
        gate = $Gate
        result = $Result
        evidence = $Evidence
        risk = $Risk
    }) | Out-Null
}

function Set-Final {
    param([string]$Key, [string]$Value)
    ${script:Final}[$Key] = $Value
}

function Write-PreflightOutputs {
    param([int]$ExitCode)

    if ([string]::IsNullOrWhiteSpace($script:Blocker)) {
        $required = @(
            "HOST_HEALTH",
            "SLOT_HEALTH",
            "BRIDGE_DEPLOYED",
            "BRIDGE_HEARTBEAT",
            "GET_ACCOUNT",
            "ACCOUNT_LOGIN_MATCH",
            "PLACE_ORDER_DRY_RUN",
            "VERIFY_WORKER_SMOKE",
            "START_STOP_SMOKE",
            "SECRET_SCAN"
        )
        foreach ($key in $required) {
            if (${script:Final}[$key] -ne "PASS") {
                $script:Blocker = "gate_not_passed:$key"
                break
            }
        }
    }

    if ([string]::IsNullOrWhiteSpace($script:Blocker)) {
        ${script:Final}["GO_LIVE_READY"] = "YES"
    }
    else {
        ${script:Final}["GO_LIVE_READY"] = "NO"
    }
    ${script:Final}["ACCEPTING_USERS"] = "false"
    ${script:Final}["BLOCKER"] = $script:Blocker

    $payload = [ordered]@{
        generated_at = (Get-Date).ToString("o")
        broker = $Broker
        slot_path = $script:ResolvedSlotPath
        expected_login_masked = (Mask-Login $ExpectedLogin)
        report_path = $script:ReportPath
        json_path = $script:JsonPath
        gates = $script:Gates
        final = $script:Final
    }
    $payload | ConvertTo-Json -Depth 8 | Set-Content -LiteralPath $script:JsonPath -Encoding UTF8

    $lines = New-Object System.Collections.Generic.List[string]
    $lines.Add("# Windows Runner Go-Live Preflight") | Out-Null
    $lines.Add("") | Out-Null
    $lines.Add("Timestamp: $(Get-Date -Format o)") | Out-Null
    $lines.Add("") | Out-Null
    $lines.Add("Scope: Windows runner bridge preflight only. No Linux backend, no live START/STOP, no real order, no Python MT5 IPC.") | Out-Null
    $lines.Add("") | Out-Null
    $lines.Add(('Broker: `{0}`' -f $Broker)) | Out-Null
    $lines.Add(('Slot path: `{0}`' -f $script:ResolvedSlotPath)) | Out-Null
    $lines.Add(('Expected login: `{0}`' -f (Mask-Login $ExpectedLogin))) | Out-Null
    $lines.Add("") | Out-Null
    $lines.Add("| Gate | Result | Evidence | Risk |") | Out-Null
    $lines.Add("|---|---|---|---|") | Out-Null
    foreach ($gate in $script:Gates) {
        $evidence = ([string]$gate.evidence).Replace("|", "/")
        $lines.Add("| $($gate.gate) | $($gate.result) | $evidence | $($gate.risk) |") | Out-Null
    }
    $lines.Add("") | Out-Null
    $lines.Add("## Final Verdict") | Out-Null
    $lines.Add("") | Out-Null
    $lines.Add('```text') | Out-Null
    foreach ($key in $script:Final.Keys) {
        $lines.Add(("{0} = {1}" -f $key, ${script:Final}[$key])) | Out-Null
    }
    $lines.Add('```') | Out-Null
    $lines.Add("") | Out-Null
    $lines.Add(('JSON result: `{0}`' -f $script:JsonPath)) | Out-Null
    $lines | Set-Content -LiteralPath $script:ReportPath -Encoding UTF8

    Write-Output "REPORT=$($script:ReportPath)"
    Write-Output "JSON=$($script:JsonPath)"
    Write-Output ("GO_LIVE_READY={0}" -f (${script:Final}["GO_LIVE_READY"]))
    Write-Output "BLOCKER=$($script:Blocker)"
    exit $ExitCode
}

function Fail-Preflight {
    param([Parameter(Mandatory = $true)][string]$Reason)
    $script:Blocker = $Reason
    Write-PreflightOutputs -ExitCode 2
}

$repoRoot = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot "..\..")).Path
Set-Location -LiteralPath $repoRoot

$resolvedSlot = (Resolve-Path -LiteralPath $SlotPath -ErrorAction Stop).Path
if (-not $resolvedSlot.ToLowerInvariant().StartsWith($repoRoot.ToLowerInvariant() + "\")) {
    throw "slot_path_outside_c_hatang:$resolvedSlot"
}

$timestamp = Get-Date -Format "yyyyMMdd_HHmmss"
$slotName = Split-Path -Leaf $resolvedSlot
$safeBroker = Convert-ToSafeFilePart $Broker
$safeSlot = Convert-ToSafeFilePart $slotName
$reportsRoot = Join-Path $repoRoot "ops\go_live_reports"
New-Item -ItemType Directory -Force -Path $reportsRoot | Out-Null

$script:ResolvedSlotPath = $resolvedSlot
$script:ReportPath = Join-Path $reportsRoot ("GO_LIVE_PREFLIGHT_{0}_{1}_{2}.md" -f $safeBroker, $safeSlot, $timestamp)
$script:JsonPath = Join-Path $reportsRoot ("GO_LIVE_PREFLIGHT_{0}_{1}_{2}.json" -f $safeBroker, $safeSlot, $timestamp)
$script:Gates = New-Object System.Collections.Generic.List[object]
$script:Blocker = ""
$script:Final = [ordered]@{
    HOST_HEALTH = "SKIPPED"
    SLOT_HEALTH = "SKIPPED"
    BRIDGE_DEPLOYED = "SKIPPED"
    BRIDGE_HEARTBEAT = "SKIPPED"
    GET_ACCOUNT = "SKIPPED"
    ACCOUNT_LOGIN_MATCH = "SKIPPED"
    PLACE_ORDER_DRY_RUN = "SKIPPED"
    VERIFY_WORKER_SMOKE = "SKIPPED"
    START_STOP_SMOKE = "SKIPPED"
    SECRET_SCAN = "SKIPPED"
    REAL_ORDER_PLACED = "NO"
    PYTHON_MT5_IPC_USED = "NO"
    NEEDS_BRIDGE_ENABLED_TEMPLATE = "UNKNOWN"
    GO_LIVE_READY = "NO"
    ACCEPTING_USERS = "false"
    BLOCKER = ""
}

try {
    if (-not $DryRun) {
        Add-Gate -Gate "Dry-run mode" -Result "FAIL" -Evidence "DryRun parameter is false" -Risk "Critical"
        Fail-Preflight -Reason "dry_run_required"
    }
    if (-not $NoOrder) {
        Add-Gate -Gate "No-order mode" -Result "FAIL" -Evidence "NoOrder parameter is false" -Risk "Critical"
        Fail-Preflight -Reason "no_order_required"
    }

    $python = Resolve-CntxPython -RepoRoot $repoRoot
    $identity = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
    $sessionId = [System.Diagnostics.Process]::GetCurrentProcess().SessionId
    Add-Gate -Gate "Host identity/session" -Result "PASS" -Evidence "user=$identity session=$sessionId" -Risk "Low"
    Add-Gate -Gate "Python venv" -Result "PASS" -Evidence $python -Risk "Low"
    Add-Gate -Gate "NSSM/service broad status" -Result "SKIPPED_BOUNDARY" -Evidence "No exact service name supplied; broad service scan not run" -Risk "Medium"
    Set-Final -Key "HOST_HEALTH" -Value "PASS"

    $terminalPath = Join-Path $resolvedSlot "terminal64.exe"
    $metaEditorPath = Join-Path $resolvedSlot "MetaEditor64.exe"
    $accountsDat = Join-Path $resolvedSlot "Config\accounts.dat"
    $verifyManifest = Join-Path $resolvedSlot "VERIFY_WORKER_MANIFEST.json"
    $activeJobsDir = Join-Path $repoRoot "runner\app\storage\active_jobs"
    $activeJobs = @()
    if (Test-Path -LiteralPath $activeJobsDir) {
        $activeJobs = @(Get-ChildItem -LiteralPath $activeJobsDir -Force -File -ErrorAction SilentlyContinue)
    }
    if (-not (Test-Path -LiteralPath $terminalPath)) {
        Add-Gate -Gate "Slot terminal" -Result "FAIL" -Evidence "terminal64.exe missing" -Risk "High"
        Fail-Preflight -Reason "terminal_missing"
    }
    if (-not (Test-Path -LiteralPath $metaEditorPath)) {
        Add-Gate -Gate "Slot MetaEditor" -Result "FAIL" -Evidence "MetaEditor64.exe missing" -Risk "Medium"
        Fail-Preflight -Reason "metaeditor_missing"
    }
    if (Test-Path -LiteralPath $accountsDat) {
        Add-Gate -Gate "Sanitized account state" -Result "FAIL" -Evidence "Config/accounts.dat exists" -Risk "High"
        Fail-Preflight -Reason "accounts_dat_present"
    }
    if (Test-Path -LiteralPath $verifyManifest) {
        Add-Gate -Gate "Verify-worker marker" -Result "FAIL" -Evidence "VERIFY_WORKER_MANIFEST.json exists" -Risk "High"
        Fail-Preflight -Reason "verify_worker_marker_present"
    }
    if ($activeJobs.Count -gt 0) {
        Add-Gate -Gate "Active jobs" -Result "FAIL" -Evidence "active job file count=$($activeJobs.Count)" -Risk "High"
        Fail-Preflight -Reason "active_jobs_present"
    }
    if (Test-DirtyCredentialPattern -Root $resolvedSlot) {
        Add-Gate -Gate "Dirty credential pattern" -Result "FAIL" -Evidence "Login nonzero + Password empty + AutoConnect=1 found" -Risk "High"
        Fail-Preflight -Reason "dirty_credential_pattern"
    }
    $provisioningIni = @(Get-ChildItem -LiteralPath $resolvedSlot -Recurse -Force -File -Filter "provisioning_login.ini" -ErrorAction SilentlyContinue)
    if ($provisioningIni.Count -gt 0) {
        Add-Gate -Gate "Provisioning ini residue" -Result "FAIL" -Evidence "provisioning_login.ini count=$($provisioningIni.Count)" -Risk "High"
        Fail-Preflight -Reason "provisioning_login_ini_present"
    }
    Add-Gate -Gate "Slot health" -Result "PASS" -Evidence "terminal/metaeditor present; no accounts.dat, verify marker, active jobs, dirty pattern, provisioning ini" -Risk "Low"
    Set-Final -Key "SLOT_HEALTH" -Value "PASS"

    $bridgeSource = Join-Path $resolvedSlot "MQL5\Experts\SpiderBridgeAdapter\SpiderBridgeAdapter.mq5"
    $bridgeCompiled = Join-Path $resolvedSlot "MQL5\Experts\SpiderBridgeAdapter\SpiderBridgeAdapter.ex5"
    $bridgeRoot = Join-Path $resolvedSlot "MQL5\Files\bridge"
    $requiredFolders = @("inbox", "outbox", "heartbeat", "processed", "failed")
    foreach ($folder in $requiredFolders) {
        $path = Join-Path $bridgeRoot $folder
        if (-not (Test-Path -LiteralPath $path)) {
            Add-Gate -Gate "Bridge folder $folder" -Result "FAIL" -Evidence "$path missing" -Risk "High"
            Fail-Preflight -Reason "bridge_folder_missing:$folder"
        }
    }
    if (-not (Test-Path -LiteralPath $bridgeSource)) {
        Add-Gate -Gate "Bridge source" -Result "FAIL" -Evidence "SpiderBridgeAdapter.mq5 missing" -Risk "High"
        Fail-Preflight -Reason "bridge_source_missing"
    }
    if (-not (Test-Path -LiteralPath $bridgeCompiled)) {
        Add-Gate -Gate "Bridge compiled artifact" -Result "FAIL" -Evidence "SpiderBridgeAdapter.ex5 missing" -Risk "High"
        Fail-Preflight -Reason "bridge_ex5_missing"
    }
    $masterSource = Join-Path $repoRoot "mt5_bridge\MQL5\Experts\SpiderBridgeAdapter\SpiderBridgeAdapter.mq5"
    if (Test-Path -LiteralPath $masterSource) {
        $masterHash = (Get-FileHash -LiteralPath $masterSource -Algorithm SHA256).Hash
        $slotHash = (Get-FileHash -LiteralPath $bridgeSource -Algorithm SHA256).Hash
        if ($masterHash -ne $slotHash) {
            Add-Gate -Gate "Bridge source checksum" -Result "FAIL" -Evidence "slot source hash differs from master source" -Risk "Medium"
            Fail-Preflight -Reason "bridge_source_checksum_mismatch"
        }
    }
    Add-Gate -Gate "Bridge deployment" -Result "PASS" -Evidence "mq5/ex5 and bridge folders exist; source checksum OK when master exists" -Risk "Low"
    Set-Final -Key "BRIDGE_DEPLOYED" -Value "PASS"

    $terminalProcesses = @(Get-TerminalProcesses -TerminalPath $terminalPath)
    if ($terminalProcesses.Count -eq 0 -and $LaunchTerminal) {
        Start-Process -FilePath $terminalPath -ArgumentList @("/portable", "/nobanner") -WorkingDirectory $resolvedSlot | Out-Null
        Start-Sleep -Seconds 3
        $terminalProcesses = @(Get-TerminalProcesses -TerminalPath $terminalPath)
    }
    if ($terminalProcesses.Count -eq 0) {
        Add-Gate -Gate "MT5 terminal running" -Result "FAIL" -Evidence "terminal not running; LaunchTerminal=$LaunchTerminal" -Risk "High"
        Fail-Preflight -Reason "terminal_not_running"
    }
    Add-Gate -Gate "MT5 terminal running" -Result "PASS" -Evidence "terminal process count=$($terminalProcesses.Count)" -Risk "Low"

    $heartbeatPath = Join-Path $bridgeRoot "heartbeat\bridge_status.json"
    $heartbeatFresh = $false
    $deadline = (Get-Date).AddSeconds([Math]::Max(1, $TimeoutSec))
    while ((Get-Date) -lt $deadline) {
        if (Test-Path -LiteralPath $heartbeatPath) {
            $ageSec = ((Get-Date) - (Get-Item -LiteralPath $heartbeatPath).LastWriteTime).TotalSeconds
            if ($ageSec -le [Math]::Max(5, [Math]::Min($TimeoutSec, 30))) {
                $heartbeatFresh = $true
                break
            }
        }
        if (-not $RequireBridgeHeartbeat) {
            break
        }
        Start-Sleep -Seconds 1
    }
    if (-not $heartbeatFresh) {
        Add-Gate -Gate "Bridge heartbeat" -Result "FAIL" -Evidence "heartbeat missing or stale at $heartbeatPath" -Risk "High"
        Set-Final -Key "BRIDGE_HEARTBEAT" -Value "FAIL"
        Set-Final -Key "NEEDS_BRIDGE_ENABLED_TEMPLATE" -Value "YES"
        Fail-Preflight -Reason "BRIDGE_NOT_ATTACHED"
    }
    Add-Gate -Gate "Bridge heartbeat" -Result "PASS" -Evidence "fresh heartbeat at $heartbeatPath" -Risk "Low"
    Set-Final -Key "BRIDGE_HEARTBEAT" -Value "PASS"
    Set-Final -Key "NEEDS_BRIDGE_ENABLED_TEMPLATE" -Value "NO"

    if ([string]::IsNullOrWhiteSpace($ExpectedLogin)) {
        Add-Gate -Gate "Expected login" -Result "FAIL" -Evidence "ExpectedLogin not supplied; account match cannot be proven" -Risk "High"
        Set-Final -Key "ACCOUNT_LOGIN_MATCH" -Value "SKIPPED"
        Fail-Preflight -Reason "expected_login_required_for_go_live"
    }

    $bridgeArgs = @(
        "-m", "runner.tools.test_bridge_dry_run",
        "--slot-id", $slotName,
        "--slot-path", $resolvedSlot,
        "--bridge-root", $bridgeRoot,
        "--expected-login", $ExpectedLogin.Trim(),
        "--server", $Server,
        "--symbol", $Symbol,
        "--volume", ([string]$Volume),
        "--timeout-ms", ([string]([Math]::Max(1000, $TimeoutSec * 1000))),
        "--pretty"
    )
    $bridgeOutput = & $python @bridgeArgs 2>&1
    $bridgeExit = $LASTEXITCODE
    $bridgeText = ($bridgeOutput | Out-String).Trim()
    $bridgeJson = $null
    try {
        $bridgeJson = $bridgeText | ConvertFrom-Json
    }
    catch {
        $bridgeJson = $null
    }
    if ($bridgeExit -ne 0 -or $null -eq $bridgeJson) {
        Add-Gate -Gate "Bridge dry-run tool" -Result "FAIL" -Evidence "exit=$bridgeExit blocker=$(($bridgeText -split [Environment]::NewLine | Select-Object -First 1))" -Risk "High"
        Fail-Preflight -Reason "bridge_dry_run_tool_failed"
    }
    $accountStep = @($bridgeJson.steps | Where-Object { $_.command -eq "GET_ACCOUNT" } | Select-Object -First 1)
    $dryRunStep = @($bridgeJson.steps | Where-Object { $_.command -eq "PLACE_ORDER_DRY_RUN" } | Select-Object -First 1)
    if ($accountStep.Count -eq 0 -or -not [bool]$accountStep[0].accepted) {
        Add-Gate -Gate "GET_ACCOUNT" -Result "FAIL" -Evidence "GET_ACCOUNT not accepted" -Risk "High"
        Set-Final -Key "GET_ACCOUNT" -Value "FAIL"
        Fail-Preflight -Reason "get_account_failed"
    }
    Add-Gate -Gate "GET_ACCOUNT" -Result "PASS" -Evidence "accepted; login masked=$($accountStep[0].account_login_masked)" -Risk "Low"
    Set-Final -Key "GET_ACCOUNT" -Value "PASS"
    if (-not [bool]$accountStep[0].account_login_match) {
        Add-Gate -Gate "Account login match" -Result "FAIL" -Evidence "expected login did not match bridge account" -Risk "High"
        Set-Final -Key "ACCOUNT_LOGIN_MATCH" -Value "FAIL"
        Fail-Preflight -Reason "account_login_mismatch"
    }
    Add-Gate -Gate "Account login match" -Result "PASS" -Evidence "expected login matched bridge account" -Risk "Low"
    Set-Final -Key "ACCOUNT_LOGIN_MATCH" -Value "PASS"

    if ($dryRunStep.Count -eq 0 -or -not [bool]$dryRunStep[0].accepted -or -not [bool]$dryRunStep[0].no_real_order) {
        Add-Gate -Gate "PLACE_ORDER_DRY_RUN" -Result "FAIL" -Evidence "dry-run not accepted or no_real_order flag missing" -Risk "Critical"
        Set-Final -Key "PLACE_ORDER_DRY_RUN" -Value "FAIL"
        Fail-Preflight -Reason "place_order_dry_run_failed"
    }
    Add-Gate -Gate "PLACE_ORDER_DRY_RUN" -Result "PASS" -Evidence "simulated dry-run accepted; no_real_order=true" -Risk "Low"
    Set-Final -Key "PLACE_ORDER_DRY_RUN" -Value "PASS"

    Add-Gate -Gate "Verify worker smoke" -Result "SKIPPED_NOT_RUN" -Evidence "production API/Redis not called by this local P0 preflight" -Risk "Medium"
    Set-Final -Key "VERIFY_WORKER_SMOKE" -Value "SKIPPED"
    Add-Gate -Gate "Runtime START/STOP smoke" -Result "SKIPPED_NOT_RUN" -Evidence "live START/STOP is out of this local P0 preflight scope" -Risk "Medium"
    Set-Final -Key "START_STOP_SMOKE" -Value "SKIPPED"

    $scanRoots = @(
        $bridgeRoot,
        (Join-Path $repoRoot "runner\app\storage\active_jobs")
    )
    $secretHits = 0
    foreach ($root in $scanRoots) {
        if (-not (Test-Path -LiteralPath $root)) {
            continue
        }
        $files = @(Get-ChildItem -LiteralPath $root -Recurse -File -ErrorAction SilentlyContinue)
        foreach ($file in $files) {
            try {
                $hit = Select-String -LiteralPath $file.FullName -Pattern "MT5_DEMO_PASSWORD|api[_-]?key\s*[:=]|token\s*[:=]|secret\s*[:=]|password\s*[:=]" -ErrorAction SilentlyContinue | Select-Object -First 1
                if ($hit) {
                    $secretHits += 1
                }
            }
            catch {
                continue
            }
        }
    }
    if ($secretHits -gt 0) {
        Add-Gate -Gate "Secret scan" -Result "FAIL" -Evidence "sensitive marker hit count=$secretHits; values not printed" -Risk "Critical"
        Set-Final -Key "SECRET_SCAN" -Value "FAIL"
        Fail-Preflight -Reason "secret_scan_failed"
    }
    Add-Gate -Gate "Secret scan" -Result "PASS" -Evidence "no sensitive assignment markers in bridge folders or active_jobs" -Risk "Low"
    Set-Final -Key "SECRET_SCAN" -Value "PASS"

    Fail-Preflight -Reason "verify_worker_and_start_stop_smoke_not_passed"
}
catch {
    if ($script:Gates.Count -eq 0) {
        Add-Gate -Gate "Unhandled preflight error" -Result "FAIL" -Evidence $_.Exception.Message -Risk "High"
    }
    $script:Blocker = "unhandled_error:$($_.Exception.Message)"
    Write-PreflightOutputs -ExitCode 1
}
