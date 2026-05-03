param(
    [int]$WarmChartMaxBars = 500,
    [double]$PollSec = 2,
    [double]$RepairCooldownSec = 5,
    [int]$RepairBatch = 2,
    [double]$StableSec = 5,
    [double]$VerificationWakePollSec = 0.5,
    [string]$ShardName = "",
    [string]$ReportSuffix = "",
    [string]$SessionShardManifestPath = ""
)

$ErrorActionPreference = "Stop"

$script = Join-Path $PSScriptRoot "LAUNCH_WARM_GUARD_15_SLOTS.ps1"
& $script `
    -Slots 5 `
    -WarmChartMaxBars $WarmChartMaxBars `
    -PollSec $PollSec `
    -VerificationWakePollSec $VerificationWakePollSec `
    -RepairCooldownSec $RepairCooldownSec `
    -RepairBatch $RepairBatch `
    -StableSec $StableSec `
    -SlotIds "slot_01,slot_02,slot_03,slot_04,slot_05" `
    -ShardName $ShardName `
    -ReportSuffix $ReportSuffix `
    -SessionShardManifestPath $SessionShardManifestPath
exit $LASTEXITCODE
