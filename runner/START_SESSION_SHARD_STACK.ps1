param(
    [Parameter(Mandatory = $true)]
    [string]$ShardName,
    [string]$SessionShardManifestPath = "",
    [int]$WarmChartMaxBars = 500
)

$ErrorActionPreference = "Stop"

$runnerRoot = (Resolve-Path (Join-Path $PSScriptRoot ".")).Path
$manifestPath = if ([string]::IsNullOrWhiteSpace($SessionShardManifestPath)) {
    Join-Path $runnerRoot "session_shards.json"
} else {
    $SessionShardManifestPath
}

$prewarmScript = Join-Path $runnerRoot "OPEN_15_SLOTS_INTERACTIVE.ps1"
$guardScript = Join-Path $runnerRoot "LAUNCH_WARM_GUARD_15_SLOTS.ps1"

& $prewarmScript `
    -ShardName $ShardName `
    -ReportSuffix $ShardName `
    -SessionShardManifestPath $manifestPath `
    -WarmChartMaxBars $WarmChartMaxBars

& $guardScript `
    -ShardName $ShardName `
    -ReportSuffix $ShardName `
    -SessionShardManifestPath $manifestPath `
    -WarmChartMaxBars $WarmChartMaxBars

Write-Host "Session shard stack started: $ShardName"
