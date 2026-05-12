param(
    [string]$RepoRoot = (Join-Path $PSScriptRoot ".."),
    [string]$OutputRoot = "",
    [switch]$Clean,
    [switch]$IncludeRuntimeBackups
)

$ErrorActionPreference = "Stop"

if (-not $OutputRoot) {
    $OutputRoot = Join-Path $RepoRoot "debug_logs\mt5_runtime_logs"
}

$RepoRoot = (Resolve-Path $RepoRoot).Path
$OutputRoot = [System.IO.Path]::GetFullPath($OutputRoot)

if ($Clean -and (Test-Path $OutputRoot)) {
    # Only clean the collected debug folder; never touch original runtime logs.
    Remove-Item -LiteralPath $OutputRoot -Recurse -Force
}

New-Item -ItemType Directory -Force -Path $OutputRoot | Out-Null

$manifest = New-Object System.Collections.Generic.List[object]

function Convert-ToSafeName {
    param([string]$Value)
    $safe = $Value -replace '^[A-Za-z]:\\?', ''
    $safe = $safe -replace '[\\/:*?"<>|]+', '__'
    $safe = $safe -replace '\s+', '_'
    return $safe.Trim('_')
}

function Copy-LogFile {
    param(
        [string]$Source,
        [string]$Group
    )
    if (-not (Test-Path -LiteralPath $Source -PathType Leaf)) {
        return
    }
    $sourceItem = Get-Item -LiteralPath $Source
    $relative = $Source
    if ($Source.StartsWith($RepoRoot, [System.StringComparison]::OrdinalIgnoreCase)) {
        $relative = $Source.Substring($RepoRoot.Length).TrimStart('\')
    }
    $destName = "{0}__{1}" -f $Group, (Convert-ToSafeName $relative)
    $dest = Join-Path $OutputRoot $destName
    Copy-Item -LiteralPath $Source -Destination $dest -Force
    $manifest.Add([pscustomobject]@{
        Group = $Group
        Source = $Source
        Destination = $dest
        LastWriteTime = $sourceItem.LastWriteTime.ToString("yyyy-MM-dd HH:mm:ss")
        Bytes = $sourceItem.Length
    }) | Out-Null
}

function Copy-LogTree {
    param(
        [string]$Root,
        [string]$Group,
        [string[]]$Include = @("*.log", "*.log.*", "*.err", "*.err.*", "*.out", "*.out.*", "*.json", "*.txt", "*.csv")
    )
    if (-not (Test-Path -LiteralPath $Root -PathType Container)) {
        return
    }
    # Keep this collector log-only. MT5 slot folders also contain heavy runtime data
    # (*.dat, *.hcc, cache files); copying those makes debug bundles huge and noisy.
    Get-ChildItem -LiteralPath $Root -Recurse -File -ErrorAction SilentlyContinue |
        Where-Object {
            $fileName = $_.Name
            @($Include | Where-Object { $fileName -like $_ }).Count -gt 0
        } |
        ForEach-Object { Copy-LogFile -Source $_.FullName -Group $Group }
}

function Add-AuditFile {
    param(
        [System.Collections.Generic.List[object]]$Audit,
        [string]$Name,
        [string]$Path,
        [bool]$Required,
        [string]$Why
    )
    $exists = Test-Path -LiteralPath $Path -PathType Leaf
    $item = $null
    if ($exists) {
        $item = Get-Item -LiteralPath $Path
    }
    $Audit.Add([pscustomobject]@{
        Type = "file"
        Name = $Name
        Required = $Required
        Status = if ($exists) { "OK" } elseif ($Required) { "MISSING_REQUIRED" } else { "MISSING_OPTIONAL" }
        Count = if ($exists) { 1 } else { 0 }
        Bytes = if ($item) { $item.Length } else { 0 }
        LastWriteTime = if ($item) { $item.LastWriteTime.ToString("yyyy-MM-dd HH:mm:ss") } else { "" }
        Path = $Path
        Why = $Why
    }) | Out-Null
}

function Add-AuditPattern {
    param(
        [System.Collections.Generic.List[object]]$Audit,
        [string]$Name,
        [string]$Pattern,
        [bool]$Required,
        [string]$Why
    )
    $items = @(Get-ChildItem -Path $Pattern -File -ErrorAction SilentlyContinue)
    $totalBytes = ($items | Measure-Object -Property Length -Sum).Sum
    $latest = $items | Sort-Object LastWriteTime -Descending | Select-Object -First 1
    $Audit.Add([pscustomobject]@{
        Type = "pattern"
        Name = $Name
        Required = $Required
        Status = if ($items.Count -gt 0) { "OK" } elseif ($Required) { "MISSING_REQUIRED" } else { "MISSING_OPTIONAL" }
        Count = $items.Count
        Bytes = if ($totalBytes) { $totalBytes } else { 0 }
        LastWriteTime = if ($latest) { $latest.LastWriteTime.ToString("yyyy-MM-dd HH:mm:ss") } else { "" }
        Path = $Pattern
        Why = $Why
    }) | Out-Null
}

function Write-ProductLogAudit {
    param(
        [string]$RepoRoot,
        [string]$OutputRoot
    )
    $audit = New-Object System.Collections.Generic.List[object]

    Add-AuditFile $audit "NSSM service stdout" (Join-Path $RepoRoot "logs\nssm-system-watchdog.out.log") $true "Service-level startup/restart visibility."
    Add-AuditFile $audit "NSSM service stderr" (Join-Path $RepoRoot "logs\nssm-system-watchdog.err.log") $true "Service-level Python/NSSM errors."
    Add-AuditFile $audit "System watchdog" (Join-Path $RepoRoot "logs\system_watchdog.log") $true "Top-level Windows service watchdog decisions."
    Add-AuditFile $audit "Node control detached stdout" (Join-Path $RepoRoot "logs\node_control.detached.out.log") $true "Runner manager detached process stdout."
    Add-AuditFile $audit "Node control detached stderr" (Join-Path $RepoRoot "logs\node_control.detached.err.log") $true "Runner manager detached process stderr."
    Add-AuditFile $audit "Interactive verification guard stdout" (Join-Path $RepoRoot "logs\interactive_verification_guard.out.log") $false "Only active when the interactive template guard writes stdout."
    Add-AuditFile $audit "Interactive verification guard stderr" (Join-Path $RepoRoot "logs\interactive_verification_guard.err.log") $false "Only active when the interactive template guard writes stderr."

    Add-AuditFile $audit "Runner manager" (Join-Path $RepoRoot "runner\logs\runner_manager.log") $true "Redis command path, slot selection, worker spawn, runner lifecycle."
    Add-AuditFile $audit "Central errors" (Join-Path $RepoRoot "runner\logs\errors\central_errors.log") $true "Cross-component ERROR log for fast production triage."
    Add-AuditFile $audit "Gateway" (Join-Path $RepoRoot "runner\logs\gateway.log") $false "Redis gateway mode only."
    Add-AuditFile $audit "Orchestrator" (Join-Path $RepoRoot "runner\logs\orchestrator.log") $false "Legacy/local job watcher mode; optional for current service path."
    Add-AuditFile $audit "Template verification worker" (Join-Path $RepoRoot "runner\logs\template_verification_worker.log") $false "Created when template verification worker runs."
    Add-AuditFile $audit "Interactive verification worker" (Join-Path $RepoRoot "runner\logs\interactive_verification_worker.log") $false "Created when interactive verification handoff runs."
    Add-AuditFile $audit "Interactive start worker" (Join-Path $RepoRoot "runner\logs\interactive_start_worker.log") $false "Created when interactive start handoff runs."
    Add-AuditFile $audit "Runner metrics" (Join-Path $RepoRoot "runner\logs\runner_metrics.json") $false "Optional metrics snapshot if LogMetricsCollector is enabled."

    Add-AuditPattern $audit "Slot worker logs" (Join-Path $RepoRoot "runner\logs\slots\*.log*") $true "One file per active/used slot worker."
    Add-AuditPattern $audit "Account logs" (Join-Path $RepoRoot "runner\logs\accounts\*.log*") $true "One file per traded/logged account."
    Add-AuditPattern $audit "Interactive runtime worker logs" (Join-Path $RepoRoot "runner\logs\interactive_runtime_workers\*.log*") $false "Created only by interactive runtime workers."
    Add-AuditPattern $audit "Legacy watchdog logs" (Join-Path $RepoRoot "runner\logs\watchdog_*.log*") $false "Only present if runner.watchdog legacy mode is used."
    Add-AuditPattern $audit "Legacy component stdout logs" (Join-Path $RepoRoot "runner\logs\*_stdout.log*") $false "Only present if runner.watchdog starts child components."

    Add-AuditPattern $audit "MT5 slot terminal logs" (Join-Path $RepoRoot "engineer\slots\slot_*\logs\*.log") $true "Native MT5 terminal logs per slot."
    Add-AuditPattern $audit "MT5 slot MQL5 logs" (Join-Path $RepoRoot "engineer\slots\slot_*\MQL5\logs\*.log") $false "EA/script log area; depends on bot/MQL activity."
    Add-AuditPattern $audit "MT5 slot tester logs" (Join-Path $RepoRoot "engineer\slots\slot_*\Tester\logs\*.log") $false "Strategy tester only; usually empty in production runner."
    Add-AuditPattern $audit "MT5 template terminal logs" (Join-Path $RepoRoot "engineer\templates\templates\logs\*.log") $true "Native MT5 terminal logs for golden template."
    Add-AuditPattern $audit "MT5 template MQL5 logs" (Join-Path $RepoRoot "engineer\templates\templates\MQL5\logs\*.log") $false "EA/script log area for golden template."

    $auditPath = Join-Path $OutputRoot "_product_log_audit.csv"
    $audit | Sort-Object Required, Status, Name -Descending | Export-Csv -LiteralPath $auditPath -NoTypeInformation -Encoding UTF8

    $missingPath = Join-Path $OutputRoot "_MISSING_PRODUCT_LOGS.md"
    $missingRequired = @($audit | Where-Object { $_.Status -eq "MISSING_REQUIRED" })
    $missingOptional = @($audit | Where-Object { $_.Status -eq "MISSING_OPTIONAL" })
    $lines = New-Object System.Collections.Generic.List[string]
    $lines.Add("# Product Log Audit") | Out-Null
    $lines.Add("") | Out-Null
    $lines.Add("GeneratedAt=$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')") | Out-Null
    $lines.Add("RepoRoot=$RepoRoot") | Out-Null
    $lines.Add("") | Out-Null
    if ($missingRequired.Count -eq 0) {
        $lines.Add("## Missing Required") | Out-Null
        $lines.Add("") | Out-Null
        $lines.Add("Không thiếu log bắt buộc cho vận hành hiện tại.") | Out-Null
    } else {
        $lines.Add("## Missing Required") | Out-Null
        foreach ($row in $missingRequired) {
            $lines.Add("- $($row.Name): $($row.Path) - $($row.Why)") | Out-Null
        }
    }
    $lines.Add("") | Out-Null
    $lines.Add("## Missing Optional") | Out-Null
    if ($missingOptional.Count -eq 0) {
        $lines.Add("") | Out-Null
        $lines.Add("Không thiếu log optional.") | Out-Null
    } else {
        foreach ($row in $missingOptional) {
            $lines.Add("- $($row.Name): $($row.Path) - $($row.Why)") | Out-Null
        }
    }
    $lines.Add("") | Out-Null
    $lines.Add("Chi tiết đầy đủ nằm trong _product_log_audit.csv.") | Out-Null
    $lines | Set-Content -LiteralPath $missingPath -Encoding UTF8
}

# Service/watchdog/node-control logs.
Copy-LogTree -Root (Join-Path $RepoRoot "logs") -Group "service"

# Runner logs: manager, slot logs, account logs, central errors.
Copy-LogTree -Root (Join-Path $RepoRoot "runner\logs") -Group "runner"

# MT5 native terminal logs for slots and template.
Copy-LogTree -Root (Join-Path $RepoRoot "engineer\slots") -Group "mt5_slots" -Include @("*.log", "*.log.*", "*.txt")
Copy-LogTree -Root (Join-Path $RepoRoot "engineer\templates") -Group "mt5_template" -Include @("*.log", "*.log.*", "*.txt")

# Runtime backups can be very large. By default we index them instead of copying
# everything, so the debug bundle does not fill the server disk during go-live.
$runtimeBackupsRoot = Join-Path $RepoRoot "runtime_backups"
if ($IncludeRuntimeBackups) {
    Copy-LogTree -Root $runtimeBackupsRoot -Group "runtime_backups" -Include @("*.log", "*.json", "*.txt")
} elseif (Test-Path -LiteralPath $runtimeBackupsRoot -PathType Container) {
    Get-ChildItem -LiteralPath $runtimeBackupsRoot -Recurse -File -ErrorAction SilentlyContinue |
        Select-Object FullName, LastWriteTime, Length |
        Export-Csv -LiteralPath (Join-Path $OutputRoot "_runtime_backups_index.csv") -NoTypeInformation -Encoding UTF8
}

$manifestPath = Join-Path $OutputRoot "_manifest.csv"
$manifest | Sort-Object Group, Source | Export-Csv -LiteralPath $manifestPath -NoTypeInformation -Encoding UTF8
Write-ProductLogAudit -RepoRoot $RepoRoot -OutputRoot $OutputRoot

$readmePath = Join-Path $OutputRoot "_README.txt"
@(
    "MT5 runtime debug log bundle",
    "GeneratedAt=$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')",
    "RepoRoot=$RepoRoot",
    "OutputRoot=$OutputRoot",
    "",
    "File naming:",
    "  <group>__<original-relative-path-with-safe-separators>",
    "",
    "Important groups:",
    "  service          = NSSM/system_watchdog/node_control/interactive guard logs",
    "  runner           = runner_manager, slot logs, account logs, central_errors",
    "  mt5_slots        = native MT5 logs under engineer\slots",
    "  mt5_template     = native MT5 template logs",
    "  runtime_backups  = copied only when running this script with -IncludeRuntimeBackups",
    "",
    "Use _manifest.csv to map each copied file back to its original source.",
    "Use _product_log_audit.csv to see required/optional product logs.",
    "Use _MISSING_PRODUCT_LOGS.md for a quick missing-log summary.",
    "Use _runtime_backups_index.csv to find large backup/event files without duplicating them."
) | Set-Content -LiteralPath $readmePath -Encoding UTF8

[pscustomobject]@{
    OutputRoot = $OutputRoot
    FilesCopied = $manifest.Count
    Manifest = $manifestPath
    Readme = $readmePath
}
