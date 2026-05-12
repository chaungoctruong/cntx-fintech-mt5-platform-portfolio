[CmdletBinding(SupportsShouldProcess = $true, ConfirmImpact = "Medium")]
param(
    [ValidateNotNullOrEmpty()][string]$ServiceName = "CntxRunnerCluster",
    [ValidateRange(0, 300)][int]$PostStartWaitSeconds = 12,
    [ValidateRange(10, 300)][int]$ServiceTimeoutSeconds = 90,
    [switch]$NoTranscript
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"
$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$OpsLogDir = Join-Path $RepoRoot "logs\ops"
$TranscriptStarted = $false

function Write-Section([string]$Name) {
    Write-Host ""
    Write-Host "== $Name =="
}

function Assert-Administrator {
    $identity = [Security.Principal.WindowsIdentity]::GetCurrent()
    $principal = [Security.Principal.WindowsPrincipal]::new($identity)
    if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
        throw "Run this script from an elevated PowerShell session."
    }
}

function Wait-ServiceRunning([string]$Name, [int]$TimeoutSeconds) {
    $deadline = (Get-Date).AddSeconds($TimeoutSeconds)
    do {
        $service = Get-Service -Name $Name -ErrorAction Stop
        if ($service.Status -eq "Running") { return $service }
        Start-Sleep -Seconds 2
    } while ((Get-Date) -lt $deadline)
    throw "Service $Name did not reach Running within $TimeoutSeconds seconds. Current status: $($service.Status)"
}

function Get-RunnerPythonProcess {
    Get-CimInstance Win32_Process -Filter "name='python.exe'" |
        Where-Object { $_.CommandLine -match "runner\.system_watchdog|runner\.services\.node_control|interactive_verification_guard|runner\.app\.worker\.bootstrap" } |
        Select-Object ProcessId, CreationDate, CommandLine
}

try {
    Assert-Administrator
    if (-not $NoTranscript) {
        New-Item -ItemType Directory -Path $OpsLogDir -Force | Out-Null
        $transcript = Join-Path $OpsLogDir ("restart_all_{0}.log" -f (Get-Date -Format "yyyyMMdd_HHmmss"))
        try {
            Start-Transcript -Path $transcript -Append | Out-Null
            $TranscriptStarted = $true
        } catch {
            Write-Warning "Could not start transcript: $($_.Exception.Message)"
        }
    }

    Write-Section "Preflight"
    $startedAt = Get-Date
    $service = Get-Service -Name $ServiceName -ErrorAction Stop
    [pscustomobject]@{ Time = $startedAt; RepoRoot = $RepoRoot; ServiceName = $service.Name; ServiceStatus = $service.Status; StartType = $service.StartType } | Format-List

    Write-Section "Restart"
    if ($PSCmdlet.ShouldProcess($ServiceName, "Restart Windows runner service")) {
        Restart-Service -Name $ServiceName -Force -ErrorAction Stop
        Wait-ServiceRunning -Name $ServiceName -TimeoutSeconds $ServiceTimeoutSeconds | Out-Null
        if ($PostStartWaitSeconds -gt 0) { Start-Sleep -Seconds $PostStartWaitSeconds }
    }
    $WhatIfPreference = $false

    Write-Section "Service"
    Get-Service -Name $ServiceName | Select-Object Name, DisplayName, Status, StartType | Format-Table -AutoSize
    Write-Section "Runner Python Processes"
    Get-RunnerPythonProcess | Format-List
    Write-Section "MT5 Terminals"
    Get-Process terminal64 -ErrorAction SilentlyContinue | Select-Object Id, ProcessName, StartTime, Path | Format-Table -AutoSize
    Write-Section "Result"
    [pscustomobject]@{ Ok = $true; ServiceName = $ServiceName; CompletedAt = Get-Date; DurationSec = [math]::Round(((Get-Date) - $startedAt).TotalSeconds, 1) } | Format-List
} finally {
    if ($TranscriptStarted) { Stop-Transcript | Out-Null }
}
