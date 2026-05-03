param(
    [double]$PollSec = 10,
    [string]$TerminalPaths = ""
)

$ErrorActionPreference = "Stop"

$runnerRoot = (Resolve-Path (Join-Path $PSScriptRoot ".")).Path
$repoRoot = (Resolve-Path (Join-Path $runnerRoot "..")).Path
$guardScript = (Resolve-Path (Join-Path $runnerRoot "VERIFY_TERMINAL_GUARD.ps1")).Path
$launchLog = Join-Path $repoRoot "logs\verify_terminal_guard_launch.log"

$currentSessionId = (Get-Process -Id $PID).SessionId
if ($currentSessionId -le 0) {
    throw "verify terminal guard launcher must run in an interactive session. Current session: $currentSessionId"
}

$currentPid = $PID
$existing = Get-CimInstance Win32_Process |
    Where-Object {
        [int]$_.ProcessId -ne [int]$currentPid -and
        $_.Name -eq "powershell.exe" -and
        [int]$_.SessionId -eq [int]$currentSessionId -and
        $_.CommandLine -like "*$guardScript*"
    } |
    Select-Object -First 1

$parent = Split-Path $launchLog -Parent
if (-not (Test-Path -LiteralPath $parent)) {
    New-Item -ItemType Directory -Path $parent -Force | Out-Null
}

if ($existing) {
    Add-Content -LiteralPath $launchLog -Value ("{0} existing pid={1}" -f (Get-Date).ToString("o"), $existing.ProcessId)
    Write-Host ("Verify terminal guard already running pid={0}" -f $existing.ProcessId)
    exit 0
}

$argList = "-NoProfile -ExecutionPolicy Bypass -File `"$guardScript`" -PollSec $PollSec"
if (-not [string]::IsNullOrWhiteSpace($TerminalPaths)) {
    $argList += " -TerminalPaths `"$TerminalPaths`""
}

$proc = Start-Process powershell.exe -ArgumentList $argList -WorkingDirectory $repoRoot -WindowStyle Hidden -PassThru
Add-Content -LiteralPath $launchLog -Value ("{0} started pid={1}" -f (Get-Date).ToString("o"), $proc.Id)
Write-Host ("Started verify terminal guard pid={0}" -f $proc.Id)
