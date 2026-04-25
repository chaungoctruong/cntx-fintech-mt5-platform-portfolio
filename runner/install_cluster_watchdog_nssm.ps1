param(
    [string]$ServiceName,
    [ValidateSet('light', 'normal', 'heavy')]
    [string]$RunnerProfile,
    [int]$ApiPort,
    [int]$BridgePort,
    [string]$RunnerVersion,
    [string]$RunnerGitSha,
    [string]$RunnerBuildTime,
    [switch]$StartNow,
    [switch]$Remove,
    [switch]$NoAutoStart
)

$ErrorActionPreference = 'Stop'

if ([string]::IsNullOrWhiteSpace($ServiceName)) {
    $ServiceName = if ($env:SPIDER_CLUSTER_SERVICE) { $env:SPIDER_CLUSTER_SERVICE } else { 'SpiderRunnerCluster' }
}
if ([string]::IsNullOrWhiteSpace($RunnerProfile)) {
    $RunnerProfile = if ($env:RUNNER_PROFILE_CLASS) { $env:RUNNER_PROFILE_CLASS } else { 'normal' }
}
if (-not $PSBoundParameters.ContainsKey('ApiPort')) {
    $ApiPort = if ($env:RUNNER_API_PORT) { [int]$env:RUNNER_API_PORT } else { 8811 }
}
if (-not $PSBoundParameters.ContainsKey('BridgePort')) {
    $BridgePort = if ($env:RUNNER_BRIDGE_PORT) { [int]$env:RUNNER_BRIDGE_PORT } else { 18811 }
}

$runnerRoot = (Resolve-Path (Join-Path $PSScriptRoot '.')).Path
$repoRoot = (Resolve-Path (Join-Path $runnerRoot '..')).Path
$serviceLogDir = Join-Path $runnerRoot 'logs\service'

function Get-RepoVersion {
    param([string]$RepoRoot)
    $versionFile = Join-Path $RepoRoot 'VERSION'
    if (Test-Path $versionFile) {
        $text = (Get-Content -Raw -Path $versionFile -ErrorAction SilentlyContinue).Trim()
        if (-not [string]::IsNullOrWhiteSpace($text)) { return $text }
    }
    return 'unknown'
}

function Get-RepoGitSha {
    param([string]$RepoRoot)
    try {
        $sha = git -C $RepoRoot rev-parse --short HEAD 2>$null
        if ($LASTEXITCODE -eq 0 -and -not [string]::IsNullOrWhiteSpace($sha)) {
            return $sha.Trim()
        }
    } catch {
        # git not available; fall through
    }
    return 'unknown'
}

if ([string]::IsNullOrWhiteSpace($RunnerVersion)) {
    $RunnerVersion = if ($env:RUNNER_VERSION) { $env:RUNNER_VERSION } else { Get-RepoVersion -RepoRoot $repoRoot }
}
if ([string]::IsNullOrWhiteSpace($RunnerGitSha)) {
    $RunnerGitSha = if ($env:RUNNER_GIT_SHA) { $env:RUNNER_GIT_SHA } else { Get-RepoGitSha -RepoRoot $repoRoot }
}
if ([string]::IsNullOrWhiteSpace($RunnerBuildTime)) {
    $RunnerBuildTime = if ($env:RUNNER_BUILD_TIME) { $env:RUNNER_BUILD_TIME } else { (Get-Date).ToUniversalTime().ToString("yyyy-MM-ddTHH:mm:ssZ") }
}

function Resolve-SpiderPath {
    param(
        [string[]]$Candidates
    )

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
    param(
        [string]$RepoRoot
    )

    $resolved = Resolve-SpiderPath @(
        $env:SPIDER_PYTHON,
        (Join-Path $RepoRoot '.venv\Scripts\python.exe'),
        (Join-Path $RepoRoot 'venv\Scripts\python.exe'),
        (Join-Path (Split-Path $RepoRoot -Parent) 'venv\Scripts\python.exe')
    )
    if ($resolved) {
        return $resolved
    }

    $pythonCmd = Get-Command python -ErrorAction SilentlyContinue
    if ($pythonCmd -and $pythonCmd.Source) {
        return $pythonCmd.Source
    }

    throw 'Khong tim thay python.exe. Hay set SPIDER_PYTHON hoac cai Python vao PATH.'
}

function Resolve-SpiderNssm {
    param(
        [string]$RepoRoot
    )

    $resolved = Resolve-SpiderPath @(
        $env:SPIDER_NSSM,
        (Join-Path $RepoRoot 'nssm-2.24\win64\nssm.exe'),
        (Join-Path $RepoRoot 'nssm-2.24\win32\nssm.exe')
    )
    if ($resolved) {
        return $resolved
    }

    $nssmCmd = Get-Command nssm.exe -ErrorAction SilentlyContinue
    if ($nssmCmd -and $nssmCmd.Source) {
        return $nssmCmd.Source
    }

    throw 'Khong tim thay nssm.exe. Hay set SPIDER_NSSM hoac dat nssm.exe vao PATH.'
}

function Get-WatchdogScriptPath {
    param(
        [string]$RunnerRoot
    )

    $resolved = Resolve-SpiderPath @(
        $env:SPIDER_WATCHDOG,
        (Join-Path $RunnerRoot 'watchdog.py')
    )
    if ($resolved) {
        return $resolved
    }

    throw "Khong tim thay watchdog.py trong $RunnerRoot"
}

function Test-ServiceExists {
    param(
        [string]$Name
    )

    return [bool](Get-Service -Name $Name -ErrorAction SilentlyContinue)
}

function Set-NssmValue {
    param(
        [string]$NssmPath,
        [string[]]$Arguments
    )

    & $NssmPath @Arguments | Out-Null
    if ($LASTEXITCODE -ne 0) {
        throw "NSSM command failed: $($Arguments -join ' ')"
    }
}

function Stop-ServiceIfRunning {
    param(
        [string]$NssmPath,
        [string]$Name
    )

    $service = Get-Service -Name $Name -ErrorAction SilentlyContinue
    if (-not $service) {
        return
    }
    if ($service.Status -eq 'Stopped') {
        return
    }

    & $NssmPath stop $Name | Out-Null
    Start-Sleep -Seconds 2
}

$pythonPath = Resolve-SpiderPython -RepoRoot $repoRoot
$nssmPath = Resolve-SpiderNssm -RepoRoot $repoRoot
$watchdogPath = Get-WatchdogScriptPath -RunnerRoot $runnerRoot

if (-not (Test-Path $serviceLogDir)) {
    New-Item -ItemType Directory -Path $serviceLogDir -Force | Out-Null
}

if ($Remove) {
    if (Test-ServiceExists -Name $ServiceName) {
        Stop-ServiceIfRunning -NssmPath $nssmPath -Name $ServiceName
        & $nssmPath remove $ServiceName confirm | Out-Null
        if ($LASTEXITCODE -ne 0) {
            throw "Khong the xoa service $ServiceName"
        }
        Write-Host "Removed NSSM service $ServiceName"
    } else {
        Write-Host "Service $ServiceName khong ton tai. Khong can xoa."
    }
    exit 0
}

$installArgs = @(
    'install',
    $ServiceName,
    $pythonPath,
    $watchdogPath,
    '--mode',
    'cluster'
)

if (-not (Test-ServiceExists -Name $ServiceName)) {
    & $nssmPath @installArgs | Out-Null
    if ($LASTEXITCODE -ne 0) {
        throw "Khong the install service $ServiceName"
    }
}

Set-NssmValue -NssmPath $nssmPath -Arguments @('set', $ServiceName, 'Application', $pythonPath)
Set-NssmValue -NssmPath $nssmPath -Arguments @('set', $ServiceName, 'AppParameters', ('"{0}" --mode cluster' -f $watchdogPath))
Set-NssmValue -NssmPath $nssmPath -Arguments @('set', $ServiceName, 'AppDirectory', $repoRoot)
Set-NssmValue -NssmPath $nssmPath -Arguments @('set', $ServiceName, 'DisplayName', $ServiceName)
Set-NssmValue -NssmPath $nssmPath -Arguments @('set', $ServiceName, 'Description', 'Windows Runner Cluster watchdog service. NSSM keeps watchdog.py alive; watchdog.py keeps node_control alive.')
Set-NssmValue -NssmPath $nssmPath -Arguments @('set', $ServiceName, 'AppStdout', (Join-Path $serviceLogDir 'cluster_watchdog_out.log'))
Set-NssmValue -NssmPath $nssmPath -Arguments @('set', $ServiceName, 'AppStderr', (Join-Path $serviceLogDir 'cluster_watchdog_err.log'))
Set-NssmValue -NssmPath $nssmPath -Arguments @('set', $ServiceName, 'AppRotateFiles', '1')
Set-NssmValue -NssmPath $nssmPath -Arguments @('set', $ServiceName, 'AppRotateOnline', '1')
Set-NssmValue -NssmPath $nssmPath -Arguments @('set', $ServiceName, 'AppRotateBytes', '10485760')
Set-NssmValue -NssmPath $nssmPath -Arguments @('set', $ServiceName, 'AppStopMethodConsole', '15000')
Set-NssmValue -NssmPath $nssmPath -Arguments @('set', $ServiceName, 'AppStopMethodWindow', '15000')
Set-NssmValue -NssmPath $nssmPath -Arguments @('set', $ServiceName, 'AppStopMethodThreads', '15000')
Set-NssmValue -NssmPath $nssmPath -Arguments @('set', $ServiceName, 'AppThrottle', '5000')
Set-NssmValue -NssmPath $nssmPath -Arguments @('set', $ServiceName, 'AppRestartDelay', '5000')
Set-NssmValue -NssmPath $nssmPath -Arguments @('set', $ServiceName, 'AppExit', 'Default', 'Restart')

$startMode = if ($NoAutoStart) { 'SERVICE_DEMAND_START' } else { 'SERVICE_AUTO_START' }
Set-NssmValue -NssmPath $nssmPath -Arguments @('set', $ServiceName, 'Start', $startMode)
Set-NssmValue -NssmPath $nssmPath -Arguments @(
    'set',
    $ServiceName,
    'AppEnvironmentExtra',
    'PYTHONUNBUFFERED=1',
    ("RUNNER_PROFILE_CLASS={0}" -f $RunnerProfile),
    ("RUNNER_API_PORT={0}" -f $ApiPort),
    ("RUNNER_BRIDGE_PORT={0}" -f $BridgePort),
    ("SPIDER_CLUSTER_SERVICE={0}" -f $ServiceName),
    ("SPIDER_WATCHDOG={0}" -f $watchdogPath),
    ("SPIDER_PYTHON={0}" -f $pythonPath),
    ("RUNNER_VERSION={0}" -f $RunnerVersion),
    ("RUNNER_GIT_SHA={0}" -f $RunnerGitSha),
    ("RUNNER_BUILD_TIME={0}" -f $RunnerBuildTime)
)

if ($StartNow) {
    Stop-ServiceIfRunning -NssmPath $nssmPath -Name $ServiceName
    & $nssmPath start $ServiceName | Out-Null
    Start-Sleep -Seconds 2
}

$status = Get-Service -Name $ServiceName -ErrorAction Stop
[pscustomobject]@{
    service_name = $ServiceName
    status = $status.Status
    start_mode = $startMode
    python = $pythonPath
    watchdog = $watchdogPath
    repo_root = $repoRoot
    runner_profile = $RunnerProfile
    api_port = $ApiPort
    bridge_port = $BridgePort
    log_dir = $serviceLogDir
    runner_version = $RunnerVersion
    runner_git_sha = $RunnerGitSha
    runner_build_time = $RunnerBuildTime
} | Format-List
