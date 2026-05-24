#Requires -Version 5.1
param(
    [string]$SshExe = "$env:WINDIR\System32\OpenSSH\ssh.exe",
    [string]$KeyPath = "C:\ProgramData\CntxRunner\ssh\runner_tunnel_ed25519",
    [string]$SshUser = "root",
    [string]$SshHost = "103.90.225.53",
    [int]$LocalPort = 6380,
    [string]$RemoteHost = "127.0.0.1",
    [int]$RemotePort = 6380,
    [int]$CheckIntervalSec = 10,
    [int]$RedisPingTimeoutMs = 1500,
    [int]$RedisFailureThreshold = 3,
    [int]$RedisAlertThresholdSec = 30,
    [string]$StatusPath = "",
    [int64]$MaxLogBytes = 5242880,
    [int]$KeepLogFiles = 5
)

$ErrorActionPreference = "Continue"
$RepoRoot = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot "..")).Path
$LogPath = Join-Path $RepoRoot "logs\redis_tunnel_guard.log"
New-Item -ItemType Directory -Force -Path (Split-Path -Parent $LogPath) | Out-Null
if (-not $StatusPath) {
    $StatusPath = Join-Path $RepoRoot "logs\redis_tunnel_guard_status.json"
}
New-Item -ItemType Directory -Force -Path (Split-Path -Parent $StatusPath) | Out-Null

function Rotate-GuardLog {
    if ($MaxLogBytes -le 0 -or -not (Test-Path -LiteralPath $LogPath)) {
        return
    }
    try {
        $item = Get-Item -LiteralPath $LogPath -ErrorAction Stop
        if ($item.Length -lt $MaxLogBytes) {
            return
        }
        for ($idx = [Math]::Max(1, $KeepLogFiles); $idx -ge 1; $idx--) {
            $from = "$LogPath.$idx"
            $to = "$LogPath.$($idx + 1)"
            if (-not (Test-Path -LiteralPath $from)) {
                continue
            }
            if ($idx -ge $KeepLogFiles) {
                Remove-Item -LiteralPath $from -Force -ErrorAction SilentlyContinue
            }
            else {
                Move-Item -LiteralPath $from -Destination $to -Force -ErrorAction SilentlyContinue
            }
        }
        Move-Item -LiteralPath $LogPath -Destination "$LogPath.1" -Force -ErrorAction Stop
    }
    catch {
        # Logging must never kill the guard.
    }
}

function Write-GuardLog {
    param([string]$Message)
    $ts = (Get-Date).ToString("s")
    Rotate-GuardLog
    Add-Content -LiteralPath $LogPath -Value "[$ts] $Message" -Encoding UTF8
}

function Write-GuardStatus {
    param(
        [string]$State,
        [string]$Reason,
        [int]$ConsecutiveFailures,
        [double]$DisconnectedSeconds = 0,
        [string]$TunnelPids = ""
    )
    try {
        $payload = [ordered]@{
            updated_at = (Get-Date).ToString("o")
            state = $State
            reason = $Reason
            consecutive_failures = $ConsecutiveFailures
            disconnected_seconds = [Math]::Round([Math]::Max(0, $DisconnectedSeconds), 1)
            local_endpoint = "127.0.0.1:${LocalPort}"
            remote_endpoint = "${SshHost}:${RemoteHost}:${RemotePort}"
            tunnel_pids = $TunnelPids
        }
        $tmp = "$StatusPath.tmp"
        $payload | ConvertTo-Json -Depth 3 -Compress | Set-Content -LiteralPath $tmp -Encoding UTF8
        Move-Item -LiteralPath $tmp -Destination $StatusPath -Force
    }
    catch {
        # Status writes are best-effort only.
    }
}

function Get-DotEnvValue {
    param([string]$Name)
    $envPath = Join-Path $RepoRoot ".env"
    if (-not (Test-Path -LiteralPath $envPath)) {
        return ""
    }
    try {
        $line = Get-Content -LiteralPath $envPath -ErrorAction Stop |
            Where-Object { $_ -match "^\s*$([regex]::Escape($Name))\s*=" } |
            Select-Object -First 1
        if (-not $line) {
            return ""
        }
        return (($line -split "=", 2)[1]).Trim().Trim('"').Trim("'")
    }
    catch {
        return ""
    }
}

function Get-RedisAuthParts {
    $password = Get-DotEnvValue "REDIS_PASSWORD"
    $username = ""
    $url = Get-DotEnvValue "BOT_COMMAND_QUEUE_REDIS_URL"
    if (-not $url) {
        $url = Get-DotEnvValue "REDIS_URL"
    }
    if ($url) {
        try {
            $uri = [Uri]$url
            if ($uri.UserInfo) {
                $parts = $uri.UserInfo.Split(":", 2)
                if ($parts.Count -eq 2) {
                    $username = [Uri]::UnescapeDataString($parts[0])
                    if (-not $password) {
                        $password = [Uri]::UnescapeDataString($parts[1])
                    }
                }
                elseif (-not $password) {
                    $password = [Uri]::UnescapeDataString($uri.UserInfo)
                }
            }
        }
        catch {
        }
    }
    return @{ Username = $username; Password = $password }
}

function New-RedisCommandBytes {
    param([string[]]$Parts)
    $encoding = [System.Text.Encoding]::UTF8
    $bytes = New-Object System.Collections.Generic.List[byte]
    $bytes.AddRange($encoding.GetBytes("*$($Parts.Count)`r`n"))
    foreach ($part in $Parts) {
        $payload = $encoding.GetBytes([string]$part)
        $bytes.AddRange($encoding.GetBytes("`$$($payload.Length)`r`n"))
        $bytes.AddRange($payload)
        $bytes.AddRange($encoding.GetBytes("`r`n"))
    }
    return $bytes.ToArray()
}

function Read-RedisLine {
    param([System.IO.Stream]$Stream)
    $buffer = New-Object System.Collections.Generic.List[byte]
    while ($true) {
        $value = $Stream.ReadByte()
        if ($value -lt 0) {
            break
        }
        if ($value -eq 10) {
            break
        }
        if ($value -ne 13) {
            $buffer.Add([byte]$value)
        }
    }
    return [System.Text.Encoding]::UTF8.GetString($buffer.ToArray())
}

function Send-RedisCommand {
    param(
        [System.IO.Stream]$Stream,
        [string[]]$Parts
    )
    $payload = New-RedisCommandBytes $Parts
    $Stream.Write($payload, 0, $payload.Length)
    $Stream.Flush()
    return Read-RedisLine $Stream
}

function Test-RedisPing {
    try {
        $client = New-Object System.Net.Sockets.TcpClient
        $async = $client.BeginConnect("127.0.0.1", $LocalPort, $null, $null)
        if (-not $async.AsyncWaitHandle.WaitOne($RedisPingTimeoutMs, $false)) {
            $client.Close()
            return @{ Ok = $false; Reason = "tcp_connect_timeout" }
        }
        $client.EndConnect($async)
        $client.ReceiveTimeout = $RedisPingTimeoutMs
        $client.SendTimeout = $RedisPingTimeoutMs
        $stream = $client.GetStream()
        $auth = Get-RedisAuthParts
        if ($auth.Password) {
            if ($auth.Username) {
                $authReply = Send-RedisCommand $stream @("AUTH", $auth.Username, $auth.Password)
            }
            else {
                $authReply = Send-RedisCommand $stream @("AUTH", $auth.Password)
            }
            if (-not ($authReply -like "+OK*")) {
                $client.Close()
                return @{ Ok = $false; Reason = "redis_auth_failed:$authReply" }
            }
        }
        $reply = Send-RedisCommand $stream @("PING")
        $client.Close()
        if ($reply -like "+PONG*") {
            return @{ Ok = $true; Reason = "pong" }
        }
        return @{ Ok = $false; Reason = "redis_ping_failed:$reply" }
    }
    catch {
        return @{ Ok = $false; Reason = "redis_ping_exception:$($_.Exception.GetType().Name)" }
    }
}

function Get-MatchingTunnelProcesses {
    $escapedKey = [regex]::Escape($KeyPath)
    $escapedTarget = [regex]::Escape("${SshUser}@${SshHost}")
    $escapedForward = [regex]::Escape("${LocalPort}:${RemoteHost}:${RemotePort}")
    Get-CimInstance Win32_Process -Filter "Name = 'ssh.exe'" -ErrorAction SilentlyContinue |
        Where-Object {
            $cmd = [string]($_.CommandLine)
            $cmd -match $escapedKey -and $cmd -match $escapedForward -and $cmd -match $escapedTarget
        }
}

function Stop-MatchingTunnelProcesses {
    param([string]$Reason)
    $procs = @(Get-MatchingTunnelProcesses)
    foreach ($proc in $procs) {
        try {
            Write-GuardLog "stopping stale ssh tunnel pid=$($proc.ProcessId) reason=$Reason"
            Stop-Process -Id $proc.ProcessId -Force -ErrorAction Stop
        }
        catch {
            Write-GuardLog "failed to stop ssh tunnel pid=$($proc.ProcessId) reason=$Reason err=$($_.Exception.Message)"
        }
    }
}

Write-GuardLog "redis tunnel guard starting local=127.0.0.1:${LocalPort} remote=${SshHost}:${RemoteHost}:${RemotePort}"

$consecutiveFailures = [Math]::Max(0, $RedisFailureThreshold - 1)
$firstFailureAt = $null
$disconnectAlerted = $false
while ($true) {
    $health = Test-RedisPing
    if ($health.Ok) {
        $consecutiveFailures = 0
        $firstFailureAt = $null
        $disconnectAlerted = $false
        $pids = (Get-MatchingTunnelProcesses | ForEach-Object { $_.ProcessId }) -join ","
        Write-GuardStatus -State "ok" -Reason $health.Reason -ConsecutiveFailures 0 -TunnelPids $pids
        Start-Sleep -Seconds $CheckIntervalSec
        continue
    }

    $consecutiveFailures += 1
    if ($null -eq $firstFailureAt) {
        $firstFailureAt = Get-Date
    }
    $disconnectedSeconds = ((Get-Date) - $firstFailureAt).TotalSeconds
    Write-GuardLog "redis health failed count=$consecutiveFailures reason=$($health.Reason)"
    Write-GuardStatus -State "degraded" -Reason $health.Reason -ConsecutiveFailures $consecutiveFailures -DisconnectedSeconds $disconnectedSeconds
    if (-not $disconnectAlerted -and $RedisAlertThresholdSec -gt 0 -and $disconnectedSeconds -ge $RedisAlertThresholdSec) {
        Write-GuardLog "redis disconnect alert threshold_sec=$RedisAlertThresholdSec disconnected_sec=$([Math]::Round($disconnectedSeconds, 1)) reason=$($health.Reason)"
        $disconnectAlerted = $true
    }
    if ($consecutiveFailures -lt [Math]::Max(1, $RedisFailureThreshold)) {
        Start-Sleep -Seconds $CheckIntervalSec
        continue
    }

    if (-not (Test-Path -LiteralPath $SshExe)) {
        Write-GuardLog "ssh exe missing: $SshExe"
        Start-Sleep -Seconds $CheckIntervalSec
        continue
    }
    if (-not (Test-Path -LiteralPath $KeyPath)) {
        Write-GuardLog "ssh key missing: $KeyPath"
        Start-Sleep -Seconds $CheckIntervalSec
        continue
    }

    Stop-MatchingTunnelProcesses -Reason $health.Reason
    Write-GuardStatus -State "restarting" -Reason $health.Reason -ConsecutiveFailures $consecutiveFailures -DisconnectedSeconds $disconnectedSeconds

    $forward = "${LocalPort}:${RemoteHost}:${RemotePort}"
    $target = "${SshUser}@${SshHost}"
    $args = @(
        "-i", $KeyPath,
        "-N",
        "-L", $forward,
        "-o", "BatchMode=yes",
        "-o", "ExitOnForwardFailure=yes",
        "-o", "ServerAliveInterval=30",
        "-o", "ServerAliveCountMax=3",
        "-o", "StrictHostKeyChecking=accept-new",
        $target
    )
    Write-GuardLog "starting ssh tunnel $forward -> $target"
    try {
        $proc = Start-Process -FilePath $SshExe -ArgumentList $args -WindowStyle Hidden -PassThru -ErrorAction Stop
        Write-GuardLog "ssh tunnel started pid=$($proc.Id)"
        $consecutiveFailures = 0
    }
    catch {
        Write-GuardLog "ssh tunnel start failed err=$($_.Exception.Message)"
    }
    Start-Sleep -Seconds $CheckIntervalSec
}
