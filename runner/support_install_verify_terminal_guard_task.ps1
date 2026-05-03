param(
    [string]$TaskName = "CntxRunnerVerifyTerminalGuard",
    [double]$PollSec = 10,
    [string]$TerminalPaths = ""
)

$ErrorActionPreference = "Stop"

$user = $env:USERNAME
$runnerRoot = (Resolve-Path (Join-Path $PSScriptRoot ".")).Path
$repoRoot = (Resolve-Path (Join-Path $runnerRoot "..")).Path
$scriptPath = (Resolve-Path (Join-Path $runnerRoot "LAUNCH_VERIFY_TERMINAL_GUARD.ps1")).Path

$arguments = "-NoProfile -ExecutionPolicy Bypass -File `"$scriptPath`" -PollSec $PollSec"
if (-not [string]::IsNullOrWhiteSpace($TerminalPaths)) {
    $arguments += " -TerminalPaths `"$TerminalPaths`""
}

$action = New-ScheduledTaskAction -Execute "powershell.exe" -Argument $arguments -WorkingDirectory $repoRoot
$triggerLogon = New-ScheduledTaskTrigger -AtLogOn -User $user
$triggerLogon.Delay = "PT35S"
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable -MultipleInstances IgnoreNew
$settings.ExecutionTimeLimit = "PT0S"
$settings.RestartCount = 999
$settings.RestartInterval = "PT1M"
$settings.DisallowStartOnRemoteAppSession = $false
$settings.RunOnlyIfNetworkAvailable = $false
$principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Highest
$task = New-ScheduledTask -Action $action -Trigger $triggerLogon -Principal $principal -Settings $settings
Register-ScheduledTask -TaskName $TaskName -InputObject $task -Force | Out-Null
Write-Host "Registered task: $TaskName"
