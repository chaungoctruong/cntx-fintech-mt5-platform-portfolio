param(
  [string]$ServiceName = "CntxRunnerCluster",
  [string]$RepoRoot = "C:\hatang\hethongwindownsmt5"
)

$ErrorActionPreference = "Stop"

$repo = (Resolve-Path -LiteralPath $RepoRoot).Path
$nssm = Join-Path $repo "nssm-2.24\win64\nssm.exe"
$python = Join-Path $repo ".venv\Scripts\python.exe"
$logs = Join-Path $repo "logs"

if (-not (Test-Path -LiteralPath $nssm)) {
  throw "nssm.exe not found: $nssm"
}
if (-not (Test-Path -LiteralPath $python)) {
  throw "python.exe not found: $python"
}

New-Item -ItemType Directory -Force -Path $logs | Out-Null

$existing = Get-Service -Name $ServiceName -ErrorAction SilentlyContinue
if (-not $existing) {
  & $nssm install $ServiceName $python "-m runner.system_watchdog"
}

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

Write-Host "Configured $ServiceName"
& $nssm status $ServiceName
