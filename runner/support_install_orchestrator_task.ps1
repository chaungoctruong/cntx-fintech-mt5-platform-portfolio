$ErrorActionPreference = 'Stop'
$taskName = 'SpiderOrchestrator'
$user = $env:USERNAME
$python = 'C:\he_thong_spider\venv\Scripts\python.exe'
$watchdog = 'C:\he_thong_spider\spider\spider\runner\watchdog.py'
$root = 'C:\he_thong_spider\spider\spider\runner'

$action = New-ScheduledTaskAction -Execute $python -Argument ('"{0}" --mode orchestrator' -f $watchdog) -WorkingDirectory $root
$triggerLogon = New-ScheduledTaskTrigger -AtLogOn -User $user
$triggerStartup = New-ScheduledTaskTrigger -AtStartup
$triggerStartup.Delay = 'PT45S'
$executionLimit = New-TimeSpan -Seconds 0
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable -MultipleInstances IgnoreNew -ExecutionTimeLimit $executionLimit
$settings.RestartCount = 999
$settings.RestartInterval = 'PT1M'
$settings.DisallowStartOnRemoteAppSession = $false
$settings.RunOnlyIfNetworkAvailable = $false
$settings.IdleSettings.StopOnIdleEnd = $false
$settings.IdleSettings.RestartOnIdle = $false
$principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Highest
$task = New-ScheduledTask -Action $action -Trigger @($triggerLogon, $triggerStartup) -Principal $principal -Settings $settings
Register-ScheduledTask -TaskName $taskName -InputObject $task -Force | Out-Null
