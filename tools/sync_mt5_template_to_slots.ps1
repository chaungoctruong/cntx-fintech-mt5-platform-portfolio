param(
    [string]$RepoRoot = "C:\hatang\hethongwindownsmt5",
    [string]$TemplateRoot = "",
    [string]$SlotsRoot = "",
    [switch]$IncludeAccountsDat,
    [switch]$SkipGuardRestart
)

$ErrorActionPreference = "Stop"

function Resolve-StrictPath([string]$PathValue) {
    return (Resolve-Path -LiteralPath $PathValue).Path
}

function Assert-ChildPath([string]$Child, [string]$Parent, [string]$Label) {
    $childFull = [System.IO.Path]::GetFullPath($Child)
    $parentFull = [System.IO.Path]::GetFullPath($Parent).TrimEnd('\') + '\'
    if (-not $childFull.StartsWith($parentFull, [System.StringComparison]::OrdinalIgnoreCase)) {
        throw "$Label is outside expected parent: $childFull"
    }
}

function Get-RelativePath([string]$BasePath, [string]$FullPath) {
    $baseUri = [Uri](([System.IO.Path]::GetFullPath($BasePath).TrimEnd('\') + '\'))
    $fullUri = [Uri]([System.IO.Path]::GetFullPath($FullPath))
    return [Uri]::UnescapeDataString($baseUri.MakeRelativeUri($fullUri).ToString()).Replace('/', '\')
}

function Test-TerminalUnderRoot([string]$RootPath) {
    $rootFull = [System.IO.Path]::GetFullPath($RootPath).TrimEnd('\') + '\'
    $matches = @()
    Get-Process -Name terminal64 -ErrorAction SilentlyContinue | ForEach-Object {
        $path = ""
        try { $path = $_.Path } catch { $path = "" }
        if ($path -and [System.IO.Path]::GetFullPath($path).StartsWith($rootFull, [System.StringComparison]::OrdinalIgnoreCase)) {
            $matches += $_
        }
    }
    return $matches
}

$RepoRoot = Resolve-StrictPath $RepoRoot
$guardTaskName = "CntxInteractiveVerificationGuard"
try {
    schtasks /End /TN $guardTaskName | Out-Null
    Start-Sleep -Seconds 2
} catch {
}

if (-not $TemplateRoot) {
    $TemplateRoot = Join-Path $RepoRoot "engineer\templates\templates"
}
if (-not $SlotsRoot) {
    $SlotsRoot = Join-Path $RepoRoot "engineer\slots"
}

$TemplateRoot = Resolve-StrictPath $TemplateRoot
$SlotsRoot = Resolve-StrictPath $SlotsRoot
Assert-ChildPath $TemplateRoot $RepoRoot "TemplateRoot"
Assert-ChildPath $SlotsRoot $RepoRoot "SlotsRoot"

$terminal = Join-Path $TemplateRoot "terminal64.exe"
$servers = Join-Path $TemplateRoot "Config\servers.dat"
if (-not (Test-Path -LiteralPath $terminal -PathType Leaf)) {
    throw "Template missing terminal64.exe: $terminal"
}
if (-not (Test-Path -LiteralPath $servers -PathType Leaf)) {
    throw "Template missing Config\servers.dat. Finish broker setup in template MT5 first."
}

$running = @()
$running += Test-TerminalUnderRoot $TemplateRoot
$running += Test-TerminalUnderRoot $SlotsRoot
if ($running.Count -gt 0) {
    $running | Select-Object Id, SessionId, Path | Format-Table -AutoSize | Out-String | Write-Host
    throw "Close all template/slot terminal64.exe processes before syncing template to slots."
}

$timestamp = Get-Date -Format "yyyyMMdd_HHmmss"
$backupRoot = Join-Path $RepoRoot "runtime_backups\template_slot_sync_$timestamp"
New-Item -ItemType Directory -Force -Path $backupRoot | Out-Null

$excludeDirs = @("logs")
$excludeFiles = @("terminal.lic")
if (-not $IncludeAccountsDat) {
    $excludeFiles += "accounts.dat"
}

$slots = Get-ChildItem -LiteralPath $SlotsRoot -Directory -Filter "slot_*" | Sort-Object Name
if ($slots.Count -eq 0) {
    throw "No slot_* directories found under $SlotsRoot"
}

foreach ($slot in $slots) {
    Assert-ChildPath $slot.FullName $SlotsRoot "Slot"
    $slotBackup = Join-Path $backupRoot $slot.Name
    Copy-Item -LiteralPath $slot.FullName -Destination $slotBackup -Recurse -Force

    Get-ChildItem -LiteralPath $slot.FullName -Force | Remove-Item -Recurse -Force

    Get-ChildItem -LiteralPath $TemplateRoot -Recurse -Force | ForEach-Object {
        $relative = Get-RelativePath $TemplateRoot $_.FullName
        if (-not $relative) {
            return
        }
        $firstPart = ($relative -split "\\")[0]
        if ($excludeDirs -contains $firstPart) {
            return
        }
        if (-not $_.PSIsContainer -and ($excludeFiles -contains $_.Name)) {
            return
        }
        $target = Join-Path $slot.FullName $relative
        if ($_.PSIsContainer) {
            New-Item -ItemType Directory -Force -Path $target | Out-Null
            return
        }
        New-Item -ItemType Directory -Force -Path (Split-Path -Parent $target) | Out-Null
        Copy-Item -LiteralPath $_.FullName -Destination $target -Force
    }

    Write-Host "Synced $($slot.Name)"
}

Write-Host "DONE. Backup: $backupRoot"
if (-not $SkipGuardRestart) {
    try {
        schtasks /Run /TN $guardTaskName | Out-Null
        Write-Host "Restarted guard task: $guardTaskName"
    } catch {
        Write-Host "Guard task not restarted: $($_.Exception.Message)"
    }
}
