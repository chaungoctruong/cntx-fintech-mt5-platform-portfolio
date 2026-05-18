[CmdletBinding()]
param(
    [ValidateRange(1, 50)][int]$SlotCount = 10,
    [string]$ServiceName = "CntxRunnerCluster",
    [ValidateRange(0, 300)][int]$PostStartWaitSeconds = 20,
    [ValidateRange(10, 300)][int]$ServiceTimeoutSeconds = 120,
    [switch]$SkipEaCompile,
    [switch]$NoStart,
    [switch]$NoTranscript
)
Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"
$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$EnvPath = Join-Path $RepoRoot ".env"
function Section([string]$Name) { Write-Host ""; Write-Host "== $Name ==" }
function EnvValue([string]$Name) {
    if (-not (Test-Path -LiteralPath $EnvPath)) { return "" }
    foreach ($line in Get-Content -LiteralPath $EnvPath) {
        if ($line -match "^\s*$([regex]::Escape($Name))\s*=\s*(.*)\s*$") { return $Matches[1].Trim().Trim('"').Trim("'") }
    }
    return ""
}
function Resolve-RepoPath([string]$PathValue) {
    if (-not $PathValue) { return "" }
    if ([System.IO.Path]::IsPathRooted($PathValue)) { return $PathValue }
    return (Join-Path $RepoRoot $PathValue)
}
function Assert-Admin {
    $p = [Security.Principal.WindowsPrincipal]::new([Security.Principal.WindowsIdentity]::GetCurrent())
    if (-not $p.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) { throw "Run from elevated PowerShell." }
}
function Require-File([string]$Path, [string]$Label) {
    if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) { throw "$Label missing: $Path" }
}
function Require-Dir([string]$Path, [string]$Label) {
    if (-not (Test-Path -LiteralPath $Path -PathType Container)) { throw "$Label missing: $Path" }
}
Assert-Admin
Section "Preflight"
Require-File $EnvPath ".env"
Require-File (Join-Path $RepoRoot "nssm-2.24\win64\nssm.exe") "nssm.exe"
$python = EnvValue "RUNNER_NODE_PYTHON"
if (-not $python) { $python = "C:\Python312\python.exe" }
$python = Resolve-RepoPath $python
Require-File $python "RUNNER_NODE_PYTHON"
$missing = @("REDIS_URL", "BACKEND_API_KEY", "RUNNER_MAX_SLOTS", "MT5_MAX_INSTANCES", "MAX_SLOTS") | Where-Object { -not (EnvValue $_) }
if (-not (EnvValue "NODE_ID") -and -not (EnvValue "RUNNER_ID")) { $missing += "NODE_ID or RUNNER_ID" }
if ($missing.Count -gt 0) { throw "Missing required .env keys: $($missing -join ', ')" }

$TemplateRoot = EnvValue "RUNNER_TEMPLATES_ROOT"
if (-not $TemplateRoot) { $TemplateRoot = Join-Path $RepoRoot "engineer\templates\templates" }
$TemplateRoot = Resolve-RepoPath $TemplateRoot
$SlotsRoot = EnvValue "RUNNER_SLOTS_ROOT"
if (-not $SlotsRoot) { $SlotsRoot = Join-Path $RepoRoot "engineer\slots" }
$SlotsRoot = Resolve-RepoPath $SlotsRoot
Require-Dir $TemplateRoot "MT5 template root"
Require-File (Join-Path $TemplateRoot "terminal64.exe") "MT5 template terminal"
New-Item -ItemType Directory -Force -Path $SlotsRoot, (Join-Path $RepoRoot "logs\ops") | Out-Null
Section "Create missing slot directories"
for ($i = 1; $i -le $SlotCount; $i++) {
    $slot = "slot_{0:D2}" -f $i
    $target = Join-Path $SlotsRoot $slot
    if (Test-Path -LiteralPath $target) { Write-Host "exists $slot"; continue }
    Copy-Item -LiteralPath $TemplateRoot -Destination $target -Recurse -Force
    Write-Host "created $slot"
}

Section "Create runtime directories"
$dirs = @("active_jobs", "slot_registry", "control_plane\commands", "control_plane\events", "execution_requests", "execution_responses", "execution_snapshots")
foreach ($rel in $dirs) { New-Item -ItemType Directory -Force -Path (Join-Path $RepoRoot "runner\app\storage\$rel") | Out-Null }
if (-not $SkipEaCompile) {
    Section "Compile EA bridge prebuilt"
    $mq5 = Join-Path $RepoRoot "labs\ea_bridge_minimal\mql5\Experts\CNTX\CNTX_EABridge_Lab.mq5"
    $meta = Join-Path ${env:ProgramFiles} "MetaTrader 5\MetaEditor64.exe"
    if ((Test-Path -LiteralPath $mq5) -and (Test-Path -LiteralPath $meta)) {
        $log = Join-Path $RepoRoot "logs\cntx_ea_bridge_compile.log"
        & $meta "/compile:$mq5" "/log:$log"
        if ($LASTEXITCODE -ne 0) { throw "EA compile failed exit=$LASTEXITCODE log=$log" }
        Get-Content -LiteralPath $log -Tail 5
    } else { Write-Warning "EA compile skipped: mq5 or MetaEditor64.exe not found." }
}
Section "Install/start runner"
if ($NoStart) {
    & (Join-Path $RepoRoot "scripts\install_system_watchdog_nssm.ps1") -ServiceName $ServiceName -RepoRoot $RepoRoot
} else {
    & (Join-Path $RepoRoot "scripts\restart_all.ps1") -ServiceName $ServiceName -PostStartWaitSeconds $PostStartWaitSeconds -ServiceTimeoutSeconds $ServiceTimeoutSeconds -NoTranscript:$NoTranscript
}
