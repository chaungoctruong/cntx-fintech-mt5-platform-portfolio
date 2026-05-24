[CmdletBinding()]
param(
    [string]$RepoRoot = "",
    [string]$Reason = "operator_code_reload",
    [ValidateRange(0, 300)][int]$DrainGraceSeconds = 3,
    [switch]$Wait,
    [ValidateRange(5, 600)][int]$TimeoutSeconds = 120
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

if (-not $RepoRoot) {
    $RepoRoot = Join-Path $PSScriptRoot ".."
}
$repo = (Resolve-Path -LiteralPath $RepoRoot).Path
$reloadDir = Join-Path $repo "runner\app\storage\code_reload"
$requestPath = Join-Path $reloadDir "runner_code_reload.request.json"
$statePath = Join-Path $reloadDir "runner_code_reload.state.json"
New-Item -ItemType Directory -Path $reloadDir -Force | Out-Null

function Get-GitSha {
    $portableGit = Join-Path $repo "tools\PortableGit\bin\git.exe"
    $git = if (Test-Path -LiteralPath $portableGit) { $portableGit } else { "git" }
    try {
        return (& $git -C $repo rev-parse --short=12 HEAD 2>$null).Trim()
    } catch {
        return ""
    }
}

$requestId = [guid]::NewGuid().ToString("N")
$payload = [ordered]@{
    request_id = $requestId
    reason = $Reason
    requested_at = [DateTimeOffset]::UtcNow.ToString("o")
    requested_by = "$env:USERNAME@$env:COMPUTERNAME"
    repo_root = $repo
    git_sha = Get-GitSha
    drain_grace_sec = $DrainGraceSeconds
    action = "restart_node_control_only"
    mt5_terminals_left_untouched = $true
}

$tmp = "$requestPath.$PID.tmp"
$payload | ConvertTo-Json -Depth 8 | Set-Content -LiteralPath $tmp -Encoding UTF8
Move-Item -LiteralPath $tmp -Destination $requestPath -Force

Write-Host "requested_runner_code_reload request_id=$requestId"
Write-Host "request_path=$requestPath"
Write-Host "watchdog_action=restart_node_control_only"
Write-Host "mt5_terminals_left_untouched=true"

if (-not $Wait) {
    return
}

$deadline = (Get-Date).AddSeconds($TimeoutSeconds)
do {
    if (Test-Path -LiteralPath $statePath) {
        try {
            $state = Get-Content -LiteralPath $statePath -Raw | ConvertFrom-Json
            if ([string]$state.last_request_id -eq $requestId) {
                if ($state.last_ok) {
                    Write-Host "reload_processed=true"
                    Write-Host "processed_at=$($state.last_processed_at)"
                    return
                }
                throw "reload failed: $($state.last_error)"
            }
        } catch {
            if ((Get-Date) -ge $deadline) { throw }
        }
    }
    Start-Sleep -Seconds 2
} while ((Get-Date) -lt $deadline)

throw "Timed out waiting for runner code reload request to be processed: $requestId"
