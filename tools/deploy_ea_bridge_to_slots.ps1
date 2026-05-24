param(
    [string]$RepoRoot = "",
    [string]$SlotsRoot = "",
    [string]$SourceMq5 = "",
    [string]$SourceEx5 = "",
    [string]$MetaEditorPath = "",
    [switch]$SkipCompile
)

$ErrorActionPreference = "Stop"

function Resolve-StrictPath([string]$PathValue) {
    return (Resolve-Path -LiteralPath $PathValue).Path
}

function Assert-ChildPath([string]$Child, [string]$Parent, [string]$Label) {
    $childFull = [System.IO.Path]::GetFullPath($Child)
    $parentFull = [System.IO.Path]::GetFullPath($Parent).TrimEnd('\') + '\'
    if (-not $childFull.StartsWith($parentFull, [System.StringComparison]::OrdinalIgnoreCase)) {
        throw "$Label is outside expected parent: $childFull"
    }
}

function Assert-CleanCompileLog([string]$LogPath) {
    if (-not (Test-Path -LiteralPath $LogPath -PathType Leaf)) {
        throw "MetaEditor did not create compile log: $LogPath"
    }
    $tail = Get-Content -LiteralPath $LogPath -Tail 40 -ErrorAction Stop
    $clean = $tail | Where-Object { $_ -match "Result:\s+0 errors,\s+0 warnings" } | Select-Object -First 1
    if (-not $clean) {
        throw "EA compile was not clean. See log: $LogPath"
    }
}

if (-not $RepoRoot) {
    $RepoRoot = Join-Path $PSScriptRoot ".."
}
$RepoRoot = Resolve-StrictPath $RepoRoot

if (-not $SlotsRoot) {
    $SlotsRoot = Join-Path $RepoRoot "engineer\slots"
}
if (-not $SourceMq5) {
    $SourceMq5 = Join-Path $RepoRoot "labs\ea_bridge_minimal\mql5\Experts\CNTX\CNTX_EABridge_Lab.mq5"
}
if (-not $SourceEx5) {
    $SourceEx5 = Join-Path $RepoRoot "labs\ea_bridge_minimal\mql5\Experts\CNTX\CNTX_EABridge_Lab.ex5"
}
if (-not $MetaEditorPath) {
    $MetaEditorPath = Join-Path ${env:ProgramFiles} "MetaTrader 5\MetaEditor64.exe"
}

$SlotsRoot = Resolve-StrictPath $SlotsRoot
Assert-ChildPath $SlotsRoot $RepoRoot "SlotsRoot"

if (-not $SkipCompile) {
    if (-not (Test-Path -LiteralPath $SourceMq5 -PathType Leaf)) {
        throw "EA source missing: $SourceMq5"
    }
    if (-not (Test-Path -LiteralPath $MetaEditorPath -PathType Leaf)) {
        throw "MetaEditor missing: $MetaEditorPath"
    }
    $logDir = Join-Path $RepoRoot "logs"
    New-Item -ItemType Directory -Force -Path $logDir | Out-Null
    $compileLog = Join-Path $logDir "ea_bridge_compile.log"
    Remove-Item -LiteralPath $compileLog -Force -ErrorAction SilentlyContinue
    $proc = Start-Process -FilePath $MetaEditorPath -ArgumentList @("/compile:$SourceMq5", "/log:$compileLog") -WindowStyle Hidden -PassThru -Wait
    Assert-CleanCompileLog $compileLog
}

if (-not (Test-Path -LiteralPath $SourceEx5 -PathType Leaf)) {
    throw "Compiled EA missing: $SourceEx5"
}

$slots = Get-ChildItem -LiteralPath $SlotsRoot -Directory -Filter "slot_*" | Sort-Object Name
if ($slots.Count -eq 0) {
    throw "No slot_* directories found under $SlotsRoot"
}

$deployed = @()
foreach ($slot in $slots) {
    Assert-ChildPath $slot.FullName $SlotsRoot "Slot"
    $targetDir = Join-Path $slot.FullName "MQL5\Experts\CNTX"
    New-Item -ItemType Directory -Force -Path $targetDir | Out-Null

    $targetEx5 = Join-Path $targetDir "CNTX_EABridge_Lab.ex5"
    $targetMq5 = Join-Path $targetDir "CNTX_EABridge_Lab.mq5"
    Copy-Item -LiteralPath $SourceEx5 -Destination $targetEx5 -Force
    Remove-Item -LiteralPath $targetMq5 -Force -ErrorAction SilentlyContinue

    if (Test-Path -LiteralPath $targetMq5) {
        throw "Product slot still contains EA source after deploy: $targetMq5"
    }
    $item = Get-Item -LiteralPath $targetEx5
    $deployed += [pscustomobject]@{
        slot = $slot.Name
        ex5 = $targetEx5
        bytes = $item.Length
        updated_at = $item.LastWriteTime.ToString("s")
        mq5_removed = -not (Test-Path -LiteralPath $targetMq5)
    }
}

[pscustomobject]@{
    ok = $true
    repo_root = $RepoRoot
    slots_root = $SlotsRoot
    source_ex5 = (Resolve-StrictPath $SourceEx5)
    compiled = -not $SkipCompile
    slots_deployed = $deployed.Count
    product_rule = "labs keeps .mq5 source; production slots receive CNTX_EABridge_Lab.ex5 only"
    deployed = $deployed
} | ConvertTo-Json -Depth 5
