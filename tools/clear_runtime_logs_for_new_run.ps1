param(
    [string]$RepoRoot = (Join-Path $PSScriptRoot ".."),
    [switch]$NoArchive
)

$ErrorActionPreference = "Stop"

$RepoRoot = (Resolve-Path -LiteralPath $RepoRoot).Path
$DebugRoot = Join-Path $RepoRoot "debug_logs"
$ArchiveRoot = Join-Path $DebugRoot ("log_archive_before_clean_{0}" -f (Get-Date -Format "yyyyMMdd_HHmmss"))

function Test-IsRuntimeLogFile {
    param([System.IO.FileInfo]$File)

    $name = $File.Name
    $full = $File.FullName

    # Runtime logs only. Do not match MT5 data/config/cache files under slots/templates.
    if ($name -match '\.(log|out|err|txt)(\.\d+)?$') {
        return $true
    }

    # JSON is only considered log/report data inside the repo-level logs folders.
    if ($name -match '\.json$' -and ($full -like (Join-Path $RepoRoot "logs\*") -or $full -like (Join-Path $RepoRoot "runner\logs\*"))) {
        return $true
    }

    return $false
}

function Clear-FileContentSafe {
    param([string]$Path)

    try {
        # Truncate in-place so services with fixed log paths can continue writing new lines.
        [System.IO.File]::WriteAllText($Path, "")
        return "cleared"
    } catch {
        try {
            Clear-Content -LiteralPath $Path -Force -ErrorAction Stop
            return "cleared"
        } catch {
            return "failed: $($_.Exception.Message)"
        }
    }
}

$roots = @(
    (Join-Path $RepoRoot "logs"),
    (Join-Path $RepoRoot "runner\logs"),
    (Join-Path $RepoRoot "engineer\slots"),
    (Join-Path $RepoRoot "engineer\templates\templates")
)

$files = foreach ($root in $roots) {
    if (Test-Path -LiteralPath $root -PathType Container) {
        Get-ChildItem -LiteralPath $root -Recurse -File -Force -ErrorAction SilentlyContinue |
            Where-Object { Test-IsRuntimeLogFile $_ }
    }
}

$files = @($files | Sort-Object FullName -Unique)
$results = New-Object System.Collections.Generic.List[object]

if (-not $NoArchive) {
    New-Item -ItemType Directory -Force -Path $ArchiveRoot | Out-Null
}

foreach ($file in $files) {
    $relative = $file.FullName.Substring($RepoRoot.Length).TrimStart('\')
    $archivePath = ""

    if (-not $NoArchive) {
        $archivePath = Join-Path $ArchiveRoot $relative
        New-Item -ItemType Directory -Force -Path (Split-Path -Parent $archivePath) | Out-Null
        Copy-Item -LiteralPath $file.FullName -Destination $archivePath -Force
    }

    $status = Clear-FileContentSafe -Path $file.FullName
    $results.Add([pscustomobject]@{
        Source = $file.FullName
        Archive = $archivePath
        PreviousBytes = $file.Length
        Status = $status
    }) | Out-Null
}

if (-not $NoArchive) {
    $results | Export-Csv -LiteralPath (Join-Path $ArchiveRoot "_clear_manifest.csv") -NoTypeInformation -Encoding UTF8
}

[pscustomobject]@{
    RepoRoot = $RepoRoot
    FilesTouched = $files.Count
    PreviousBytes = ($files | Measure-Object -Property Length -Sum).Sum
    ArchiveRoot = if ($NoArchive) { "" } else { $ArchiveRoot }
    Failed = @($results | Where-Object { $_.Status -like "failed:*" }).Count
}
