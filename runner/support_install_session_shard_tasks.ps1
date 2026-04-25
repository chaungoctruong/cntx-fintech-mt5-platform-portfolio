param(
    [string]$ManifestPath = "",
    [int]$WarmChartMaxBars = 500,
    [string]$WeeklyRecycleTime = "05:00"
)

$ErrorActionPreference = "Stop"

$runnerRoot = (Resolve-Path (Join-Path $PSScriptRoot ".")).Path
$defaultManifestPath = Join-Path $runnerRoot "session_shards.json"
$resolvedManifestPath = if ([string]::IsNullOrWhiteSpace($ManifestPath)) { $defaultManifestPath } else { $ManifestPath }
$manifest = Get-Content -Raw $resolvedManifestPath | ConvertFrom-Json

foreach ($entry in @($manifest.shards)) {
    $name = [string]$entry.name
    $slotIds = (@($entry.slot_ids) | ForEach-Object { [string]$_ }) -join ","
    if ([string]::IsNullOrWhiteSpace($name) -or [string]::IsNullOrWhiteSpace($slotIds)) {
        continue
    }

    & (Join-Path $runnerRoot "support_install_prewarm_task.ps1") `
        -TaskNameSuffix $name `
        -ShardName $name `
        -ReportSuffix $name `
        -SessionShardManifestPath $resolvedManifestPath `
        -SlotIds $slotIds `
        -Slots (@($entry.slot_ids).Count) `
        -WarmChartMaxBars $WarmChartMaxBars

    & (Join-Path $runnerRoot "support_install_warm_guard_task.ps1") `
        -TaskNameSuffix $name `
        -ShardName $name `
        -ReportSuffix $name `
        -SessionShardManifestPath $resolvedManifestPath `
        -SlotIds $slotIds `
        -Slots (@($entry.slot_ids).Count) `
        -WarmChartMaxBars $WarmChartMaxBars

    & (Join-Path $runnerRoot "support_install_weekly_recycle_task.ps1") `
        -TaskNameSuffix $name `
        -ShardName $name `
        -ReportSuffix $name `
        -SessionShardManifestPath $resolvedManifestPath `
        -SlotIds $slotIds `
        -Slots (@($entry.slot_ids).Count) `
        -WarmChartMaxBars $WarmChartMaxBars `
        -StartTime $WeeklyRecycleTime
}

Write-Host "Installed shard task set from: $resolvedManifestPath"
