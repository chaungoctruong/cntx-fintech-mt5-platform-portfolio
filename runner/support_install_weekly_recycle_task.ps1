param(
    [string]$TaskName = "SpiderRunnerWeeklyRecycle",
    [int]$Slots = 15,
    [string]$StartTime = "05:00",
    [string[]]$DaysOfWeek = @("Saturday", "Sunday"),
    [int]$WarmChartMaxBars = 500,
    [string]$SlotIds = "",
    [string]$ShardName = "",
    [string]$ReportSuffix = "",
    [string]$SessionShardManifestPath = "",
    [string]$TaskNameSuffix = ""
)

$ErrorActionPreference = "Stop"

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

$scriptPath = (Resolve-Path (Join-Path $runnerRoot "WEEKLY_RECYCLE_15_SLOTS.ps1")).Path
$effectiveTaskName = if ([string]::IsNullOrWhiteSpace($TaskNameSuffix)) { $TaskName } else { "$TaskName-$TaskNameSuffix" }
$arguments = "-NoProfile -ExecutionPolicy Bypass -File `"$scriptPath`" -Slots $Slots -WarmChartMaxBars $WarmChartMaxBars"
if (-not [string]::IsNullOrWhiteSpace($SlotIds)) { $arguments += " -SlotIds `"$SlotIds`"" }
if (-not [string]::IsNullOrWhiteSpace($ShardName)) { $arguments += " -ShardName `"$ShardName`"" }
if (-not [string]::IsNullOrWhiteSpace($ReportSuffix)) { $arguments += " -ReportSuffix `"$ReportSuffix`"" }
if (-not [string]::IsNullOrWhiteSpace($SessionShardManifestPath)) { $arguments += " -SessionShardManifestPath `"$SessionShardManifestPath`"" }
$action = New-ScheduledTaskAction -Execute "powershell.exe" -Argument $arguments -WorkingDirectory $repoRoot
$trigger = New-ScheduledTaskTrigger -Weekly -DaysOfWeek $DaysOfWeek -At $StartTime
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable -MultipleInstances IgnoreNew
$settings.ExecutionTimeLimit = "PT0S"
$principal = New-ScheduledTaskPrincipal -UserId $env:USERNAME -LogonType Interactive -RunLevel Highest
$task = New-ScheduledTask -Action $action -Trigger $trigger -Principal $principal -Settings $settings
Register-ScheduledTask -TaskName $effectiveTaskName -InputObject $task -Force | Out-Null
Write-Host "Registered task: $effectiveTaskName"
