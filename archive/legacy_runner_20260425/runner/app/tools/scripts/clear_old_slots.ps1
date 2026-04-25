# Xoa sach Slot cu de khong mang theo file .ini loi
# Chay: .\clear_old_slots.ps1
# Slots thuong o: MT5_INSTANCES_DIR hoac ...\engineer\slots

param(
    [string]$SlotsRoot = $env:MT5_INSTANCES_DIR
)

$scriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$appDir = Split-Path -Parent (Split-Path -Parent $scriptDir)
if (-not $SlotsRoot) {
    $SlotsRoot = Join-Path $appDir "engineer\slots"
}
if (-not (Test-Path $SlotsRoot)) {
    Write-Host "[WARN] Thu muc slots khong ton tai: $SlotsRoot" -ForegroundColor Yellow
    exit 0
}

Write-Host "[INFO] Dang xoa noi dung cac slot trong: $SlotsRoot" -ForegroundColor Cyan
Get-ChildItem -Path $SlotsRoot -Directory -Filter "slot_*" | ForEach-Object {
    $slot = $_.FullName
    Write-Host "  Xoa slot: $($_.Name)" -ForegroundColor Gray
    Get-ChildItem -Path $slot -Recurse -Force -ErrorAction SilentlyContinue | Remove-Item -Recurse -Force -ErrorAction SilentlyContinue
    Get-ChildItem -Path $slot -Force -ErrorAction SilentlyContinue | Remove-Item -Force -ErrorAction SilentlyContinue
}
Write-Host "[DONE] Slot cu da duoc xoa sach. Tiep theo: chay fix_template_terminal_ini.ps1 roi bat Orchestrator." -ForegroundColor Green
