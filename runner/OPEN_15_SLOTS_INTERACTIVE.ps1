param(
    [int]$Slots = 15,
    [int]$WarmChartMaxBars = 500,
    [string]$SlotIds = "",
    [string]$ShardName = "",
    [string]$ReportSuffix = "",
    [string]$SessionShardManifestPath = ""
)

$ErrorActionPreference = "Stop"

$runnerRoot = (Resolve-Path (Join-Path $PSScriptRoot ".")).Path
$repoRoot = (Resolve-Path (Join-Path $runnerRoot "..")).Path

function Get-EffectiveShardSuffix {
    $raw = if (-not [string]::IsNullOrWhiteSpace($ReportSuffix)) { $ReportSuffix } else { $ShardName }
    $value = [string]$raw
    $value = $value.Trim().ToLowerInvariant()
    if ([string]::IsNullOrWhiteSpace($value)) {
        return ""
    }
    $value = [regex]::Replace($value, "[^a-z0-9._-]+", "-")
    $value = [regex]::Replace($value, "-{2,}", "-").Trim('.','_','-')
    return $value
}

function Get-SuffixedPath {
    param(
        [string]$BasePath,
        [string]$Suffix
    )
    if ([string]::IsNullOrWhiteSpace($Suffix)) {
        return $BasePath
    }
    $directory = Split-Path $BasePath -Parent
    $leaf = Split-Path $BasePath -Leaf
    $extension = [System.IO.Path]::GetExtension($leaf)
    $name = [System.IO.Path]::GetFileNameWithoutExtension($leaf)
    if ([string]::IsNullOrWhiteSpace($extension)) {
        return (Join-Path $directory ("{0}.{1}" -f $leaf, $Suffix))
    }
    return (Join-Path $directory ("{0}.{1}{2}" -f $name, $Suffix, $extension))
}

$effectiveSuffix = Get-EffectiveShardSuffix
$pausePath = Get-SuffixedPath -BasePath (Join-Path $repoRoot "logs\\warm_guard.pause") -Suffix $effectiveSuffix
$sessionPolicyPath = Get-SuffixedPath -BasePath (Join-Path $repoRoot "logs\\mt5_session_policy.json") -Suffix $effectiveSuffix

function Resolve-CntxPath {
    param(
        [string[]]$Candidates
    )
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

function Resolve-CntxPython {
    param(
        [string]$RepoRoot
    )
    $candidatePaths = @(
        $env:CNTX_PYTHON,
        (Join-Path $RepoRoot ".venv\\Scripts\\python.exe"),
        (Join-Path $RepoRoot "venv\\Scripts\\python.exe"),
        (Join-Path (Split-Path $RepoRoot -Parent) "venv\\Scripts\\python.exe"),
        (Join-Path $env:LOCALAPPDATA "Programs\\Python\\Python312\\python.exe"),
        (Join-Path $env:LOCALAPPDATA "Programs\\Python\\Python311\\python.exe")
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

    throw "Khong tim thay python.exe tuong thich (>= 3.11). Hay set CNTX_PYTHON den Python 3.11+."
}

function Set-WarmGuardPause {
    param(
        [string]$Reason
    )
    $parent = Split-Path $pausePath -Parent
    if (-not (Test-Path $parent)) {
        New-Item -ItemType Directory -Path $parent -Force | Out-Null
    }
    $payload = @{
        reason = $Reason
        pid = $PID
        created_at = (Get-Date).ToString("o")
    } | ConvertTo-Json -Compress
    Set-Content -LiteralPath $pausePath -Value $payload -Encoding UTF8
}

function Clear-WarmGuardPause {
    if (Test-Path $pausePath) {
        Remove-Item -LiteralPath $pausePath -Force -ErrorAction SilentlyContinue
    }
}

function Set-MT5SessionPolicy {
    param(
        [string]$Source
    )
    $sessionId = (Get-Process -Id $PID).SessionId
    if ($sessionId -le 0) {
        throw "CNTx labs yeu cau MT5 warm pool chi duoc chay trong interactive session > 0. Session hien tai: $sessionId"
    }
    $env:CNTX_MT5_TARGET_SESSION_ID = [string]$sessionId
    $parent = Split-Path $sessionPolicyPath -Parent
    if (-not (Test-Path $parent)) {
        New-Item -ItemType Directory -Path $parent -Force | Out-Null
    }
    $payload = @{
        target_session_id = $sessionId
        source = $Source
        pid = $PID
        created_at = (Get-Date).ToString("o")
    } | ConvertTo-Json -Compress
    Set-Content -LiteralPath $sessionPolicyPath -Value $payload -Encoding UTF8
}

$python = Resolve-SpiderPython -RepoRoot $repoRoot
$env:MT5_WARM_SEED_ACCOUNT_ENABLED = "1"
$env:MT5_DEMO_TEMPLATE_LOGIN_MODE = "1"
$env:MT5_WARM_REJECT_NETTING_ACCOUNT = "1"
$env:MT5_WARM_MINIMAL_UI_ENABLED = "1"
$env:MT5_WARM_CHART_MAX_BARS = [string]$WarmChartMaxBars
$env:MT5_WARM_OBSERVATION_UI_ENABLED = "0"
if (-not [string]::IsNullOrWhiteSpace($ShardName)) {
    $env:SESSION_SHARD_ID = $ShardName
    $env:CNTX_MT5_SHARD_NAME = $ShardName
}
if (-not [string]::IsNullOrWhiteSpace($effectiveSuffix)) {
    $env:CNTX_MT5_REPORT_SUFFIX = $effectiveSuffix
}
if (-not [string]::IsNullOrWhiteSpace($SessionShardManifestPath)) {
    $env:SESSION_SHARD_MANIFEST_PATH = $SessionShardManifestPath
}
Set-MT5SessionPolicy -Source "interactive_prewarm"

Push-Location $repoRoot
try {
    Set-WarmGuardPause -Reason "interactive_prewarm"
    $argList = @("-m", "runner.app.interactive_prewarm", "--slots", $Slots, "--stagger-sec", 4, "--settle-sec", 8, "--stable-sec", 10, "--final-settle-sec", 20, "--attempts", 2)
    if (-not [string]::IsNullOrWhiteSpace($SlotIds)) {
        $argList += @("--slot-ids", $SlotIds)
    }
    if (-not [string]::IsNullOrWhiteSpace($ShardName)) {
        $argList += @("--shard-name", $ShardName)
    }
    if (-not [string]::IsNullOrWhiteSpace($effectiveSuffix)) {
        $argList += @("--report-suffix", $effectiveSuffix)
    }
    & $python @argList
}
finally {
    Clear-WarmGuardPause
    Pop-Location
}

$slotsRoot = Join-Path $repoRoot "engineer\slots"
$minimizeScript = Join-Path $runnerRoot "MINIMIZE_MT5_SLOTS.ps1"
if (Test-Path $minimizeScript) {
    $minimizeArgs = @{
        Slots = $Slots
        SlotsRoot = $slotsRoot
    }
    if (-not [string]::IsNullOrWhiteSpace($SlotIds)) {
        $minimizeArgs["SlotIds"] = $SlotIds
    }
    & $minimizeScript @minimizeArgs
}
Write-Host ""
Write-Host "Current runner-owned MT5 terminals:"
Get-CimInstance Win32_Process |
    Where-Object { $_.Name -eq "terminal64.exe" -and $_.ExecutablePath -like "$slotsRoot*" } |
    Sort-Object ExecutablePath |
    ForEach-Object {
        Write-Host (" - pid={0} path={1}" -f $_.ProcessId, $_.ExecutablePath)
    }
