param(
    [int]$Slots = 15,
    [int]$WarmChartMaxBars = 500,
    [double]$PollSec = 15,
    [double]$RepairCooldownSec = 45,
    [int]$RepairBatch = 1,
    [double]$StaggerSec = 4,
    [double]$SettleSec = 8,
    [double]$StableSec = 20,
    [double]$FinalSettleSec = 20,
    [double]$VerificationWakePollSec = 0.5,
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
$sessionPolicyPath = Get-SuffixedPath -BasePath (Join-Path $repoRoot "logs\\mt5_session_policy.json") -Suffix $effectiveSuffix
$guardLogPath = Get-SuffixedPath -BasePath (Join-Path $repoRoot "logs\\warm_guard_live.log") -Suffix $effectiveSuffix
$guardPythonLogPath = Get-SuffixedPath -BasePath (Join-Path $repoRoot "logs\\warm_guard_live.python.log") -Suffix $effectiveSuffix
$minimizeScript = Join-Path $runnerRoot "MINIMIZE_MT5_SLOTS.ps1"

function Write-GuardLog {
    param(
        [string]$Message
    )
    $parent = Split-Path $guardLogPath -Parent
    if (-not (Test-Path $parent)) {
        New-Item -ItemType Directory -Path $parent -Force | Out-Null
    }
    Add-Content -LiteralPath $guardLogPath -Value ("{0} {1}" -f (Get-Date).ToString("o"), [string]$Message)
}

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

function Test-TemplateVerificationWorkerEnabled {
    $envFile = Join-Path $repoRoot ".env"
    if (-not (Test-Path $envFile)) {
        return $true
    }
    $line = Get-Content -LiteralPath $envFile -ErrorAction SilentlyContinue |
        Where-Object { $_ -match "^\s*RUNNER_TEMPLATE_VERIFICATION_WORKER_ENABLED\s*=" } |
        Select-Object -Last 1
    if ([string]::IsNullOrWhiteSpace($line)) {
        return $true
    }
    $value = (($line -split "=", 2)[1]).Trim().ToLowerInvariant()
    return -not ($value -in @("0", "false", "no", "off"))
}

function Start-TemplateVerificationWorker {
    if (-not (Test-TemplateVerificationWorkerEnabled)) {
        Write-GuardLog "template_verification_worker disabled"
        return
    }

    $existing = Get-CimInstance Win32_Process |
        Where-Object {
            ($_.Name -in @("python.exe", "pythonw.exe")) -and
            ($_.CommandLine -like "*runner.app.template_verification_worker*")
        } |
        Select-Object -First 1
    if ($existing) {
        Write-GuardLog ("template_verification_worker already_running pid={0}" -f $existing.ProcessId)
        return
    }

    $stdoutPath = Join-Path $repoRoot "logs\template_verification_worker.stdout.log"
    $stderrPath = Join-Path $repoRoot "logs\template_verification_worker.stderr.log"
    $logsParent = Split-Path $stdoutPath -Parent
    if (-not (Test-Path $logsParent)) {
        New-Item -ItemType Directory -Path $logsParent -Force | Out-Null
    }
    $proc = Start-Process `
        -FilePath $python `
        -ArgumentList @("-m", "runner.app.template_verification_worker", "--poll-sec", "0.1", "--idle-exit-sec", "0") `
        -WorkingDirectory $repoRoot `
        -WindowStyle Hidden `
        -RedirectStandardOutput $stdoutPath `
        -RedirectStandardError $stderrPath `
        -PassThru
    Write-GuardLog ("template_verification_worker started pid={0}" -f $proc.Id)
}

$python = Resolve-CntxPython -RepoRoot $repoRoot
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
Set-MT5SessionPolicy -Source "warm_guard"
Write-GuardLog ("start slots={0} poll_sec={1} verification_wake_poll_sec={2} repair_batch={3} stagger_sec={4} settle_sec={5} stable_sec={6} final_settle_sec={7}" -f $Slots, $PollSec, $VerificationWakePollSec, $RepairBatch, $StaggerSec, $SettleSec, $StableSec, $FinalSettleSec)
Start-TemplateVerificationWorker

Push-Location $repoRoot
try {
    $argList = @("-m", "runner.app.warm_slot_guard", "--slots", $Slots, "--poll-sec", $PollSec, "--verification-wake-poll-sec", $VerificationWakePollSec, "--repair-cooldown-sec", $RepairCooldownSec, "--repair-batch", $RepairBatch, "--stagger-sec", $StaggerSec, "--settle-sec", $SettleSec, "--stable-sec", $StableSec, "--final-settle-sec", $FinalSettleSec, "--attempts", 2)
    if (-not [string]::IsNullOrWhiteSpace($SlotIds)) {
        $argList += @("--slot-ids", $SlotIds)
    }
    if (-not [string]::IsNullOrWhiteSpace($ShardName)) {
        $argList += @("--shard-name", $ShardName)
    }
    if (-not [string]::IsNullOrWhiteSpace($effectiveSuffix)) {
        $argList += @("--report-suffix", $effectiveSuffix)
    }
    $previousErrorActionPreference = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    & $python @argList *>> $guardPythonLogPath
    $exitCode = $LASTEXITCODE
    $ErrorActionPreference = $previousErrorActionPreference
    Write-GuardLog ("python_exit={0}" -f $exitCode)
    if ($exitCode -ne 0) {
        throw "warm_guard_python_failed:$exitCode"
    }
    if (Test-Path $minimizeScript) {
        $minimizeArgs = @{
            Slots = $Slots
            SlotsRoot = (Join-Path $repoRoot "engineer\slots")
        }
        if (-not [string]::IsNullOrWhiteSpace($SlotIds)) {
            $minimizeArgs["SlotIds"] = $SlotIds
        }
        & $minimizeScript @minimizeArgs *>> $guardPythonLogPath
    }
}
catch {
    $detail = ($_ | Out-String).Trim()
    if (-not [string]::IsNullOrWhiteSpace($PSItem.ScriptStackTrace)) {
        $detail = "{0}`nSTACK:`n{1}" -f $detail, $PSItem.ScriptStackTrace
    }
    Write-GuardLog ("fatal {0}" -f $detail)
    throw
}
finally {
    Pop-Location
}
