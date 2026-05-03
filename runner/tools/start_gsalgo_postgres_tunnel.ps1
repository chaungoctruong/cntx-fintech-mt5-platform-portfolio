param(
    [string]$SshHost = "103.72.96.241",
    [int]$SshPort = 24700,
    [string]$SshUser = "root",
    [string]$LocalHost = "127.0.0.1",
    [int]$LocalPort = 15432,
    [string]$RemoteHost = "127.0.0.1",
    [int]$RemotePort = 6432
)

$ErrorActionPreference = "Stop"

$ssh = Get-Command ssh.exe -ErrorAction SilentlyContinue | Select-Object -First 1 -ExpandProperty Source
if (-not $ssh) {
    $portable = "C:\hatang\.runtime\PortableGit\usr\bin\ssh.exe"
    if (Test-Path -LiteralPath $portable -PathType Leaf) {
        $ssh = $portable
    }
}
if (-not $ssh) {
    throw "ssh_exe_not_found"
}

Write-Host "[GSALGO_TUNNEL] Starting SSH tunnel. Keep this window open while the runner is active."
Write-Host "[GSALGO_TUNNEL] Local endpoint: ${LocalHost}:${LocalPort}"
Write-Host "[GSALGO_TUNNEL] Remote endpoint: ${RemoteHost}:${RemotePort}"
Write-Host "[GSALGO_TUNNEL] SSH target: ${SshUser}@${SshHost}:${SshPort}"
Write-Host "[GSALGO_TUNNEL] No DB password is printed by this script."

& $ssh `
    -N `
    -o ExitOnForwardFailure=yes `
    -o ServerAliveInterval=30 `
    -o ServerAliveCountMax=3 `
    -L "${LocalHost}:${LocalPort}:${RemoteHost}:${RemotePort}" `
    -p $SshPort `
    "${SshUser}@${SshHost}"
