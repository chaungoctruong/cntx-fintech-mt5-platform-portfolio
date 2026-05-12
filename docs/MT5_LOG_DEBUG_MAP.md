# Bản đồ nhật ký gỡ lỗi MT5

Tài liệu này dùng để gỡ lỗi và cải thiện luồng runner MT5 Windows: dịch vụ, đăng nhập MT5, bật/tắt bot, IPC, slot và môi trường giao dịch khi chạy.

Runtime root hiện tại:

```text
C:\hatang\hethongwindownsmt5
```

Không dùng nhầm path cũ:

```text
C:\Users\Administrator\Desktop\hatang\hethongwindownsmt5
```

## Nguyên tắc gỡ lỗi

- Không paste log có password/API key/token lên chat.
- Khi xem tiến trình `terminal64.exe`, chỉ xem `ExecutablePath`, tránh in `CommandLine` vì có thể chứa `/password:...`.
- Khi một lần bật bot lỗi, luôn đọc theo thứ tự:
  1. `logs\system_watchdog.log`
  2. `logs\node_control.detached.out.log`
  3. `runner\logs\runner_manager.log`
  4. `runner\logs\slots\slot_XX.log`
  5. `runner\logs\accounts\<login>.log`
  6. `runner\logs\errors\central_errors.log`
  7. `engineer\slots\slot_XX\logs\YYYYMMDD.log`

## 1. NSSM service log

File:

```text
C:\hatang\hethongwindownsmt5\logs\nssm-system-watchdog.out.log
C:\hatang\hethongwindownsmt5\logs\nssm-system-watchdog.err.log
```

Dùng để kiểm:

- Service `CntxRunnerCluster` có khởi động Python watchdog không.
- NSSM có lỗi start/stop app không.
- Python entrypoint có crash từ đầu không.

Lệnh xem nhanh:

```powershell
Get-Content C:\hatang\hethongwindownsmt5\logs\nssm-system-watchdog.out.log -Tail 120
Get-Content C:\hatang\hethongwindownsmt5\logs\nssm-system-watchdog.err.log -Tail 120
```

Mẫu nhật ký quan trọng:

```text
runner.system_watchdog
Traceback
ERROR
No such file
```

## 2. System watchdog log

File:

```text
C:\hatang\hethongwindownsmt5\logs\system_watchdog.log
```

Dùng để kiểm:

- Watchdog sống chưa.
- Watchdog có kéo `node_control` chưa.
- Watchdog có gọi `CntxInteractiveVerificationGuard` chưa.
- Dọn stale process/node-control có đúng không.

Lệnh xem nhanh:

```powershell
Get-Content C:\hatang\hethongwindownsmt5\logs\system_watchdog.log -Tail 160
```

Mẫu nhật ký quan trọng:

```text
node_control
interactive_verification_guard
CntxInteractiveVerificationGuard
stale
ERROR
WARNING
```

## 3. Node control log

File:

```text
C:\hatang\hethongwindownsmt5\logs\node_control.detached.out.log
C:\hatang\hethongwindownsmt5\logs\node_control.detached.err.log
```

Dùng để kiểm:

- `node_control` khởi động sạch, không lỗi import.
- Runner có heartbeat/register và bộ đọc hàng đợi Redis hoạt động.
- Backend có trả 401/403/5xx không.
- Runner có nhận START_BOT/STOP_BOT không.

Lệnh xem nhanh:

```powershell
Get-Content C:\hatang\hethongwindownsmt5\logs\node_control.detached.out.log -Tail 180
Get-Content C:\hatang\hethongwindownsmt5\logs\node_control.detached.err.log -Tail 120
```

Mẫu nhật ký quan trọng:

```text
heartbeat
register
command received
START_BOT
STOP_BOT
PLACE_ORDER
CLOSE_ORDER
401
403
Unauthorized
Traceback
```

## 4. Interactive verification guard log

File:

```text
C:\hatang\hethongwindownsmt5\logs\interactive_verification_guard.out.log
C:\hatang\hethongwindownsmt5\logs\interactive_verification_guard.err.log
```

Dùng để kiểm:

- Guard có chạy trong Session 1 không.
- Guard có preopen template MT5 không.
- Runtime launch request có được worker interactive nhận không.

Lưu ý: task phải trỏ đúng script:

```text
C:\hatang\hethongwindownsmt5\tools\run_interactive_verification_guard.ps1
```

Lệnh xem nhanh:

```powershell
Get-Content C:\hatang\hethongwindownsmt5\logs\interactive_verification_guard.out.log -Tail 120
Get-Content C:\hatang\hethongwindownsmt5\logs\interactive_verification_guard.err.log -Tail 120
```

Mẫu nhật ký quan trọng:

```text
template_preopen_status
started:
already_running
terminal_missing
interactive_verification_guard_session_mismatch
processed_runtime
```

## 5. Runner manager log

File:

```text
C:\hatang\hethongwindownsmt5\runner\logs\runner_manager.log
```

Dùng để kiểm luồng cấp cao:

- Backend gửi START_BOT xuống chưa.
- Slot nào được chọn.
- Worker interactive có được launch không.
- Manager có timeout vì slot chưa ready không.
- Stop bot có kill đúng slot terminal không.

Lệnh xem nhanh:

```powershell
Get-Content C:\hatang\hethongwindownsmt5\runner\logs\runner_manager.log -Tail 220
```

Grep theo một account/deployment:

```powershell
Get-Content C:\hatang\hethongwindownsmt5\runner\logs\runner_manager.log -Tail 400 |
  Select-String -Pattern '5205182|deployment_id=66|slot_08|START_BOT|RUNTIME_LAUNCH|TimeoutError|ERROR|WARNING'
```

Mẫu nhật ký quan trọng:

```text
[SLOT_MANAGER] start requested
[RUNTIME_LAUNCH] request=start_bot
queued interactive handoff target_session_id=1
source=interactive_worker
attached_terminal=True
attached_terminal=False
soft_stop_timeout
MT5 worker-managed slot did not become ready
state=bootstrapping
state=bootstrapping_attached_terminal
[SLOT_TERMINAL_KILL]
command dispatch failed
```

Ý nghĩa nhanh:

- `start requested`: backend/runner đã nhận lệnh bật bot.
- `queued interactive handoff`: đã chuyển việc sang Session 1.
- `attached_terminal=False`: worker mở slot mới.
- `attached_terminal=True`: worker attach terminal đang có.
- `soft_stop_timeout`: manager chờ không thấy ready, bắt đầu dừng worker.
- `did not become ready`: slot không qua được gate ready, thường do MT5 IPC/login/trade-ready.

## 6. Slot worker log

File:

```text
C:\hatang\hethongwindownsmt5\runner\logs\slots\slot_08.log
C:\hatang\hethongwindownsmt5\runner\logs\slots\slot_09.log
...
```

Dùng để kiểm chi tiết một slot:

- Copy template.
- Ghi credential/config.
- Mở MT5.
- Chờ terminal native log ready.
- Python IPC health.
- Attach/login/broker wait.
- Worker exit.

Lệnh xem slot mới nhất:

```powershell
Get-ChildItem C:\hatang\hethongwindownsmt5\runner\logs\slots -Filter *.log |
  Sort-Object LastWriteTime -Descending |
  Select-Object -First 5 Name,LastWriteTime,Length
```

Lệnh xem một slot:

```powershell
Get-Content C:\hatang\hethongwindownsmt5\runner\logs\slots\slot_08.log -Tail 260
```

Grep lỗi MT5/IPC:

```powershell
Get-Content C:\hatang\hethongwindownsmt5\runner\logs\slots\slot_08.log -Tail 400 |
  Select-String -Pattern 'MT5_INIT|IPC_HEALTH|IPC_1003|subprocess_probe|terminal_log_ready|MINIAPP_LOGIN|worker_exit|ERROR|WARNING|timeout|failed'
```

Mẫu nhật ký quan trọng:

```text
[RUNTIME] phase=bootstrap_start
[RUNTIME] phase=load_job_file
[Slot-slot_XX] Worker starting
[RUNTIME] phase=slot_terminal_lock_acquired
[MT5_RUNTIME] start
[COLD_START]
[START_LAZY_ATTACH]
[WARM_PATH]
[RUNTIME] phase=copy_template_begin
[RUNTIME] phase=copy_template_end
[RUNTIME] phase=write_credentials_begin
[RUNTIME] phase=write_credentials_end
[MT5_INIT] subprocess spawned
[MT5_INIT] terminal_log_ready
[MT5_INIT] subprocess_probe_begin
[IPC_HEALTH] hard_timeout
[MT5_INIT] subprocess_probe_end
[IPC_1003_RECOVERY_BEGIN]
[IPC_1003_RECOVERY_FAILED]
[MINIAPP_LOGIN] ERROR mt5_initialize_failed
[MT5_KEEPALIVE] preserve customer terminal
[RUNTIME] phase=worker_exit
```

Ý nghĩa nhanh:

- `terminal_log_ready ... sync_ok=True`: MT5 UI đã login/sync broker.
- `subprocess_probe_begin`: bắt đầu kiểm Python IPC.
- `IPC_HEALTH_TIMEOUT`: Python `MetaTrader5.initialize()` bị treo/quá timeout.
- `mt5_initialize_failed`: worker không thể chuyển slot sang ready.
- `worker_exit result=ok`: process worker tự thoát sạch, không có nghĩa bot đã chạy thành công.

## 7. Account log

File:

```text
C:\hatang\hethongwindownsmt5\runner\logs\accounts\5205182.log
```

Dùng để xem toàn bộ hành trình theo một login/account, bất kể chạy ở slot nào.

Lệnh xem nhanh:

```powershell
Get-Content C:\hatang\hethongwindownsmt5\runner\logs\accounts\5205182.log -Tail 260
```

Grep theo lỗi:

```powershell
Get-Content C:\hatang\hethongwindownsmt5\runner\logs\accounts\5205182.log -Tail 500 |
  Select-String -Pattern 'slot_08|slot_09|START_BOT|MT5_INIT|IPC_HEALTH|BOT_LISTENING|SIGNAL_EXECUTOR|MINIAPP_LOGIN|ERROR|WARNING'
```

Mẫu nhật ký quan trọng:

```text
profile=13
slot=slot_XX
deployment_id=
[COLD_START]
[START_LAZY_ATTACH]
[MT5_INIT]
[IPC_HEALTH]
[MINIAPP_LOGIN]
[BOT_LISTENING]
[SIGNAL_EXECUTOR_READY]
[SIGNAL_EXECUTOR_STOPPED]
```

Khi cần so sánh nhiều lần bật/tắt cùng một account, ưu tiên file này trước.

## 8. Central errors log

File:

```text
C:\hatang\hethongwindownsmt5\runner\logs\errors\central_errors.log
```

Dùng để gom lỗi lớn:

- Traceback.
- Command dispatch failed.
- Worker exception.
- IPC/login fail.
- Redis event push fail.

Lệnh xem nhanh:

```powershell
Get-Content C:\hatang\hethongwindownsmt5\runner\logs\errors\central_errors.log -Tail 220
```

Mẫu nhật ký quan trọng:

```text
Traceback
ERROR
mt5_initialize_failed
command dispatch failed
Unauthorized
Error 10061
IPC
TimeoutError
```

Lưu ý:

```text
Error 10061 connecting to 127.0.0.1:6379
```

Trong mode chỉ có HTTP events mà Redis writer tách biệt, lỗi kết nối tới `127.0.0.1:6379` có thể là log phụ (bộ tiêu thụ hoặc công cụ cục bộ). Không kết luận đây là nguyên nhân chính của MT5 fail nếu slot log đang báo IPC timeout — ưu tiên đọc log slot và `runner.control_plane` về Redis URL thật (`REDIS_URL` / Tailscale).

## 9. MT5 native terminal log theo slot

File:

```text
C:\hatang\hethongwindownsmt5\engineer\slots\slot_08\logs\YYYYMMDD.log
C:\hatang\hethongwindownsmt5\engineer\slots\slot_09\logs\YYYYMMDD.log
```

Dùng để kiểm bên trong MT5 terminal:

- MT5 có mở thật không.
- Broker server có sync không.
- Account có authorized không.
- EA/script compile/load lỗi không.
- Popup hoặc broker server issue.

Lệnh xem log hôm nay:

```powershell
$d = Get-Date -Format yyyyMMdd
Get-Content "C:\hatang\hethongwindownsmt5\engineer\slots\slot_08\logs\$d.log" -Tail 180
```

Mẫu nhật ký quan trọng:

```text
authorized
synchronized
login
server
MQL5
Experts
compile
failed
invalid account
no connection
```

Phân biệt nhanh:

- Nếu native terminal log có `authorized/synchronized`, MT5 login đã OK.
- Nếu runner slot log vẫn fail `IPC_HEALTH_TIMEOUT`, lỗi là Python IPC attach, không phải broker login.

## 10. MT5 native template log

File:

```text
C:\hatang\hethongwindownsmt5\engineer\templates\templates\logs\YYYYMMDD.log
```

Dùng để kiểm template/golden profile:

- Template có còn popup không.
- Template có bị broker/account wizard không.
- Algo Trading/chart/EA surface có ổn không.

Lệnh xem:

```powershell
$d = Get-Date -Format yyyyMMdd
Get-Content "C:\hatang\hethongwindownsmt5\engineer\templates\templates\logs\$d.log" -Tail 160
```

Mẫu nhật ký quan trọng:

```text
Open an Account
authorized
synchronized
MQL5
Experts
compile
failed
```

## 11. Process/session check

Dùng khi MT5 không hiện UI hoặc template không tự khôi phục:

```powershell
Get-CimInstance Win32_Process |
  Where-Object { $_.Name -eq "terminal64.exe" } |
  Select-Object ProcessId,ParentProcessId,SessionId,CreationDate,ExecutablePath
```

Kỳ vọng:

```text
template terminal: SessionId = 1
slot terminal: SessionId = 1
```

Nếu template ở `SessionId=0`, process có chạy nhưng không hiện trên RDP.

Kiểm user session:

```powershell
quser
```

Kỳ vọng:

```text
administrator ... ID 1 ... Active
```

## 12. Service/task check

NSSM service:

```powershell
Get-Service CntxRunnerCluster
sc.exe qc CntxRunnerCluster
```

Interactive guard task:

```powershell
Get-ScheduledTask -TaskName CntxInteractiveVerificationGuard |
  Select-Object TaskName,State

Get-ScheduledTask -TaskName CntxInteractiveVerificationGuard |
  Select-Object -ExpandProperty Actions
```

Task action phải trỏ đúng:

```text
C:\hatang\hethongwindownsmt5\tools\run_interactive_verification_guard.ps1
```

## 13. Checklist đọc log khi user bật bot

1. Xác định `deployment_id`, `account_id`, `login`, `slot_id` từ `runner_manager.log`.
2. Mở `runner\logs\slots\slot_XX.log`.
3. Kiểm có `terminal_log_ready` chưa.
4. Nếu chưa có `terminal_log_ready`, đọc native terminal log của slot.
5. Nếu có `terminal_log_ready sync_ok=True` nhưng lỗi `IPC_HEALTH_TIMEOUT`, tập trung MT5 Python IPC.
6. Mở `runner\logs\accounts\<login>.log` để xem các lần retry qua slot khác.
7. Mở `central_errors.log` để lấy traceback/lỗi gom.

## 14. Trạng thái lỗi hiện tại nên nhận diện

Log hiện tại thường có dạng:

```text
[MT5_INIT] terminal_log_ready login=... server=... compile_ok=True sync_ok=True ready_source=synchronized
[MT5_INIT] subprocess_probe_begin ... timeout_sec=8.0
[IPC_HEALTH] hard_timeout ... timeout_sec=13.0
[MT5_INIT] subprocess_probe_end ... status=IPC_HEALTH_TIMEOUT ok=False account_login=0
[IPC_1003_RECOVERY_FAILED] subprocess_probe_exhausted
[MINIAPP_LOGIN] ERROR mt5_initialize_failed
```

Kết luận:

```text
MT5_OPEN_OK
MT5_LOGIN_OK
MT5_NATIVE_SYNC_OK
PYTHON_MT5_IPC_ATTACH_FAIL
SLOT_READY_FAIL
```

Không kết luận sai thành:

```text
backend_fail
password_wrong
template_missing
tradingview_fail
```

## 15. Lệnh xem nhanh tổng hợp

```powershell
$Root = "C:\hatang\hethongwindownsmt5"
$Login = "5205182"
$Slot = "slot_08"

Get-Content "$Root\runner\logs\runner_manager.log" -Tail 220 |
  Select-String -Pattern "$Login|$Slot|START_BOT|RUNTIME_LAUNCH|TimeoutError|ERROR|WARNING"

Get-Content "$Root\runner\logs\slots\$Slot.log" -Tail 260 |
  Select-String -Pattern "MT5_INIT|IPC_HEALTH|IPC_1003|subprocess_probe|terminal_log_ready|MINIAPP_LOGIN|worker_exit|ERROR|WARNING|timeout|failed"

Get-Content "$Root\runner\logs\accounts\$Login.log" -Tail 260 |
  Select-String -Pattern "$Slot|MT5_INIT|IPC_HEALTH|MINIAPP_LOGIN|BOT_LISTENING|SIGNAL_EXECUTOR|ERROR|WARNING"

Get-Content "$Root\runner\logs\errors\central_errors.log" -Tail 160 |
  Select-String -Pattern "Traceback|ERROR|mt5_initialize_failed|TimeoutError|IPC|10061"
```

