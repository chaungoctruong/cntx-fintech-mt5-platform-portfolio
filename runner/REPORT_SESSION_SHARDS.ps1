param(
    [string]$SessionShardManifestPath = ""
)

$ErrorActionPreference = "Stop"

$runnerRoot = (Resolve-Path (Join-Path $PSScriptRoot ".")).Path
$repoRoot = (Resolve-Path (Join-Path $runnerRoot "..")).Path
$manifestPath = if ([string]::IsNullOrWhiteSpace($SessionShardManifestPath)) {
    Join-Path $runnerRoot "session_shards.json"
} else {
    $SessionShardManifestPath
}

Push-Location $repoRoot
try {
    python -m runner.app.session_shard_report --manifest-path $manifestPath --pretty
}
finally {
    Pop-Location
}
