#Requires -Version 5.1
<#
.SYNOPSIS
  Read-only preflight checks for Windows MT5 runner repo (no install, no restart, no secret values printed).

.PARAMETER RepoRoot
  Absolute or relative path to repo root (directory containing runner\ and requirements.txt).
  Default: parent of tools\ directory.

.PARAMETER SkipNetwork
  Skip HTTP/TCP reachability checks (backend HEAD, Redis port).

.EXAMPLE
  powershell -NoProfile -ExecutionPolicy Bypass -File .\tools\preflight_windows_runner.ps1 -RepoRoot .
#>
param(
    [string]$RepoRoot = "",
    [switch]$SkipNetwork
)

Set-StrictMode -Version 2
$ErrorActionPreference = "Continue"

function Add-Result {
    param([string]$Level, [string]$Message)
    switch ($Level) {
        "PASS" { $script:PassCount++ }
        "WARN" { $script:WarnCount++ }
        "FAIL" { $script:FailCount++ }
    }
    Write-Host ("[{0}] {1}" -f $Level, $Message)
}

function Test-PlaceholderValue {
    param([string]$Value)
    if (-not $Value) { return $true }
    $t = $Value.Trim()
    if ($t.Length -eq 0) { return $true }
    $lower = $t.ToLowerInvariant()
    if ($lower -match 'change_me|your-domain|your-redis-host|example\.com|placeholder|replace_me') { return $true }
    if ($t.StartsWith("<")) { return $true }
    return $false
}

function Read-DotEnvFile {
    param([System.IO.FileInfo]$Path)
    $map = @{}
    if (-not $Path.Exists) { return $map }
    foreach ($lineRaw in Get-Content -LiteralPath $Path.FullName -Encoding UTF8) {
        $line = $lineRaw.Trim()
        if (-not $line -or $line.StartsWith("#")) { continue }
        $idx = $line.IndexOf("=")
        if ($idx -lt 1) { continue }
        $k = $line.Substring(0, $idx).Trim()
        $v = $line.Substring($idx + 1).Trim()
        if ($v.StartsWith('"') -and $v.EndsWith('"') -and $v.Length -ge 2) { $v = $v.Substring(1, $v.Length - 2) }
        if ($v.StartsWith("'") -and $v.EndsWith("'") -and $v.Length -ge 2) { $v = $v.Substring(1, $v.Length - 2) }
        if ($k) { $map[$k] = $v }
    }
    return $map
}

function Get-RedisHostPort {
    param([string]$Url)
    if (-not $Url) { return $null }
    $u = $Url.Trim()
    if ($u -notmatch "^rediss?://") { return $null }
    $withoutScheme = $u -replace "^rediss?://", ""
    $authority = $withoutScheme.Split("/")[0]
    if ($authority -match "@") {
        $hp = $authority.Substring($authority.LastIndexOf("@") + 1)
    }
    else {
        $hp = $authority
    }
    if ($hp -match "^(?<host>[^:]+):(?<port>\d+)$") {
        return @{ Host = $Matches["host"]; Port = [int]$Matches["port"] }
    }
    if ($hp -match "^(?<host>[^:]+)$") {
        return @{ Host = $Matches["host"]; Port = 6379 }
    }
    return $null
}

function Test-HeadReachable {
    param([string]$Url, [int]$TimeoutMs = 10000)
    if (-not $Url) { return $false }
    try {
        $req = [System.Net.WebRequest]::Create($Url)
        $req.Method = "HEAD"
        $req.Timeout = $TimeoutMs
        $resp = $req.GetResponse()
        $resp.Close()
        return $true
    }
    catch [System.Net.WebException] {
        if ($null -ne $_.Exception.Response) {
            try { $_.Exception.Response.Close() } catch { }
            return $true
        }
        return $false
    }
    catch {
        return $false
    }
}

$script:PassCount = 0
$script:WarnCount = 0
$script:FailCount = 0

if (-not $RepoRoot) {
    $RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
}
else {
    $RepoRoot = (Resolve-Path $RepoRoot).Path
}

Add-Result "PASS" ("RepoRoot=" + $RepoRoot)

# --- Python (system launcher) ---
$pyOk = $false
try {
    $pv = & py -3.12 -c "import sys; print('%d.%d.%d'%sys.version_info[:3])" 2>$null
    if ($LASTEXITCODE -eq 0 -and $pv) {
        Add-Result "PASS" ("Python (py -3.12): " + $pv.Trim())
        $pyOk = $true
    }
}
catch { }
if (-not $pyOk) {
    try {
        $pv2 = & py -c "import sys; print('%d.%d.%d'%sys.version_info[:3])" 2>$null
        if ($LASTEXITCODE -eq 0 -and $pv2) {
            Add-Result "WARN" ("Python via py (not pinned 3.12): " + $pv2.Trim())
            $pyOk = $true
        }
    }
    catch { }
}
if (-not $pyOk) {
    Add-Result "WARN" "Could not probe Python via 'py' launcher (install or adjust PATH)."
}

# --- venv ---
$venvPy = Join-Path $RepoRoot ".venv\Scripts\python.exe"
if (Test-Path -LiteralPath $venvPy) {
    Add-Result "PASS" ".venv exists (Scripts\python.exe)"
    try {
        $vv = & $venvPy -c "import sys; print('%d.%d.%d'%sys.version_info[:3])" 2>$null
        if ($vv) { Add-Result "PASS" (".venv Python: " + $vv.Trim()) }
    }
    catch {
        Add-Result "WARN" "Could not read .venv python version."
    }
}
else {
    Add-Result "WARN" ".venv not found (expected: $venvPy)"
}

# --- requirements ---
$req = Join-Path $RepoRoot "requirements.txt"
if (Test-Path -LiteralPath $req) {
    Add-Result "PASS" "requirements.txt present"
}
else {
    Add-Result "FAIL" "requirements.txt missing"
}

# --- .env ---
$envRoot = Join-Path $RepoRoot ".env"
$envRunner = Join-Path $RepoRoot "runner\.env"
$envPath = $null
$envMap = @{}
if ((Test-Path -LiteralPath $envRoot) -and (Test-Path -LiteralPath $envRunner)) {
    Add-Result "WARN" "Both .env and runner\.env exist - confirm which is authoritative."
    $envPath = Get-Item -LiteralPath $envRoot
    $envMap = Read-DotEnvFile $envPath
}
elseif (Test-Path -LiteralPath $envRoot) {
    $envPath = Get-Item -LiteralPath $envRoot
    $envMap = Read-DotEnvFile $envPath
    Add-Result "PASS" "Env file exists: .env"
}
elseif (Test-Path -LiteralPath $envRunner) {
    $envPath = Get-Item -LiteralPath $envRunner
    $envMap = Read-DotEnvFile $envPath
    Add-Result "PASS" "Env file exists: runner\.env"
}
else {
    Add-Result "FAIL" "No .env at repo root or runner\.env"
}

function Get-EnvVal {
    param([string]$Key)
    if ($envMap.ContainsKey($Key)) { return [string]$envMap[$Key] }
    return ""
}

# --- Required keys (non-secret presence) ---
$nodeId = (Get-EnvVal "NODE_ID").Trim()
$runnerId = (Get-EnvVal "RUNNER_ID").Trim()
if ($nodeId -or $runnerId) {
    Add-Result "PASS" "NODE_ID/RUNNER_ID: at least one is set (values not shown)"
}
else {
    Add-Result "FAIL" "NODE_ID and RUNNER_ID both missing"
}

$backendUrl = (Get-EnvVal "RUNNER_CONTROL_PLANE_URL").Trim()
if (-not $backendUrl) { $backendUrl = (Get-EnvVal "BACKEND_URL").Trim() }
if ($backendUrl) {
    Add-Result "PASS" "BACKEND/RUNNER_CONTROL_PLANE URL key present (value not shown)"
}
else {
    Add-Result "FAIL" "BACKEND_URL and RUNNER_CONTROL_PLANE_URL missing"
}

$apiKey = (Get-EnvVal "BACKEND_API_KEY")
if ($apiKey -and -not (Test-PlaceholderValue $apiKey)) {
    Add-Result "PASS" 'BACKEND_API_KEY is set (not a placeholder; value not shown)'
}
else {
    Add-Result "FAIL" "BACKEND_API_KEY missing or placeholder"
}

$transport = (Get-EnvVal "RUNNER_COMMAND_TRANSPORT").Trim().ToLowerInvariant()
if (-not $transport) { $transport = (Get-EnvVal "RUNNER_TRANSPORT").Trim().ToLowerInvariant() }
if (-not $transport) { $transport = "redis_queue" }

$redisUrl = (Get-EnvVal "BOT_COMMAND_QUEUE_REDIS_URL").Trim()
if (-not $redisUrl) { $redisUrl = (Get-EnvVal "REDIS_URL").Trim() }

if ($transport -eq "http_poll") {
    Add-Result "PASS" "Transport is http_poll - Redis URL not required for this check"
}
else {
    if ($redisUrl -and -not (Test-PlaceholderValue $redisUrl)) {
        Add-Result "PASS" "Redis URL key present (value not shown)"
    }
    else {
        Add-Result "FAIL" "Redis URL missing or placeholder (required for transport=$transport)"
    }
}

# --- Network ---
if (-not $SkipNetwork) {
    if ($backendUrl) {
        $reachable = Test-HeadReachable -Url $backendUrl
        if ($reachable) {
            Add-Result "PASS" "Backend base URL reachable (HEAD or HTTP response)"
        }
        else {
            Add-Result "WARN" 'Backend base URL not reachable from this host (firewall/DNS/TLS); verify manually.'
        }
    }
    if ($transport -ne "http_poll" -and $redisUrl -and -not (Test-PlaceholderValue $redisUrl)) {
        $ep = Get-RedisHostPort -Url $redisUrl
        if ($ep) {
            try {
                $tcp = Test-NetConnection -ComputerName $ep.Host -Port $ep.Port -WarningAction SilentlyContinue
                if ($tcp.TcpTestSucceeded) {
                    Add-Result "PASS" ("Redis TCP " + $ep.Host + ":" + $ep.Port + " open")
                }
                else {
                    Add-Result "WARN" ("Redis TCP " + $ep.Host + ":" + $ep.Port + " not reachable from this host")
                }
            }
            catch {
                Add-Result "WARN" "Redis TCP probe failed (Test-NetConnection)."
            }
        }
        else {
            Add-Result "WARN" "Could not parse Redis host/port from REDIS_URL (check format)."
        }
    }
}
else {
    Add-Result "PASS" "SkipNetwork: TCP/HTTP checks skipped"
}

# --- Paths: template ---
$templatesRoot = (Get-EnvVal "RUNNER_TEMPLATES_ROOT").Trim()
if (-not $templatesRoot) { $templatesRoot = (Get-EnvVal "TEMPLATES_ROOT").Trim() }
$defaultTpl = Join-Path $RepoRoot "engineer\templates\templates"
if (-not $templatesRoot) {
    $templatesRoot = $defaultTpl
}
elseif (-not [System.IO.Path]::IsPathRooted($templatesRoot)) {
    $templatesRoot = Join-Path $RepoRoot $templatesRoot
}
$terminal64 = Join-Path $templatesRoot "terminal64.exe"
if (Test-Path -LiteralPath $terminal64) {
    Add-Result "PASS" ("MT5 template terminal64.exe exists under: " + $templatesRoot)
}
else {
    Add-Result "FAIL" ("MT5 template terminal64.exe missing: " + $terminal64)
}

# --- Slots root ---
$slotsRoot = (Get-EnvVal "RUNNER_SLOTS_ROOT").Trim()
if (-not $slotsRoot) { $slotsRoot = (Get-EnvVal "MT5_INSTANCES_DIR").Trim() }
if (-not $slotsRoot) { $slotsRoot = Join-Path $RepoRoot "engineer\slots" }
elseif (-not [System.IO.Path]::IsPathRooted($slotsRoot)) {
    $slotsRoot = Join-Path $RepoRoot $slotsRoot
}
if (Test-Path -LiteralPath $slotsRoot) {
    $slotDirs = @(Get-ChildItem -LiteralPath $slotsRoot -Directory -ErrorAction SilentlyContinue | Where-Object { $_.Name -like "slot_*" })
    if ($slotDirs.Count -gt 0) {
        Add-Result "PASS" ("Slot root exists with slot_* dirs: " + $slotsRoot + " (" + $slotDirs.Count + " dirs)")
    }
    else {
        Add-Result "WARN" ("Slot root exists but no slot_* subdirs: " + $slotsRoot)
    }
}
else {
    Add-Result "FAIL" ("Slot root missing: " + $slotsRoot)
}

# --- Logs path ---
$logsDir = (Get-EnvVal "RUNNER_LOGS_DIR").Trim()
if (-not $logsDir) { $logsDir = Join-Path $RepoRoot "logs" }
elseif (-not [System.IO.Path]::IsPathRooted($logsDir)) {
    $logsDir = Join-Path $RepoRoot $logsDir
}
if (Test-Path -LiteralPath $logsDir) {
    Add-Result "PASS" ("Logs directory exists: " + $logsDir)
}
else {
    Add-Result "WARN" ("Logs directory missing (may be created at runtime): " + $logsDir)
}

# --- Summary ---
Write-Host ""
Write-Host "=== PREFLIGHT SUMMARY ==="
Write-Host ("PASS : " + $script:PassCount)
Write-Host ("WARN : " + $script:WarnCount)
Write-Host ("FAIL : " + $script:FailCount)

if ($script:FailCount -gt 0) {
    exit 2
}
if ($script:WarnCount -gt 0) {
    exit 1
}
exit 0
