param(
    [string[]]$SlotIds = @("slot-03", "slot-02"),
    [switch]$AllEligibleSlots,
    [int]$TimeoutSec = 15,
    [int]$SingleCallTimeoutMs = 5000,
    [switch]$RelaunchSlot,
    [int]$SettleSec = 6,
    [switch]$ContinueOnFailure,
    [switch]$UseExistingEnvOnly
)

$ErrorActionPreference = "Stop"

function Read-JsonFile {
    param([Parameter(Mandatory = $true)][string]$Path)
    if (-not (Test-Path -LiteralPath $Path)) {
        return $null
    }
    return Get-Content -LiteralPath $Path -Raw | ConvertFrom-Json
}

function Get-TargetSessionId {
    $reportPath = Join-Path $PSScriptRoot "..\..\logs\warm_pool_report.json"
    $report = Read-JsonFile -Path $reportPath
    if ($null -eq $report) {
        return $null
    }
    return $report.target_session_id
}

function Get-PlainSecret {
    param([Parameter(Mandatory = $true)][securestring]$SecureValue)
    $bstr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($SecureValue)
    try {
        return [Runtime.InteropServices.Marshal]::PtrToStringBSTR($bstr)
    }
    finally {
        if ($bstr -ne [IntPtr]::Zero) {
            [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr)
        }
    }
}

function Resolve-SpiderPath {
    param([string[]]$Candidates)
    foreach ($candidate in $Candidates) {
        if ([string]::IsNullOrWhiteSpace($candidate)) {
            continue
        }
        if (Test-Path $candidate) {
            return (Resolve-Path $candidate).Path
        }
    }
    return $null
}

function Resolve-SpiderPython {
    param([Parameter(Mandatory = $true)][string]$RepoRoot)
    $candidatePaths = @(
        $env:SPIDER_PYTHON,
        (Join-Path $env:LOCALAPPDATA "Programs\Python\Python312\python.exe"),
        (Join-Path $env:LOCALAPPDATA "Programs\Python\Python311\python.exe"),
        (Join-Path $RepoRoot ".venv\Scripts\python.exe"),
        (Join-Path $RepoRoot "venv\Scripts\python.exe"),
        (Join-Path (Split-Path $RepoRoot -Parent) "venv\Scripts\python.exe")
    )
    foreach ($candidate in $candidatePaths) {
        $resolved = Resolve-SpiderPath @($candidate)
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

    throw "Khong tim thay python.exe tuong thich (>= 3.11). Hay set SPIDER_PYTHON den Python 3.11+."
}

function Get-AllEligibleParkingSlots {
    $reportPath = Join-Path $PSScriptRoot "..\..\logs\warm_pool_report.json"
    $report = Read-JsonFile -Path $reportPath
    $slotCount = 15
    if ($null -ne $report -and $report.requested_slots) {
        $slotCount = [int]$report.requested_slots
    }

    $selected = New-Object System.Collections.Generic.List[string]
    for ($i = 1; $i -le $slotCount; $i++) {
        $slotId = "slot-{0:D2}" -f $i
        $storageSlot = "slot_{0:D2}" -f $i
        $slotPath = Join-Path $PSScriptRoot "..\app\storage\slot_registry\$storageSlot.json"
        $record = Read-JsonFile -Path $slotPath
        if ($null -eq $record) {
            Write-SeedLine "[parking-seed] skip $slotId reason=missing_slot_registry"
            continue
        }
        $sticky = [string]$record.sticky_account_id
        $bindingAccount = ""
        if ($null -ne $record.binding) {
            $bindingAccount = [string]$record.binding.account_id
        }
        if ($sticky.Trim().Length -gt 0) {
            Write-SeedLine "[parking-seed] skip $slotId reason=sticky_account_id_present sticky_account_id=$sticky"
            continue
        }
        if ($bindingAccount.Trim().Length -gt 0) {
            Write-SeedLine "[parking-seed] skip $slotId reason=active_binding_present account_id=$bindingAccount"
            continue
        }
        $state = [string]$record.state
        if ($state -in @("PREPARING", "VERIFYING", "ACTIVE", "STOPPING", "REBUILDING", "BROKEN")) {
            Write-SeedLine "[parking-seed] skip $slotId reason=slot_state_$($state.ToLower())"
            continue
        }
        $selected.Add($slotId)
    }
    return $selected.ToArray()
}

function Write-SeedLine {
    param([Parameter(Mandatory = $true)][string]$Message)
    Write-Host $Message
    if (-not [string]::IsNullOrWhiteSpace($script:SeedLogPath)) {
        $parent = Split-Path $script:SeedLogPath -Parent
        if (-not (Test-Path -LiteralPath $parent)) {
            New-Item -ItemType Directory -Path $parent -Force | Out-Null
        }
        Add-Content -LiteralPath $script:SeedLogPath -Value ("{0} {1}" -f (Get-Date).ToString("o"), $Message) -Encoding UTF8
    }
}

$repoRoot = Resolve-Path (Join-Path $PSScriptRoot "..\..")
Set-Location -LiteralPath $repoRoot
$script:SeedLogPath = Join-Path $repoRoot "runner\logs\parking_seed_canary.log"
$python = Resolve-SpiderPython -RepoRoot $repoRoot

$currentSessionId = [System.Diagnostics.Process]::GetCurrentProcess().SessionId
$targetSessionId = Get-TargetSessionId
if ($null -eq $targetSessionId) {
    throw "Cannot read target_session_id from logs\warm_pool_report.json"
}
if ([int]$currentSessionId -ne [int]$targetSessionId) {
    throw "parking seed must run in interactive Session $targetSessionId; current Session is $currentSessionId"
}

$pausePath = Join-Path $repoRoot "logs\warm_guard.pause"
if (-not (Test-Path -LiteralPath $pausePath)) {
    throw "logs\warm_guard.pause is missing; keep canonical verification frozen while parking seed probes run"
}

$env:PARKING_ENABLED = "true"
$env:PARKING_LOGIN = "415572012"
$env:PARKING_SERVER = "Exness-MT5Trial14"
$env:PARKING_IS_STICKY_OWNER = "false"
$env:PARKING_ALLOW_TRADING = "false"
$env:PARKING_DISABLE_ALGO = "true"

if (-not $env:PARKING_PASSWORD) {
    if ($UseExistingEnvOnly) {
        throw "PARKING_PASSWORD is not set in this Session 2 process"
    }
    $securePassword = Read-Host -Prompt "PARKING_PASSWORD" -AsSecureString
    $env:PARKING_PASSWORD = Get-PlainSecret -SecureValue $securePassword
}

if (-not $env:PARKING_PASSWORD) {
    throw "PARKING_PASSWORD is empty"
}

if ($AllEligibleSlots) {
    $SlotIds = Get-AllEligibleParkingSlots
}

if ($SlotIds.Count -eq 0) {
    throw "no eligible slots selected for parking seed"
}

Write-SeedLine "[parking-seed] current_session=$currentSessionId target_session=$targetSessionId slots=$($SlotIds -join ',')"
Write-SeedLine "[parking-seed] password=<present> server=$env:PARKING_SERVER login=$env:PARKING_LOGIN"
Write-SeedLine "[parking-seed] python=$python"

foreach ($slotId in $SlotIds) {
    try {
        Write-SeedLine "[parking-seed] seed $slotId"
        $seedArgs = @(
            "-m", "runner.tools.mt5_parking_seed",
            "--slot-id", $slotId,
            "--timeout-sec", "$TimeoutSec",
            "--single-call-timeout-ms", "$SingleCallTimeoutMs"
        )
        if ($RelaunchSlot) {
            $seedArgs += @("--relaunch-slot", "--settle-sec", "$SettleSec")
        }
        & $python @seedArgs
        if ($LASTEXITCODE -ne 0) {
            throw "mt5_parking_seed failed for $slotId exit_code=$LASTEXITCODE"
        }

        Write-SeedLine "[parking-seed] attach probe $slotId"
        & $python -m runner.tools.mt5_attach_probe --slot-id $slotId --timeout-sec $TimeoutSec --single-call-timeout-ms $SingleCallTimeoutMs
        if ($LASTEXITCODE -ne 0) {
            throw "mt5_attach_probe failed for $slotId exit_code=$LASTEXITCODE"
        }

        $storageSlot = $slotId.ToLower().Replace("-", "_")
        $slotPath = Join-Path $repoRoot "runner\app\storage\slot_registry\$storageSlot.json"
        $record = Read-JsonFile -Path $slotPath
        if ($null -ne $record) {
            $metadata = $record.metadata
            $bindingAccount = ""
            if ($null -ne $record.binding) {
                $bindingAccount = [string]$record.binding.account_id
            }
            Write-SeedLine (
                "[parking-seed] inventory slot={0} state={1} sticky_account_id={2} active_account_id={3} parking_state={4} parking_login={5} parking_is_sticky_owner={6} parking_allow_trading={7}" -f
                $slotId,
                $record.state,
                $record.sticky_account_id,
                $bindingAccount,
                $metadata.parking_state,
                $metadata.parking_login,
                $metadata.parking_is_sticky_owner,
                $metadata.parking_allow_trading
            )
        }
    }
    catch {
        Write-SeedLine "[parking-seed] failed $slotId error=$($_.Exception.Message)"
        if (-not $ContinueOnFailure) {
            throw
        }
    }
}

Write-SeedLine "[parking-seed] completed; warm_guard.pause left in place"
