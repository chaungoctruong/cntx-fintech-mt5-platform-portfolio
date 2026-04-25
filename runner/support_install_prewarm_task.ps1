param(
    [string]$TaskName = "SpiderRunnerPrewarm",
    [int]$Slots = 15,
    [int]$WarmChartMaxBars = 500,
    [string]$SlotIds = "",
    [string]$ShardName = "",
    [string]$ReportSuffix = "",
    [string]$SessionShardManifestPath = "",
    [string]$TaskNameSuffix = ""
)

$ErrorActionPreference = "Stop"

$user = $env:USERNAME
$runnerRoot = (Resolve-Path (Join-Path $PSScriptRoot ".")).Path
$repoRoot = (Resolve-Path (Join-Path $runnerRoot "..")).Path

function Resolve-SpiderPath {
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

$scriptPath = (Resolve-Path (Join-Path $runnerRoot "OPEN_15_SLOTS_INTERACTIVE.ps1")).Path
$effectiveTaskName = if ([string]::IsNullOrWhiteSpace($TaskNameSuffix)) { $TaskName } else { "$TaskName-$TaskNameSuffix" }
$arguments = "-NoProfile -ExecutionPolicy Bypass -File `"$scriptPath`" -Slots $Slots -WarmChartMaxBars $WarmChartMaxBars"
if (-not [string]::IsNullOrWhiteSpace($SlotIds)) { $arguments += " -SlotIds `"$SlotIds`"" }
if (-not [string]::IsNullOrWhiteSpace($ShardName)) { $arguments += " -ShardName `"$ShardName`"" }
if (-not [string]::IsNullOrWhiteSpace($ReportSuffix)) { $arguments += " -ReportSuffix `"$ReportSuffix`"" }
if (-not [string]::IsNullOrWhiteSpace($SessionShardManifestPath)) { $arguments += " -SessionShardManifestPath `"$SessionShardManifestPath`"" }
$action = New-ScheduledTaskAction -Execute "powershell.exe" -Argument $arguments -WorkingDirectory $repoRoot
$triggerLogon = New-ScheduledTaskTrigger -AtLogOn -User $user
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable -MultipleInstances IgnoreNew
$settings.ExecutionTimeLimit = "PT0S"
$principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Highest
$task = New-ScheduledTask -Action $action -Trigger $triggerLogon -Principal $principal -Settings $settings
Register-ScheduledTask -TaskName $effectiveTaskName -InputObject $task -Force | Out-Null
Write-Host "Registered task: $effectiveTaskName"
