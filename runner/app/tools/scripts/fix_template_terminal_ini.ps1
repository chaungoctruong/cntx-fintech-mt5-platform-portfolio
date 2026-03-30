# Chot ha: Kiem tra encoding terminal.ini -> UTF-16 LE -> Read-only
# Chay: .\fix_template_terminal_ini.ps1
# Hoac: .\fix_template_terminal_ini.ps1 -TemplatePath "C:\path\to\TEMPLATES_ROOT"

param(
    [string]$TemplatePath = $env:TEMPLATES_ROOT
)

if (-not $TemplatePath -or -not (Test-Path $TemplatePath)) {
    Write-Host "[ERROR] TEMPLATES_ROOT chua set hoac thu muc khong ton tai." -ForegroundColor Red
    Write-Host "  Vi du: `$env:TEMPLATES_ROOT = 'C:\he_thong_spider\mt5_template'" -ForegroundColor Yellow
    exit 1
}

$candidates = @(
    (Join-Path $TemplatePath "config\terminal.ini"),
    (Join-Path $TemplatePath "Config\terminal.ini")
)

foreach ($p in $candidates) {
    if (-not (Test-Path $p)) { continue }

    Write-Host "`n[FILE] $p" -ForegroundColor Cyan
    $bytes = [System.IO.File]::ReadAllBytes($p)
    $utf16LeBom = ($bytes.Length -ge 2 -and $bytes[0] -eq 0xFF -and $bytes[1] -eq 0xFE)

    $item = Get-Item $p -Force
    if ($item.IsReadOnly) { $item.Attributes = $item.Attributes -band (-bnot [System.IO.FileAttributes]::ReadOnly) }

    if ($utf16LeBom) {
        Write-Host "  Encoding: UTF-16 LE (BOM OK) - System.Text.UnicodeEncoding" -ForegroundColor Green
    } else {
        Write-Host "  Encoding: SAI (khong phai UTF-16 LE BOM). Dang chuyen sang UTF-16 LE..." -ForegroundColor Yellow
        $fi = Get-Item $p -Force
        if ($fi.IsReadOnly) { $fi.Attributes = $fi.Attributes -band (-bnot [System.IO.FileAttributes]::ReadOnly) }
        $encodings = @(
            [System.Text.Encoding]::UTF8,
            [System.Text.Encoding]::Unicode,
            [System.Text.Encoding]::GetEncoding(1252)
        )
        $content = $null
        foreach ($enc in $encodings) {
            try {
                $content = $enc.GetString($bytes)
                if ($content.Length -gt 0) { break }
            } catch {}
        }
        if (-not $content) { $content = [System.Text.Encoding]::UTF8.GetString($bytes) }
        $utf16Le = [System.Text.Encoding]::Unicode
        [System.IO.File]::WriteAllText($p, $content, $utf16Le)
        Write-Host "  Da ghi lai file voi UTF-16 LE (Unicode)." -ForegroundColor Green
    }

    $item = Get-Item $p -Force
    if ($item.IsReadOnly) {
        Write-Host "  Read-only: Da bat san." -ForegroundColor Green
    } else {
        $item.Attributes = $item.Attributes -bor [System.IO.FileAttributes]::ReadOnly
        Write-Host "  Read-only: Da dat thanh cong (khoa tay MT5)." -ForegroundColor Green
    }
}

Write-Host "`n[DONE] Xu ly template terminal.ini xong. Hay khoi dong lai Orchestrator va quan sat Slot 01." -ForegroundColor Cyan
