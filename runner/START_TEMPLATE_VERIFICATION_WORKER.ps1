param(
    [switch]$Foreground,
    [double]$PollSec = 0.1
)

$ErrorActionPreference = "Stop"
$RunnerDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$Root = Split-Path -Parent $RunnerDir
$VenvPython = Join-Path $Root ".venv\Scripts\python.exe"
$RuntimePython = Join-Path $Root ".runtime\Python312\python.exe"

if (Test-Path -LiteralPath $VenvPython) {
    $Python = $VenvPython
} elseif (Test-Path -LiteralPath $RuntimePython) {
    $Python = $RuntimePython
} else {
    $Python = "python"
}

$env:PYTHONUTF8 = "1"
$env:PYTHONUNBUFFERED = "1"
$env:RUNNER_VERIFICATION_USE_TEMPLATE = "1"
$env:RUNNER_TEMPLATE_VERIFICATION_WORKER_ENABLED = "1"
$env:RUNNER_TEMPLATE_VERIFICATION_NO_KILL = "1"
$env:RUNNER_VERIFICATION_SUBPROCESS_ENABLED = "0"

$WorkerArgs = @(
    "-m",
    "runner.app.template_verification_worker",
    "--poll-sec",
    ([string]$PollSec)
)

if ($Foreground) {
    & $Python @WorkerArgs
    exit $LASTEXITCODE
}

$Existing = Get-CimInstance Win32_Process -Filter "name='python.exe'" |
    Where-Object {
        ($_.CommandLine -like "*runner.app.template_verification_worker*") -and
        ($_.CommandLine -like "*$Root*")
    } |
    Select-Object -First 1

if ($Existing) {
    Write-Host "Template verification worker already running pid=$($Existing.ProcessId)"
    exit 0
}

$Process = Start-Process -FilePath $Python -ArgumentList $WorkerArgs -WorkingDirectory $Root -WindowStyle Hidden -PassThru
Write-Host "Template verification worker started pid=$($Process.Id) python=$Python"
