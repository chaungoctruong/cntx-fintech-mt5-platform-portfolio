$ErrorActionPreference = "Stop"

$RepoRoot = "C:\hatang\hethongwindownsmt5"
$Python = "C:\Python312\python.exe"
$LogDir = Join-Path $RepoRoot "logs"
$Stdout = Join-Path $LogDir "interactive_verification_guard.out.log"
$Stderr = Join-Path $LogDir "interactive_verification_guard.err.log"

New-Item -ItemType Directory -Force -Path $LogDir | Out-Null
Set-Location $RepoRoot

& $Python -m runner.app.interactive_verification_guard --poll-sec 0.5 --worker-timeout-sec 180 1>> $Stdout 2>> $Stderr
