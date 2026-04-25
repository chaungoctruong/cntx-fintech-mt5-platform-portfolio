param(
    [string]$TaskName = "SpiderRunnerWarmGuard",
    [int]$Slots = 15,
    [double]$PollSec = 15,
    [double]$RepairCooldownSec = 45,
    [int]$RepairBatch = 1,
    [int]$WarmChartMaxBars = 500,
    [double]$StableSec = 20,
    [double]$VerificationWakePollSec = 0.5,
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

$scriptPath = (Resolve-Path (Join-Path $runnerRoot "LAUNCH_WARM_GUARD_15_SLOTS.ps1")).Path
$effectiveTaskName = if ([string]::IsNullOrWhiteSpace($TaskNameSuffix)) { $TaskName } else { "$TaskName-$TaskNameSuffix" }
$arguments = "-NoProfile -ExecutionPolicy Bypass -File `"$scriptPath`" -Slots $Slots -WarmChartMaxBars $WarmChartMaxBars -PollSec $PollSec -VerificationWakePollSec $VerificationWakePollSec -RepairCooldownSec $RepairCooldownSec -RepairBatch $RepairBatch -StableSec $StableSec"
if (-not [string]::IsNullOrWhiteSpace($SlotIds)) { $arguments += " -SlotIds `"$SlotIds`"" }
if (-not [string]::IsNullOrWhiteSpace($ShardName)) { $arguments += " -ShardName `"$ShardName`"" }
if (-not [string]::IsNullOrWhiteSpace($ReportSuffix)) { $arguments += " -ReportSuffix `"$ReportSuffix`"" }
if (-not [string]::IsNullOrWhiteSpace($SessionShardManifestPath)) { $arguments += " -SessionShardManifestPath `"$SessionShardManifestPath`"" }
$action = New-ScheduledTaskAction -Execute "powershell.exe" -Argument $arguments -WorkingDirectory $repoRoot
$triggerLogon = New-ScheduledTaskTrigger -AtLogOn -User $user
$triggerLogon.Delay = "PT30S"
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable -MultipleInstances IgnoreNew
$settings.ExecutionTimeLimit = "PT0S"
$settings.RestartCount = 999
$settings.RestartInterval = "PT1M"
$settings.DisallowStartOnRemoteAppSession = $false
$settings.RunOnlyIfNetworkAvailable = $false
$principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Highest
$task = New-ScheduledTask -Action $action -Trigger $triggerLogon -Principal $principal -Settings $settings
Register-ScheduledTask -TaskName $effectiveTaskName -InputObject $task -Force | Out-Null
Write-Host "Registered task: $effectiveTaskName"
