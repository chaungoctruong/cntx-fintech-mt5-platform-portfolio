#Requires -Version 5.1
param(
    [string]$SshExe = "$env:WINDIR\System32\OpenSSH\ssh.exe",
    [string]$KeyPath = "C:\ProgramData\CntxRunner\ssh\runner_tunnel_ed25519",
    [string]$SshUser = "root",
    [string]$SshHost = "103.90.225.53",
    [int]$LocalPort = 6380,
    [string]$RemoteHost = "127.0.0.1",
    [int]$RemotePort = 6380,
    [int]$CheckIntervalSec = 10
)

$ErrorActionPreference = "Continue"
$RepoRoot = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot "..")).Path
$LogPath = Join-Path $RepoRoot "logs\redis_tunnel_guard.log"
New-Item -ItemType Directory -Force -Path (Split-Path -Parent $LogPath) | Out-Null

function Write-GuardLog {
    param([string]$Message)
    $ts = (Get-Date).ToString("s")
    Add-Content -LiteralPath $LogPath -Value "[$ts] $Message" -Encoding UTF8
}

function Test-LocalRedisPort {
    try {
        $client = New-Object System.Net.Sockets.TcpClient
        $async = $client.BeginConnect("127.0.0.1", $LocalPort, $null, $null)
        if (-not $async.AsyncWaitHandle.WaitOne(1000, $false)) {
            $client.Close()
            return $false
        }
        $client.EndConnect($async)
        $client.Close()
        return $true
    }
    catch {
        return $false
    }
}

Write-GuardLog "redis tunnel guard starting local=127.0.0.1:${LocalPort} remote=${SshHost}:${RemoteHost}:${RemotePort}"

while ($true) {
    if (Test-LocalRedisPort) {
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
    & $SshExe @args 2>&1 | ForEach-Object {
        $line = if ($_ -is [System.Management.Automation.ErrorRecord]) { $_.Exception.Message } else { "$_" }
        Add-Content -LiteralPath $LogPath -Value $line -Encoding UTF8
    }
    Write-GuardLog "ssh tunnel exited code=$LASTEXITCODE"
    Start-Sleep -Seconds $CheckIntervalSec
}
