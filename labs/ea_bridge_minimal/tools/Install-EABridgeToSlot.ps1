param(
    [Parameter(Mandatory=$true)]
    [string]$SlotPath,

    [Parameter(Mandatory=$true)]
    [string]$BridgeId,

    [switch]$SkipCompile
)

$ErrorActionPreference = "Stop"

$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..\..\..")).Path
$SourceMq5 = Join-Path $RepoRoot "labs\ea_bridge_minimal\mql5\Experts\CNTX\CNTX_EABridge_Lab.mq5"
$SourceEx5 = Join-Path $RepoRoot "labs\ea_bridge_minimal\mql5\Experts\CNTX\CNTX_EABridge_Lab.ex5"
$ResolvedSlot = (Resolve-Path -LiteralPath $SlotPath).Path

if (!(Test-Path -LiteralPath (Join-Path $ResolvedSlot "terminal64.exe"))) {
    throw "SlotPath does not look like an MT5 slot: $ResolvedSlot"
}

$TargetEaDir = Join-Path $ResolvedSlot "MQL5\Experts\CNTX"
$BridgeRoot = Join-Path $ResolvedSlot ("MQL5\Files\CNTXBridge\" + $BridgeId)
$Requests = Join-Path $BridgeRoot "requests"
$Responses = Join-Path $BridgeRoot "responses"

New-Item -ItemType Directory -Force -Path $TargetEaDir | Out-Null
New-Item -ItemType Directory -Force -Path $Requests | Out-Null
New-Item -ItemType Directory -Force -Path $Responses | Out-Null

if (-not $SkipCompile) {
    $meta = Join-Path ${env:ProgramFiles} "MetaTrader 5\MetaEditor64.exe"
    if (-not (Test-Path -LiteralPath $SourceMq5 -PathType Leaf)) {
        throw "EA source missing: $SourceMq5"
    }
    if (-not (Test-Path -LiteralPath $meta -PathType Leaf)) {
        throw "MetaEditor missing: $meta"
    }
    $log = Join-Path $RepoRoot "logs\ea_bridge_compile.log"
    New-Item -ItemType Directory -Force -Path (Split-Path -Parent $log) | Out-Null
    Remove-Item -LiteralPath $log -Force -ErrorAction SilentlyContinue
    $proc = Start-Process -FilePath $meta -ArgumentList @("/compile:$SourceMq5", "/log:$log") -WindowStyle Hidden -Wait -PassThru
    $clean = (Test-Path -LiteralPath $log) -and (Get-Content -LiteralPath $log -Tail 40 | Where-Object { $_ -match "Result:\s+0 errors,\s+0 warnings" } | Select-Object -First 1)
    if (-not $clean) {
        throw "EA compile was not clean. See log: $log"
    }
}

if (-not (Test-Path -LiteralPath $SourceEx5 -PathType Leaf)) {
    throw "Compiled EA missing: $SourceEx5"
}

$TargetEx5 = Join-Path $TargetEaDir "CNTX_EABridge_Lab.ex5"
$TargetMq5 = Join-Path $TargetEaDir "CNTX_EABridge_Lab.mq5"
Copy-Item -LiteralPath $SourceEx5 -Destination $TargetEx5 -Force
Remove-Item -LiteralPath $TargetMq5 -Force -ErrorAction SilentlyContinue

[pscustomobject]@{
    SlotPath = $ResolvedSlot
    BridgeId = $BridgeId
    ExpertPath = $TargetEx5
    SourceInSlot = (Test-Path -LiteralPath $TargetMq5)
    BridgeRoot = $BridgeRoot
    ProductRule = "Attach compiled CNTX_EABridge_Lab.ex5; keep .mq5 source in labs only."
    NextStep = "Attach Expert Advisors -> CNTX -> CNTX_EABridge_Lab to a chart; set InpBridgeId=$BridgeId"
} | ConvertTo-Json -Depth 3
