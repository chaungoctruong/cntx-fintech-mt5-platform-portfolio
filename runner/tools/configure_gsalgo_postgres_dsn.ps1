param(
    [string]$EnvPath = "C:\hatang\.env",
    [string]$Dsn = "",
    [string]$HostName = "",
    [int]$Port = 5432,
    [string]$Database = "gsalgo",
    [string]$Username = "",
    [switch]$AllowLocalhost,
    [switch]$RequireTcpConnect,
    [switch]$ValidateOnly
)

$ErrorActionPreference = "Stop"

# LEGACY/DEV ONLY:
# Product Windows runners use GsAlgo state.mode=backend_api and talk to the
# Linux control-plane API. Do not use this helper for production VPS go-live
# unless an explicit direct-PostgreSQL development exception has been approved.

function Write-Info([string]$Message) {
    Write-Host "[GSALGO_DSN] $Message"
}

function Test-LocalHost([string]$HostValue) {
    $normalized = ""
    if ($null -ne $HostValue) {
        $normalized = $HostValue.Trim().ToLowerInvariant()
    }
    return $normalized -in @("localhost", "127.0.0.1", "::1", "[::1]")
}

function ConvertTo-PlainText([securestring]$Secret) {
    $bstr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($Secret)
    try {
        return [Runtime.InteropServices.Marshal]::PtrToStringBSTR($bstr)
    } finally {
        [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr)
    }
}

function ConvertTo-UrlComponent([string]$Value) {
    return [System.Uri]::EscapeDataString($Value)
}

function Parse-Dsn([string]$Value) {
    try {
        return [System.Uri]::new($Value)
    } catch {
        throw "invalid_gsalgo_postgres_dsn"
    }
}

function Redacted-Dsn([System.Uri]$Uri) {
    $hostValue = $Uri.Host
    $portValue = if ($Uri.Port -gt 0) { $Uri.Port } else { 5432 }
    $dbValue = $Uri.AbsolutePath.TrimStart("/")
    return "$($Uri.Scheme)://***:***@$hostValue`:$portValue/$dbValue"
}

function Test-TcpConnect([string]$HostValue, [int]$PortValue) {
    $client = New-Object System.Net.Sockets.TcpClient
    try {
        $async = $client.BeginConnect($HostValue, $PortValue, $null, $null)
        $ok = $async.AsyncWaitHandle.WaitOne(3000, $false)
        if ($ok -and $client.Connected) {
            return $true
        }
        return $false
    } finally {
        $client.Close()
    }
}

function Set-EnvValue([string[]]$Lines, [string]$Key, [string]$Value) {
    $escaped = [regex]::Escape($Key)
    $updated = $false
    $result = foreach ($line in $Lines) {
        if ($line -match "^\s*$escaped\s*=") {
            $updated = $true
            "$Key=$Value"
        } else {
            $line
        }
    }
    if (-not $updated) {
        $result += "$Key=$Value"
    }
    return ,$result
}

$envFile = [System.IO.Path]::GetFullPath($EnvPath)
if (-not $envFile.StartsWith("C:\hatang\", [System.StringComparison]::OrdinalIgnoreCase)) {
    throw "env_path_outside_workspace"
}
if (-not (Test-Path -LiteralPath $envFile -PathType Leaf)) {
    throw "env_file_missing:$envFile"
}

if (-not $Dsn) {
    if (-not $HostName) {
        $HostName = Read-Host "PostgreSQL host"
    }
    if (-not $Database) {
        $Database = Read-Host "PostgreSQL database"
    }
    if (-not $Username) {
        $Username = Read-Host "PostgreSQL username"
    }
    $securePassword = Read-Host "PostgreSQL password" -AsSecureString
    $plainPassword = ConvertTo-PlainText $securePassword
    try {
        $Dsn = "postgresql://$(ConvertTo-UrlComponent $Username):$(ConvertTo-UrlComponent $plainPassword)@$HostName`:$Port/$(ConvertTo-UrlComponent $Database)"
    } finally {
        $plainPassword = $null
    }
}

$uri = Parse-Dsn $Dsn
if ($uri.Scheme -notin @("postgres", "postgresql")) {
    throw "invalid_gsalgo_postgres_dsn_scheme"
}
if (-not $uri.Host) {
    throw "invalid_gsalgo_postgres_dsn_host"
}
if ((Test-LocalHost $uri.Host) -and -not $AllowLocalhost) {
    throw "unsafe_gsalgo_postgres_dsn_localhost"
}

$dsnPort = 5432
if ($uri.Port -gt 0) {
    $dsnPort = $uri.Port
}
if ($RequireTcpConnect -and -not (Test-TcpConnect $uri.Host $dsnPort)) {
    throw "postgres_tcp_connect_failed"
}

Write-Info ("validated dsn=" + (Redacted-Dsn $uri))
if ($ValidateOnly) {
    Write-Info "validate-only complete; .env unchanged"
    exit 0
}

$backupRoot = "C:\hatang\ops\config_backups"
New-Item -ItemType Directory -Force -Path $backupRoot | Out-Null
$timestamp = Get-Date -Format "yyyyMMdd_HHmmss"
$backupPath = Join-Path $backupRoot ".env.before_gsalgo_dsn_$timestamp"
Copy-Item -LiteralPath $envFile -Destination $backupPath -Force

$lines = Get-Content -LiteralPath $envFile -Encoding UTF8
$lines = Set-EnvValue $lines "RUNNER_GSALGO_POSTGRES_DSN" $Dsn
$lines = Set-EnvValue $lines "RUNNER_GSALGO_ALLOW_LOCAL_POSTGRES_DSN" ($(if ($AllowLocalhost) { "true" } else { "false" }))
$lines = Set-EnvValue $lines "RUNNER_MT5_RECOVER_FATAL_RUNTIME_STATE" "false"
Set-Content -LiteralPath $envFile -Value $lines -Encoding UTF8

Write-Info "updated .env with RUNNER_GSALGO_POSTGRES_DSN"
Write-Info "backup=$backupPath"
Write-Info "restart or reload the Windows runner process so it reads the new environment"
