$ErrorActionPreference = 'Stop'
Write-Warning 'Deprecated split-stack scheduled task. Prefer START_CLUSTER_WATCHDOG.bat and cluster mode.'
$taskName = if ($env:SPIDER_ORCHESTRATOR_TASK) { $env:SPIDER_ORCHESTRATOR_TASK } else { 'SpiderOrchestrator' }
$user = $env:USERNAME
$runnerRoot = (Resolve-Path (Join-Path $PSScriptRoot '.')).Path
$repoRoot = (Resolve-Path (Join-Path $runnerRoot '..')).Path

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

function Resolve-SpiderPython {
    param(
        [string]$RepoRoot
    )
    $resolved = Resolve-SpiderPath @(
        $env:SPIDER_PYTHON,
        (Join-Path $RepoRoot '.venv\Scripts\python.exe'),
        (Join-Path $RepoRoot 'venv\Scripts\python.exe'),
        (Join-Path (Split-Path $RepoRoot -Parent) 'venv\Scripts\python.exe')
    )
    if ($resolved) {
        return $resolved
    }

    $pythonCmd = Get-Command python -ErrorAction SilentlyContinue
    if ($pythonCmd -and $pythonCmd.Source) {
        return $pythonCmd.Source
    }

    throw 'Khong tim thay python.exe. Hay set SPIDER_PYTHON hoac cai Python vao PATH.'
}

$python = Resolve-SpiderPython -RepoRoot $repoRoot
$watchdog = if ($env:SPIDER_WATCHDOG) { $env:SPIDER_WATCHDOG } else { Join-Path $runnerRoot 'watchdog.py' }
$root = $runnerRoot

if (-not (Test-Path $watchdog)) {
    throw "Khong tim thay watchdog script: $watchdog"
}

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
