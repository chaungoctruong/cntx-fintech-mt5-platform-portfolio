param(
  [Parameter(Mandatory = $true)]
  [string]$SlotPath,

  [Parameter(Mandatory = $true)]
  [string]$BridgeId,

  [string]$Symbol = "EURUSD.G",
  [string]$Period = "H1",
  [int]$PollMs = 250,
  [int]$HeartbeatSec = 1,
  [int]$TargetSessionId = 1,
  [switch]$NoSchedule
)

$ErrorActionPreference = "Stop"

function Resolve-FullPath([string]$Path) {
  return [System.IO.Path]::GetFullPath($Path)
}

$slot = Resolve-FullPath $SlotPath
$terminal = Join-Path $slot "terminal64.exe"
$configDir = Join-Path $slot "Config"
$presetDir = Join-Path $slot "MQL5\Presets"
$configPath = Join-Path $configDir "cntx_ea_bridge_start.ini"
$presetPath = Join-Path $presetDir "CNTX_EABridge_Lab.set"

if (-not (Test-Path -LiteralPath $terminal)) {
  throw "terminal64.exe not found: $terminal"
}

New-Item -ItemType Directory -Force -Path $configDir, $presetDir | Out-Null

$preset = @"
InpBridgeId=$BridgeId
InpPollMs=$PollMs
InpHeartbeatSec=$HeartbeatSec
"@
[System.IO.File]::WriteAllText($presetPath, $preset, [System.Text.Encoding]::ASCII)

$config = @"
[Experts]
Enabled=1
AllowLiveTrading=0
AllowDllImport=0

[StartUp]
Expert=CNTX\CNTX_EABridge_Lab
ExpertParameters=CNTX_EABridge_Lab.set
Symbol=$Symbol
Period=$Period
"@
[System.IO.File]::WriteAllText($configPath, $config, [System.Text.Encoding]::ASCII)

$currentSession = (Get-Process -Id $PID).SessionId
$scriptPath = $MyInvocation.MyCommand.Path

if (-not $NoSchedule -and $currentSession -ne $TargetSessionId) {
  $taskName = "CntxEABridgeStart_$([Guid]::NewGuid().ToString('N'))"
  $quotedScript = '"' + $scriptPath + '"'
  $quotedSlot = '"' + $slot + '"'
  $taskArgs = "-NoProfile -ExecutionPolicy Bypass -File $quotedScript -SlotPath $quotedSlot -BridgeId `"$BridgeId`" -Symbol `"$Symbol`" -Period `"$Period`" -PollMs $PollMs -HeartbeatSec $HeartbeatSec -TargetSessionId $TargetSessionId -NoSchedule"
  $action = New-ScheduledTaskAction -Execute "powershell.exe" -Argument $taskArgs -WorkingDirectory (Split-Path -Parent $scriptPath)
  $trigger = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1)
  $userId = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
  $principal = New-ScheduledTaskPrincipal -UserId $userId -LogonType Interactive -RunLevel Highest
  Register-ScheduledTask -TaskName $taskName -Action $action -Trigger $trigger -Principal $principal -Force | Out-Null
  Start-ScheduledTask -TaskName $taskName
  Start-Sleep -Seconds 3
  Unregister-ScheduledTask -TaskName $taskName -Confirm:$false
  Write-Host "scheduled_start_requested session=$TargetSessionId slot=$slot config=$configPath preset=$presetPath"
  exit 0
}

$args = @("/portable", "/config:$configPath", "/nobanner")
Start-Process -FilePath $terminal -ArgumentList $args -WorkingDirectory $slot | Out-Null
Write-Host "terminal_start_requested session=$currentSession slot=$slot config=$configPath preset=$presetPath symbol=$Symbol period=$Period"
