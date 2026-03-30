# Chi kiem tra encoding (khong sua file). De xac dinh file co phai UTF-16 LE hay khong.
# Chay: .\check_encoding.ps1
#      .\check_encoding.ps1 -Path "C:\path\to\template\config\terminal.ini"

param(
    [string]$TemplatePath = $env:TEMPLATES_ROOT,
    [string]$Path = ""
)

if ($Path -and (Test-Path $Path)) {
    $files = @($Path)
} elseif ($TemplatePath -and (Test-Path $TemplatePath)) {
    $files = @(
        (Join-Path $TemplatePath "config\terminal.ini"),
        (Join-Path $TemplatePath "Config\terminal.ini")
    ) | Where-Object { Test-Path $_ }
} else {
    Write-Host "Dung: .\check_encoding.ps1 -Path 'C:\...\config\terminal.ini'" -ForegroundColor Yellow
    Write-Host "  hoac set TEMPLATES_ROOT roi chay .\check_encoding.ps1" -ForegroundColor Yellow
    exit 1
}

foreach ($p in $files) {
    $bytes = [System.IO.File]::ReadAllBytes($p)
    $bom = "khong co"
    if ($bytes.Length -ge 2) {
        if ($bytes[0] -eq 0xFF -and $bytes[1] -eq 0xFE) { $bom = "UTF-16 LE (0xFF 0xFE) - System.Text.UnicodeEncoding" }
        elseif ($bytes[0] -eq 0xFE -and $bytes[1] -eq 0xFF) { $bom = "UTF-16 BE" }
        elseif ($bytes.Length -ge 3 -and $bytes[0] -eq 0xEF -and $bytes[1] -eq 0xBB -and $bytes[2] -eq 0xBF) { $bom = "UTF-8 BOM" }
    }
    $ro = (Get-Item $p -Force).IsReadOnly
    Write-Host "$p" -ForegroundColor Cyan
    Write-Host "  BOM/Encoding: $bom"
    Write-Host "  Read-only: $ro"
}
