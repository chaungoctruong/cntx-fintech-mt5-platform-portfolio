param(
  [string]$ServiceName = "CntxRunnerCluster",
  [string]$RepoRoot = "",
  [switch]$SkipScheduledTasks
)

$ErrorActionPreference = "Stop"

if (-not $RepoRoot) { $RepoRoot = Join-Path $PSScriptRoot ".." }
$repo = (Resolve-Path -LiteralPath $RepoRoot).Path
$nssm = Join-Path $repo "nssm-2.24\win64\nssm.exe"
$logs = Join-Path $repo "logs"

function Get-DotEnvValue([string]$Name) {
  $path = Join-Path $repo ".env"
  if (-not (Test-Path -LiteralPath $path)) { return "" }
  $line = Get-Content -LiteralPath $path | Where-Object { $_ -match "^\s*$([regex]::Escape($Name))\s*=" } | Select-Object -First 1
  if (-not $line) { return "" }
  return (($line -split "=", 2)[1]).Trim().Trim('"').Trim("'")
}

function Resolve-RepoPath([string]$PathValue) {
  if (-not $PathValue) { return "" }
  if ([System.IO.Path]::IsPathRooted($PathValue)) { return $PathValue }
  return (Join-Path $repo $PathValue)
}

if (-not (Test-Path -LiteralPath $nssm)) {
  throw "nssm.exe not found: $nssm"
}
$python = @(
  (Resolve-RepoPath $env:RUNNER_NODE_PYTHON),
  (Resolve-RepoPath (Get-DotEnvValue "RUNNER_NODE_PYTHON")),
  (Join-Path $repo ".venv\Scripts\python.exe"),
  "C:\Python312\python.exe"
) | Where-Object { $_ -and (Test-Path -LiteralPath $_) } | Select-Object -First 1
if (-not $python) {
  throw "python.exe not found. Set RUNNER_NODE_PYTHON in .env or install C:\Python312\python.exe"
}

New-Item -ItemType Directory -Force -Path $logs | Out-Null

$existing = Get-Service -Name $ServiceName -ErrorAction SilentlyContinue
if (-not $existing) {
  & $nssm install $ServiceName $python "-m runner.system_watchdog"
}

& $nssm set $ServiceName Application $python
& $nssm set $ServiceName AppDirectory $repo
& $nssm set $ServiceName AppParameters "-m runner.system_watchdog"
& $nssm set $ServiceName AppStdout (Join-Path $logs "nssm-system-watchdog.out.log")
& $nssm set $ServiceName AppStderr (Join-Path $logs "nssm-system-watchdog.err.log")
& $nssm set $ServiceName AppRotateFiles 1
& $nssm set $ServiceName AppRotateOnline 1
& $nssm set $ServiceName AppRotateBytes 10485760
& $nssm set $ServiceName AppThrottle 15000
& $nssm set $ServiceName AppRestartDelay 5000
& $nssm set $ServiceName AppNoConsole 1
& $nssm set $ServiceName DisplayName "CNTX Runner System Watchdog"
& $nssm set $ServiceName Description "Keeps Windows runner node_control alive. Does not supervise MT5 slot terminals."
& $nssm set $ServiceName Start SERVICE_AUTO_START

# Keep the service controllable. node_control is launched detached by
# runner.system_watchdog, so NSSM stopping this service only stops the watchdog.
& $nssm set $ServiceName AppStopMethodSkip 0

try {
  sc.exe failure $ServiceName reset= 86400 actions= restart/5000/restart/10000/restart/30000 | Out-Null
  sc.exe failureflag $ServiceName 1 | Out-Null
}
catch {
  Write-Warning "Could not configure SCM failure actions for ${ServiceName}: $($_.Exception.Message)"
}

Write-Host "Configured $ServiceName"
& $nssm status $ServiceName

function Set-CntxTask([string]$Name, [string]$ScriptPath, [bool]$AtStartup) {
  $action = New-ScheduledTaskAction -Execute "powershell.exe" -Argument "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$ScriptPath`""
  $principal = New-ScheduledTaskPrincipal -UserId "SYSTEM" -RunLevel Highest
  $settings = New-ScheduledTaskSettingsSet `
    -MultipleInstances IgnoreNew `
    -ExecutionTimeLimit (New-TimeSpan -Seconds 0) `
    -RestartCount 999 `
    -RestartInterval (New-TimeSpan -Minutes 1) `
    -StartWhenAvailable
  $triggers = @()
  if ($AtStartup) {
    $triggers += New-ScheduledTaskTrigger -AtStartup
  }
  $existing = Get-ScheduledTask -TaskName $Name -ErrorAction SilentlyContinue
  if ($existing) {
    if ($triggers.Count) {
      Set-ScheduledTask -TaskName $Name -Action $action -Trigger $triggers -Principal $principal -Settings $settings | Out-Null
    }
    else {
      Set-ScheduledTask -TaskName $Name -Action $action -Principal $principal -Settings $settings | Out-Null
    }
    Write-Host "Updated task $Name"
  } else {
    if ($triggers.Count) {
      Register-ScheduledTask -TaskName $Name -Action $action -Trigger $triggers -Principal $principal -Settings $settings -Force | Out-Null
    }
    else {
      Register-ScheduledTask -TaskName $Name -Action $action -Principal $principal -Settings $settings -Force | Out-Null
    }
    Write-Host "Configured task $Name"
  }
}

if (-not $SkipScheduledTasks) {
  Set-CntxTask "CntxRedisTunnelGuard" (Join-Path $repo "tools\run_redis_tunnel_guard.ps1") $true
}
