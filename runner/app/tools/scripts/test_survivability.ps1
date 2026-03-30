param (
    [string]$ProfileId = ""
)

if ($ProfileId -eq "") {
    Write-Host "Vui long cung cap Profile ID cua Bot Test. VD: .\test_survivability.ps1 -ProfileId 'prof_test_123'" -ForegroundColor Yellow
    exit
}

Write-Host "=== BẮT ĐẦU TEST RESTART SURVIVABILITY ===" -ForegroundColor Cyan

# 1. Tìm MT5 Process thuộc về Profile ID này
Write-Host "`n[1] TRẠNG THÁI TRƯỚC KHI RESTART:"
$Process = Get-CimInstance Win32_Process -Filter "Name = 'terminal64.exe'" | Where-Object { $_.CommandLine -match $ProfileId }

if (-not $Process) {
    Write-Host "Không tìm thấy tiến trình terminal64.exe nào đang chạy cho profile: $ProfileId" -ForegroundColor Red
    exit
}

$PidBefore = $Process.ProcessId
$StartBefore = $Process.CreationDate
Write-Host "  -> Profile : $ProfileId"
Write-Host "  -> PID MT5 : $PidBefore"
Write-Host "  -> Start   : $StartBefore"
Write-Host "  -> CmdLine : $($Process.CommandLine)"

# 2. Thực hiện Restart Service
Write-Host "`n[2] TIẾN HÀNH RESTART SPIDER_CONSUMER VÀ SPIDER_MONITOR..." -ForegroundColor Yellow
Restart-Service -Name "Spider_Consumer" -Force
Restart-Service -Name "Spider_Monitor" -Force
Write-Host "  -> Đã Restart thành công. Đợi 3 giây để hệ thống nhận diện lại slot..."
Start-Sleep -Seconds 3

# 3. Kiểm tra lại MT5 Process
Write-Host "`n[3] TRẠNG THÁI SAU KHI RESTART:"
$ProcessAfter = Get-CimInstance Win32_Process -Filter "ProcessId = $PidBefore AND Name = 'terminal64.exe'"
if ($ProcessAfter) {
    Write-Host "  -> KẾT QUẢ PASS: MT5 (PID: $PidBefore) VẪN SỐNG BÌNH THƯỜNG!" -ForegroundColor Green
} else {
    Write-Host "  -> KẾT QUẢ FAIL: MT5 đã bị kill theo quá trình restart service." -ForegroundColor Red
}