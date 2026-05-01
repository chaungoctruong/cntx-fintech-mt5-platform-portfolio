param(
    [int]$WarmChartMaxBars = 500,
    [string]$ShardName = "",
    [string]$ReportSuffix = "",
    [string]$SessionShardManifestPath = ""
)

$ErrorActionPreference = "Stop"

$script = Join-Path $PSScriptRoot "OPEN_15_SLOTS_INTERACTIVE.ps1"
& $script `
    -Slots 5 `
    -WarmChartMaxBars $WarmChartMaxBars `
    -SlotIds "slot_01,slot_02,slot_03,slot_04,slot_05" `
    -ShardName $ShardName `
    -ReportSuffix $ReportSuffix `
    -SessionShardManifestPath $SessionShardManifestPath
exit $LASTEXITCODE
