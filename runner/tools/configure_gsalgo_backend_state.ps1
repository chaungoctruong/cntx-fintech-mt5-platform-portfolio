param(
    [string]$EnvPath = "C:\hatang\.env",
    [string]$BackendUrl = "",
    [string]$ApiPrefix = "/api/v2/runner/bot-state/gsalgo",
    [switch]$ValidateOnly
)

$ErrorActionPreference = "Stop"

function Set-EnvValue([string[]]$Lines, [string]$Key, [string]$Value) {
    $escaped = [regex]::Escape($Key)
    $replacement = "$Key=$Value"
    $updated = $false
    $out = foreach ($line in $Lines) {
        if ($line -match "^\s*$escaped\s*=") {
            $updated = $true
            $replacement
        } else {
            $line
        }
    }
    if (-not $updated) {
        $out += $replacement
    }
    return $out
}

function Require-BackendUrl([string]$Value) {
    $text = ($Value | ForEach-Object { "$_" }).Trim().TrimEnd("/")
    if (-not $text) {
        throw "missing_backend_url"
    }
    $uri = $null
    if (-not [Uri]::TryCreate($text, [UriKind]::Absolute, [ref]$uri)) {
        throw "invalid_backend_url"
    }
    if ($uri.Scheme -notin @("http", "https")) {
        throw "invalid_backend_url_scheme"
    }
    return $text
}

function Get-EnvValueFromLines([string[]]$Lines, [string]$Key) {
    $escaped = [regex]::Escape($Key)
    foreach ($line in $Lines) {
        if ($line -match "^\s*$escaped\s*=") {
            return ($line -split "=", 2)[1].Trim().Trim('"').Trim("'")
        }
    }
    return ""
}

$envFile = [System.IO.Path]::GetFullPath($EnvPath)
if (-not (Test-Path -LiteralPath $envFile)) {
    throw "env_file_not_found:$envFile"
}

$lines = Get-Content -LiteralPath $envFile

if (-not $BackendUrl) {
    $BackendUrl = $env:RUNNER_CONTROL_PLANE_URL
}
if (-not $BackendUrl) {
    $BackendUrl = $env:BACKEND_URL
}
if (-not $BackendUrl) {
    $BackendUrl = Get-EnvValueFromLines $lines "RUNNER_CONTROL_PLANE_URL"
}
if (-not $BackendUrl) {
    $BackendUrl = Get-EnvValueFromLines $lines "BACKEND_URL"
}

$BackendUrl = Require-BackendUrl $BackendUrl
$ApiPrefix = ($ApiPrefix | ForEach-Object { "$_" }).Trim()
if (-not $ApiPrefix.StartsWith("/")) {
    $ApiPrefix = "/$ApiPrefix"
}

$lines = Set-EnvValue $lines "RUNNER_GSALGO_STATE_MODE" "backend_api"
$lines = Set-EnvValue $lines "RUNNER_GSALGO_STATE_BACKEND_URL" $BackendUrl
$lines = Set-EnvValue $lines "RUNNER_GSALGO_STATE_API_PREFIX" $ApiPrefix
$lines = Set-EnvValue $lines "RUNNER_GSALGO_ALLOW_DIRECT_POSTGRES_STATE" "false"

if ($ValidateOnly) {
    Write-Host "GSALGO_BACKEND_STATE_CONFIG=VALID"
    Write-Host "BACKEND_URL_PRESENT=YES"
    Write-Host "API_PREFIX=$ApiPrefix"
    exit 0
}

$stamp = Get-Date -Format "yyyyMMdd_HHmmss"
$backup = "$envFile.gsalgo_backend_state_backup_$stamp"
Copy-Item -LiteralPath $envFile -Destination $backup -Force
Set-Content -LiteralPath $envFile -Value $lines -Encoding UTF8

Write-Host "GSALGO_BACKEND_STATE_CONFIG=UPDATED"
Write-Host "ENV_BACKUP=$backup"
Write-Host "RUNNER_GSALGO_STATE_MODE=backend_api"
Write-Host "RUNNER_GSALGO_ALLOW_DIRECT_POSTGRES_STATE=false"
