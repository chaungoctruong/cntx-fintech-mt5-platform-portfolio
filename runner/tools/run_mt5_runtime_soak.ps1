param(
    [int]$Slots = 10,
    [int]$DurationMinutes = 30,
    [int]$IntervalMinutes = 5,
    [string]$Python = "C:\Users\Administrator\AppData\Local\Programs\Python\Python312\python.exe"
)

$ErrorActionPreference = "Stop"

$repoRoot = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot "..\..")).Path
$logDir = Join-Path $repoRoot "runner\logs"
$slotsRoot = Join-Path $repoRoot "engineer\slots"
$pausePath = Join-Path $repoRoot "logs\warm_guard.pause"

if (-not (Test-Path -LiteralPath $Python)) {
    throw "Python not found: $Python"
}

if ($Slots -lt 1) {
    throw "Slots must be >= 1"
}

if ($IntervalMinutes -lt 0) {
    throw "IntervalMinutes must be >= 0"
}

if ($DurationMinutes -lt 0) {
    throw "DurationMinutes must be >= 0"
}

New-Item -ItemType Directory -Force -Path $logDir | Out-Null

$stamp = Get-Date -Format "yyyyMMdd_HHmmss"
$reportPath = Join-Path $logDir "mt5_runtime_soak_${Slots}_slots_$stamp.jsonl"
$summaryPath = Join-Path $logDir "mt5_runtime_soak_${Slots}_slots_${stamp}_summary.json"

if ($IntervalMinutes -eq 0) {
    $snapshotCount = 1
} else {
    $snapshotCount = [int][Math]::Floor($DurationMinutes / $IntervalMinutes) + 1
}

$cores = [Environment]::ProcessorCount
$prevCpu = $null
$prevTime = $null
$failures = New-Object System.Collections.Generic.List[string]

for ($i = 0; $i -lt $snapshotCount; $i++) {
    $now = Get-Date
    $raw = & $Python -m runner.app.warm_pool_report --slots $Slots
    if ($LASTEXITCODE -ne 0) {
        throw "warm_pool_report failed exit_code=$LASTEXITCODE"
    }

    $report = $raw | ConvertFrom-Json
    $slotRows = @($report.slots)
    $slotPids = @(
        $slotRows |
            Where-Object { $_.running -and $_.path -like "$slotsRoot*" } |
            Select-Object -ExpandProperty pid
    )

    $processRows = @()
    if ($slotPids.Count -gt 0) {
        $processRows = @(Get-Process -Id $slotPids -ErrorAction SilentlyContinue)
    }

    $cpuTotal = [double](($processRows | Measure-Object -Property CPU -Sum).Sum)
    $cpuPercent = $null
    if ($null -ne $prevCpu -and $null -ne $prevTime) {
        $elapsedSeconds = ($now - $prevTime).TotalSeconds
        if ($elapsedSeconds -gt 0 -and $cores -gt 0) {
            $cpuPercent = [Math]::Round((($cpuTotal - $prevCpu) / ($elapsedSeconds * $cores)) * 100, 3)
        }
    }
    $prevCpu = $cpuTotal
    $prevTime = $now

    $readySlots = @($slotRows | Where-Object { $_.slot_state -eq "READY" }).Count
    $degradedSlots = @($slotRows | Where-Object { $_.slot_state -eq "DEGRADED" }).Count
    $missingCount = @($report.missing_slots).Count
    $outOfPolicyCount = @($report.out_of_policy_slots).Count
    $pauseExists = Test-Path -LiteralPath $pausePath

    if (
        $report.running_slots -ne $Slots -or
        $readySlots -ne $Slots -or
        $degradedSlots -ne 0 -or
        $missingCount -ne 0 -or
        $outOfPolicyCount -ne 0 -or
        $slotPids.Count -ne $Slots
    ) {
        $failures.Add(
            "snapshot=$i running=$($report.running_slots) ready=$readySlots degraded=$degradedSlots missing=$missingCount out_of_policy=$outOfPolicyCount terminals=$($slotPids.Count)"
        )
    }

    $snapshot = [PSCustomObject]@{
        timestamp = $now.ToString("o")
        snapshot_index = $i
        elapsed_min = $i * $IntervalMinutes
        requested_slots = $report.requested_slots
        running_slots = $report.running_slots
        ready_slots = $readySlots
        degraded_slots = $degradedSlots
        missing_slots = $report.missing_slots
        out_of_policy_count = $outOfPolicyCount
        out_of_policy_slots = $report.out_of_policy_slots
        terminal_count = $slotPids.Count
        terminal_cpu_seconds_total = [Math]::Round($cpuTotal, 3)
        terminal_cpu_percent_since_last = $cpuPercent
        logical_cpu_count = $cores
        total_rss_mb = $report.total_rss_mb
        total_private_mb = $report.total_private_mb
        average_rss_mb = $report.average_rss_mb
        average_private_mb = $report.average_private_mb
        system_memory = $report.system_memory
        warm_guard_pause_exists = $pauseExists
        slots = @(
            $slotRows |
                Select-Object slot_id, running, pid, path, rss_mb, private_mb, uptime_sec, slot_state, last_reason, mode
        )
    }

    Add-Content -LiteralPath $reportPath -Value ($snapshot | ConvertTo-Json -Depth 8 -Compress) -Encoding UTF8

    Write-Output (
        "snapshot={0} elapsed_min={1} running={2} ready={3} degraded={4} out_of_policy={5} terminals={6} rss_mb={7} private_mb={8} cpu_pct={9} pause={10}" -f
        $i,
        ($i * $IntervalMinutes),
        $report.running_slots,
        $readySlots,
        $degradedSlots,
        $outOfPolicyCount,
        $slotPids.Count,
        $report.total_rss_mb,
        $report.total_private_mb,
        $cpuPercent,
        $pauseExists
    )

    if ($i -lt ($snapshotCount - 1) -and $IntervalMinutes -gt 0) {
        Start-Sleep -Seconds ($IntervalMinutes * 60)
    }
}

$summary = [PSCustomObject]@{
    started_at = $stamp
    finished_at = (Get-Date).ToString("o")
    report_path = $reportPath
    summary_path = $summaryPath
    slots = $Slots
    duration_min = $DurationMinutes
    interval_min = $IntervalMinutes
    snapshots = $snapshotCount
    pass = ($failures.Count -eq 0)
    failures = @($failures)
    warm_guard_pause_exists = (Test-Path -LiteralPath $pausePath)
}

$summary | ConvertTo-Json -Depth 5 | Set-Content -LiteralPath $summaryPath -Encoding UTF8

Write-Output "SOAK_REPORT=$reportPath"
Write-Output "SOAK_SUMMARY=$summaryPath"

if ($failures.Count -gt 0) {
    throw ("soak failed: " + ($failures -join "; "))
}
