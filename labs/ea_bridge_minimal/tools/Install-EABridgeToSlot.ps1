param(
    [Parameter(Mandatory=$true)]
    [string]$SlotPath,

    [Parameter(Mandatory=$true)]
    [string]$BridgeId
)

$ErrorActionPreference = "Stop"

$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..\..\..")).Path
$SourceEa = Join-Path $RepoRoot "labs\ea_bridge_minimal\mql5\Experts\CNTX\CNTX_EABridge_Lab.mq5"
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

Copy-Item -LiteralPath $SourceEa -Destination (Join-Path $TargetEaDir "CNTX_EABridge_Lab.mq5") -Force

[pscustomobject]@{
    SlotPath = $ResolvedSlot
    BridgeId = $BridgeId
    ExpertPath = (Join-Path $TargetEaDir "CNTX_EABridge_Lab.mq5")
    BridgeRoot = $BridgeRoot
    NextStep = "Attach Expert Advisors -> CNTX -> CNTX_EABridge_Lab to a chart; set InpBridgeId=$BridgeId"
} | ConvertTo-Json -Depth 3
