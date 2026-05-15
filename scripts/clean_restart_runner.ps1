[CmdletBinding()]
param([ValidateRange(1,200)][int]$SlotCount=10,[string]$ServiceName="CntxRunnerCluster",[ValidateRange(0,300)][int]$PostStartWaitSeconds=18,[ValidateRange(10,300)][int]$ServiceTimeoutSeconds=120,[switch]$NoTranscript)
$ErrorActionPreference="Stop"
$RepoRoot=(Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$Storage=Join-Path $RepoRoot "runner\app\storage"
$Archive=Join-Path $RepoRoot ("logs\ops\clean_restart_{0}" -f (Get-Date -Format "yyyyMMdd_HHmmss"))
function Section([string]$Name){Write-Host "";Write-Host "== $Name =="}
function EnvValue([string]$Name){
    $p=Join-Path $RepoRoot ".env"; if(-not(Test-Path -LiteralPath $p)){return $null}
    foreach($line in Get-Content -LiteralPath $p){if($line -match "^\s*$([regex]::Escape($Name))\s*=\s*(.+?)\s*$"){return $Matches[1].Trim()}}
    return $null
}
function MoveFiles([string]$Source,[string]$Rel,[string]$Filter="*"){
    if(-not(Test-Path -LiteralPath $Source)){return 0}
    $dest=Join-Path $Archive $Rel; New-Item -ItemType Directory -Path $dest -Force|Out-Null; $n=0
    Get-ChildItem -LiteralPath $Source -File -Filter $Filter -ErrorAction SilentlyContinue|ForEach-Object{Move-Item -LiteralPath $_.FullName -Destination (Join-Path $dest $_.Name) -Force;$n++}
    return $n
}
$principal=[Security.Principal.WindowsPrincipal]::new([Security.Principal.WindowsIdentity]::GetCurrent())
if(-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)){throw "Run this script from an elevated PowerShell session."}
New-Item -ItemType Directory -Path $Archive -Force|Out-Null
Section "Stop runner"
Stop-ScheduledTask -TaskName CntxWarmSlotGuard -ErrorAction SilentlyContinue
Stop-Service -Name $ServiceName -Force -ErrorAction SilentlyContinue
Start-Sleep -Seconds 6
Section "Kill slot MT5 only"
$slotRoot=Join-Path $RepoRoot "engineer\slots"
Get-CimInstance Win32_Process -Filter "name='terminal64.exe'"|Where-Object{($_.ExecutablePath -like "$slotRoot\*\terminal64.exe") -or ($_.CommandLine -like "*$slotRoot\*")}|ForEach-Object{Write-Host "kill_slot_mt5 pid=$($_.ProcessId)";Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue}
Start-Sleep -Seconds 2
Section "Archive stale runtime"
$m=[ordered]@{}
$m.active_jobs=MoveFiles (Join-Path $Storage "active_jobs") "active_jobs"
$m.slot_unhealthy=MoveFiles (Join-Path $Storage "slot_unhealthy") "slot_unhealthy" "*.json"
$m.launch_responses=MoveFiles (Join-Path $Storage "interactive_launch_responses") "interactive_launch_responses" "*.json"
$m.verification_status=MoveFiles (Join-Path $Storage "interactive_verification_worker_status") "interactive_verification_worker_status" "*.json"
$cmdDir=Join-Path $Storage "control_plane\commands";$m.stale_dispatched_commands=0
if(Test-Path -LiteralPath $cmdDir){
    $dest=Join-Path $Archive "control_plane\commands\stale_dispatched";New-Item -ItemType Directory -Path $dest -Force|Out-Null
    Get-ChildItem -LiteralPath $cmdDir -File -Filter "*.json"|ForEach-Object{try{$p=Get-Content -LiteralPath $_.FullName -Raw|ConvertFrom-Json}catch{return};if(([string]$p.status).ToLowerInvariant() -eq "dispatched" -and $_.LastWriteTime -lt (Get-Date).AddMinutes(-5)){Move-Item -LiteralPath $_.FullName -Destination (Join-Path $dest $_.Name) -Force;$m.stale_dispatched_commands++}}
}
$evtDir=Join-Path $Storage "control_plane\events";$m.published_events=0
if(Test-Path -LiteralPath $evtDir){
    $dest=Join-Path $Archive "control_plane\events\published";New-Item -ItemType Directory -Path $dest -Force|Out-Null
    Get-ChildItem -LiteralPath $evtDir -File -Filter "*.json"|ForEach-Object{try{$p=Get-Content -LiteralPath $_.FullName -Raw|ConvertFrom-Json}catch{return};if($p.published -and $_.LastWriteTime -lt (Get-Date).AddMinutes(-2)){Move-Item -LiteralPath $_.FullName -Destination (Join-Path $dest $_.Name) -Force;$m.published_events++}}
}
$m|Format-List
Section "Reset slot registry"
$runnerId=(EnvValue "RUNNER_ID");if(-not $runnerId){$runnerId=(EnvValue "NODE_ID")};if(-not $runnerId){$runnerId="runner-win-01"}
$reg=Join-Path $Storage "slot_registry";New-Item -ItemType Directory -Path $reg -Force|Out-Null
Get-ChildItem -LiteralPath $reg -File -Filter "slot_*.json"|Where-Object{$_.BaseName -match "^slot_(\d+)$" -and [int]$Matches[1] -gt $SlotCount}|ForEach-Object{Move-Item -LiteralPath $_.FullName -Destination $Archive -Force}
for($i=1;$i -le $SlotCount;$i++){
    $slot="slot_{0:D2}" -f $i;$path=Join-Path $reg "$slot.json";$old=$null
    if(Test-Path -LiteralPath $path){try{$old=Get-Content -LiteralPath $path -Raw|ConvertFrom-Json}catch{}}
    $ver=if($old -and $old.state_version){[int]$old.state_version+1}else{1}
    ([ordered]@{slot_id=$slot;runner_id=$runnerId;runner_profile=$runnerId;state="READY";sticky_account_id="";binding=$null;worker_pid=$null;terminal_path="";last_reason="clean_restart";last_error="";failure_category="";state_version=$ver;heartbeat_at=0.0;updated_at=[double]([DateTimeOffset]::UtcNow.ToUnixTimeSeconds());metadata=@{}}|ConvertTo-Json -Depth 8)|Set-Content -LiteralPath $path -Encoding UTF8
}
Section "Restart product path"
Start-ScheduledTask -TaskName CntxWarmSlotGuard -ErrorAction SilentlyContinue
& (Join-Path $RepoRoot "scripts\restart_all.ps1") -ServiceName $ServiceName -PostStartWaitSeconds $PostStartWaitSeconds -ServiceTimeoutSeconds $ServiceTimeoutSeconds -NoTranscript:$NoTranscript
