param(
    [double]$PollSec = 1.0,
    [switch]$UseExistingEnvOnly
)

$ErrorActionPreference = "Stop"

function Read-JsonFile {
    param([Parameter(Mandatory = $true)][string]$Path)
    if (-not (Test-Path -LiteralPath $Path)) {
        return $null
    }
    return Get-Content -LiteralPath $Path -Raw | ConvertFrom-Json
}

function Get-TargetSessionId {
    $reportPath = Join-Path $PSScriptRoot "..\..\logs\warm_pool_report.json"
    $report = Read-JsonFile -Path $reportPath
    if ($null -eq $report) {
        return $null
    }
    return $report.target_session_id
}

function Get-PlainSecret {
    param([Parameter(Mandatory = $true)][securestring]$SecureValue)
    $bstr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($SecureValue)
    try {
        return [Runtime.InteropServices.Marshal]::PtrToStringBSTR($bstr)
    }
    finally {
        if ($bstr -ne [IntPtr]::Zero) {
            [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr)
        }
    }
}

function Resolve-SpiderPath {
    param([string[]]$Candidates)
    foreach ($candidate in $Candidates) {
        if ([string]::IsNullOrWhiteSpace($candidate)) {
            continue
        }
        if (Test-Path $candidate) {
            return (Resolve-Path $candidate).Path
        }
    }
    return $null
}

function Resolve-SpiderPython {
    param([Parameter(Mandatory = $true)][string]$RepoRoot)
    $candidatePaths = @(
        $env:SPIDER_PYTHON,
        (Join-Path $env:LOCALAPPDATA "Programs\Python\Python312\python.exe"),
        (Join-Path $env:LOCALAPPDATA "Programs\Python\Python311\python.exe"),
        (Join-Path $RepoRoot ".venv\Scripts\python.exe"),
        (Join-Path $RepoRoot "venv\Scripts\python.exe"),
        (Join-Path (Split-Path $RepoRoot -Parent) "venv\Scripts\python.exe")
    )
    foreach ($candidate in $candidatePaths) {
        $resolved = Resolve-SpiderPath @($candidate)
        if (-not $resolved) {
            continue
        }
        & $resolved -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 9)" *> $null
        if ($LASTEXITCODE -eq 0) {
            return $resolved
        }
    }

    $pythonCmd = Get-Command python -ErrorAction SilentlyContinue
    if ($pythonCmd -and $pythonCmd.Source) {
        & $pythonCmd.Source -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 9)" *> $null
        if ($LASTEXITCODE -eq 0) {
            return $pythonCmd.Source
        }
    }

    throw "Khong tim thay python.exe tuong thich (>= 3.11). Hay set SPIDER_PYTHON den Python 3.11+."
}

$repoRoot = Resolve-Path (Join-Path $PSScriptRoot "..\..")
Set-Location -LiteralPath $repoRoot
$python = Resolve-SpiderPython -RepoRoot $repoRoot

$currentSessionId = [System.Diagnostics.Process]::GetCurrentProcess().SessionId
$targetSessionId = Get-TargetSessionId
if ($null -eq $targetSessionId) {
    throw "Cannot read target_session_id from logs\warm_pool_report.json"
}
if ([int]$currentSessionId -ne [int]$targetSessionId) {
    throw "session2 operator bridge must run in interactive Session $targetSessionId; current Session is $currentSessionId"
}

$env:PARKING_ENABLED = "true"
$env:PARKING_LOGIN = "415572012"
$env:PARKING_SERVER = "Exness-MT5Trial14"
$env:PARKING_IS_STICKY_OWNER = "false"
$env:PARKING_ALLOW_TRADING = "false"
$env:PARKING_DISABLE_ALGO = "true"

if (-not $env:PARKING_PASSWORD) {
    if ($UseExistingEnvOnly) {
        throw "PARKING_PASSWORD is not set in this Session 2 process"
    }
    $securePassword = Read-Host -Prompt "PARKING_PASSWORD" -AsSecureString
    $env:PARKING_PASSWORD = Get-PlainSecret -SecureValue $securePassword
}

if (-not $env:PARKING_PASSWORD) {
    throw "PARKING_PASSWORD is empty"
}

Write-Host "[session2-bridge] current_session=$currentSessionId target_session=$targetSessionId"
Write-Host "[session2-bridge] python=$python"
Write-Host "[session2-bridge] password=<present> server=$env:PARKING_SERVER login=$env:PARKING_LOGIN"
Write-Host "[session2-bridge] waiting for allowlisted requests under runner\app\storage\session2_operator_requests"

& $python -m runner.tools.session2_operator_bridge --poll-sec $PollSec
