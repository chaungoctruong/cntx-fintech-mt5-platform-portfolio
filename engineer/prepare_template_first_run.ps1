[CmdletBinding()]
param(
    [string]$TemplateRoot = "",
    [string]$Server = "",
    [string]$Login = "",
    [string]$Password = "",
    [int]$WaitSeconds = 90,
    [switch]$Force
)

$ErrorActionPreference = "Stop"
$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
if (-not $TemplateRoot) { $TemplateRoot = Join-Path $PSScriptRoot "templates\templates" }
$TemplateRoot = (Resolve-Path -LiteralPath $TemplateRoot).Path
$terminal = Join-Path $TemplateRoot "terminal64.exe"
$marker = Join-Path $TemplateRoot ".cntx_template_prepared"
$configDir = Join-Path $TemplateRoot "Config"
$config = Join-Path $configDir "cntx_template_first_run.ini"

function FailIfRunningTemplate {
    $root = [System.IO.Path]::GetFullPath($TemplateRoot).TrimEnd('\') + '\'
    $running = Get-CimInstance Win32_Process -Filter "name='terminal64.exe'" |
        Where-Object { $_.ExecutablePath -and [System.IO.Path]::GetFullPath($_.ExecutablePath).StartsWith($root, [StringComparison]::OrdinalIgnoreCase) }
    if ($running) { throw "Template MT5 is already running. Close it first. Pids: $($running.ProcessId -join ',')" }
}

if ((Test-Path -LiteralPath $marker) -and -not $Force) {
    Write-Host "template_already_prepared marker=$marker"
    exit 0
}
if (-not (Test-Path -LiteralPath $terminal -PathType Leaf)) { throw "terminal64.exe missing: $terminal" }
New-Item -ItemType Directory -Force -Path $configDir | Out-Null
FailIfRunningTemplate

$common = @("[Common]", "KeepPrivate=1", "NewsEnable=0")
if ($Server) { $common += "Server=$Server" }
if ($Login) { $common += "Login=$Login" }
if ($Password) { $common += "Password=$Password" }
$body = @(
    $common,
    "",
    "[Experts]",
    "Enabled=1",
    "ExpertsEnable=1",
    "AllowLiveTrading=1",
    "AllowDllImport=0",
    "AllowConfirms=0",
    "Account=0",
    "Profile=0",
    "",
    "[Start]",
    "Experts=1",
    "Onboarding=0",
    "Template=0"
) -join "`r`n"
[System.IO.File]::WriteAllText($config, $body, [System.Text.Encoding]::ASCII)

$args = @("/portable", "/config:$config", "/nobanner")
$p = Start-Process -FilePath $terminal -ArgumentList $args -WorkingDirectory $TemplateRoot -PassThru
Write-Host "template_prepare_started pid=$($p.Id) template=$TemplateRoot"
Write-Host "Neu co popup broker/Open Account, xu ly thu cong mot lan roi dong MT5."
Start-Sleep -Seconds ([Math]::Max(10, $WaitSeconds))

$servers = Join-Path $configDir "servers.dat"
$ok = Test-Path -LiteralPath $servers -PathType Leaf
$payload = [ordered]@{
    prepared_at = (Get-Date).ToString("o")
    template_root = $TemplateRoot
    servers_dat_exists = $ok
    server = $Server
    login = if ($Login.Length -ge 4) { $Login.Substring(0,2) + "***" + $Login.Substring($Login.Length - 2) } else { $Login }
}
$payload | ConvertTo-Json -Depth 4 | Set-Content -LiteralPath $marker -Encoding UTF8
Write-Host "template_prepare_done servers_dat_exists=$ok marker=$marker"
