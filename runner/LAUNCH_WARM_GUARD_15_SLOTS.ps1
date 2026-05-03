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
$guardScript = (Resolve-Path (Join-Path $runnerRoot "WARM_GUARD_15_SLOTS.ps1")).Path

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
$launchLog = Get-SuffixedPath -BasePath (Join-Path $repoRoot "logs\\warm_guard_launch.log") -Suffix $effectiveSuffix
$currentSessionId = (Get-Process -Id $PID).SessionId
if ($currentSessionId -le 0) {
    throw "CNTx labs warm guard launcher must run in an interactive session. Current session: $currentSessionId"
}

$currentPid = $PID
$existing = Get-CimInstance Win32_Process |
    Where-Object {
        [int]$_.ProcessId -ne [int]$currentPid -and
        $_.Name -eq "powershell.exe" -and
        [int]$_.SessionId -eq [int]$currentSessionId -and
        $_.CommandLine -like "*$guardScript*" -and
        $_.CommandLine -notlike "*LAUNCH_WARM_GUARD*" -and
        $_.CommandLine -like "*-Slots $Slots*" -and
        (
            [string]::IsNullOrWhiteSpace($ShardName) -or
            $_.CommandLine -like "*-ShardName $ShardName*"
        )
    } |
    Select-Object -First 1

if ($existing) {
    $parent = Split-Path $launchLog -Parent
    if (-not (Test-Path $parent)) {
        New-Item -ItemType Directory -Path $parent -Force | Out-Null
    }
    Add-Content -LiteralPath $launchLog -Value ("{0} existing pid={1}" -f (Get-Date).ToString("o"), $existing.ProcessId)
    Write-Host ("Warm guard already running pid={0}" -f $existing.ProcessId)
    exit 0
}

$argList = "-NoProfile -ExecutionPolicy Bypass -File `"$guardScript`" -Slots $Slots -WarmChartMaxBars $WarmChartMaxBars -PollSec $PollSec -VerificationWakePollSec $VerificationWakePollSec -RepairCooldownSec $RepairCooldownSec -RepairBatch $RepairBatch -StaggerSec $StaggerSec -SettleSec $SettleSec -StableSec $StableSec -FinalSettleSec $FinalSettleSec"
if (-not [string]::IsNullOrWhiteSpace($SlotIds)) {
    $argList += " -SlotIds `"$SlotIds`""
}
if (-not [string]::IsNullOrWhiteSpace($ShardName)) {
    $argList += " -ShardName `"$ShardName`""
}
if (-not [string]::IsNullOrWhiteSpace($effectiveSuffix)) {
    $argList += " -ReportSuffix `"$effectiveSuffix`""
}
if (-not [string]::IsNullOrWhiteSpace($SessionShardManifestPath)) {
    $argList += " -SessionShardManifestPath `"$SessionShardManifestPath`""
}
$parent = Split-Path $launchLog -Parent
if (-not (Test-Path $parent)) {
    New-Item -ItemType Directory -Path $parent -Force | Out-Null
}
$proc = Start-Process powershell.exe -ArgumentList $argList -WorkingDirectory $repoRoot -WindowStyle Hidden -PassThru
Add-Content -LiteralPath $launchLog -Value ("{0} started pid={1}" -f (Get-Date).ToString("o"), $proc.Id)
Write-Host ("Started warm guard pid={0}" -f $proc.Id)
