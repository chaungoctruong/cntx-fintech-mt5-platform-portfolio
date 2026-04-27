param(
    [int]$Slots = 10,
    [int]$WarmChartMaxBars = 500,
    [double]$PollSec = 5,
    [double]$RepairCooldownSec = 15,
    [int]$RepairBatch = 10,
    [double]$StableSec = 10,
    [double]$VerificationWakePollSec = 0.1
)

$ErrorActionPreference = "Stop"

$runnerRoot = (Resolve-Path (Join-Path $PSScriptRoot ".")).Path
$launcher = (Resolve-Path (Join-Path $runnerRoot "LAUNCH_WARM_GUARD_15_SLOTS.ps1")).Path

$sessionId = [System.Diagnostics.Process]::GetCurrentProcess().SessionId
if ($sessionId -le 0) {
    throw "Demo warm guard must be launched from an interactive Windows session. Current session: $sessionId"
}

$env:MT5_DEMO_TEMPLATE_LOGIN_MODE = "1"
$env:MT5_WARM_SERVER = "Exness-MT5Trial14"
$env:CONFIG_INI_EXPERTS_ENABLE = "1"
$env:MT5_WARM_EXPERTS_ENABLE = "1"
$env:MT5_WARM_MINIMAL_UI_ENABLED = "1"
$env:MT5_WARM_CHART_MAX_BARS = [string]$WarmChartMaxBars

& $launcher `
    -Slots $Slots `
    -WarmChartMaxBars $WarmChartMaxBars `
    -PollSec $PollSec `
    -VerificationWakePollSec $VerificationWakePollSec `
    -RepairCooldownSec $RepairCooldownSec `
    -RepairBatch $RepairBatch `
    -StableSec $StableSec
