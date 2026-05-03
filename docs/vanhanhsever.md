# Quy Trình Vận Hành Windows Runner Cho Kỹ Thuật Viên

Trạng thái cập nhật ngày 2026-05-03:

- Runner node: `runner-win-01`
- Chính sách dung lượng runtime: 15 slot MT5 runtime có thể scale nếu sau này tối ưu

- Dung lượng go-live giới hạn hiện tại: 1 slot đủ điều kiện IPC-ready để START
- Slot IPC-ready đã xác nhận: `slot_15`
- Luồng runtime chính: Python worker + MT5 Python IPC do worker sở hữu
- Luồng Bridge/EA: không dùng cho production hiện tại
- Linux backend: chỉ là control plane
- Windows runner: chỉ là execution plane

Tài liệu này dùng để training nhân viên kỹ thuật vận hành Windows runner. Nội dung tập trung vào việc cần kiểm tra, việc được làm, việc không được làm, và cách xử lý các lỗi phổ biến khi user verify tài khoản hoặc bật/tắt bot.

## 1. Nguyên Tắc Bắt Buộc

1. Không đặt lệnh thật trong lúc verify, preflight, cleanup, smoke test hoặc kiểm tra sự cố.
2. Không in, paste, chụp màn hình, hoặc log mật khẩu MT5, API key, token, nội dung DPAPI secret.
3. Không sửa `.env`, file DPAPI, folder slot, broker package hoặc template nếu chưa có task được duyệt.
4. Không kill `terminal64.exe`, Python, NSSM hoặc warm guard nếu chưa map đúng process và chưa được duyệt thao tác.
5. Không dùng AutoHotkey hoặc tool click UI để vượt dialog MT5.
6. Không tự set `ipc_ready=true` bằng tay. Slot chỉ được ready khi có chứng cứ certification gồm `terminal_info`, `account_info`, và login match.
7. Không dùng raw `mt5.initialize` probe làm product gate.
8. Không lấy credential cũ từ MT5 `.ini`, `common.ini`, hoặc folder slot để chạy user.
9. `START_BOT` bắt buộc dùng credential đã hydrate từ backend/package bundle.
10. Nếu chưa chắc, dừng lại và escalate. Không đoán mò trên hệ thống tài chính.

## 2. Tài Liệu Bắt Buộc Phải Đọc Trước Khi Làm

Trước khi sửa code, script, hoặc thay đổi hành vi runtime, kỹ thuật viên phải đọc:

- `C:\hatang\AGENTS.md`
- `C:\hatang\WINDOWS_RUNNER_CLUSTER_SPEC.md`
- `C:\hatang\ARCHITECTURE_RUNNER.md`
- `C:\hatang\docs\RUNNER_CONTROL_PLANE_SLOT_ARCHITECTURE.md`
- `C:\hatang\docs\CURRENT_WINDOWS_RUNNER_PRODUCT_ARCHITECTURE.md`

Nếu đụng tới Bridge/EA, đọc thêm:

- `C:\hatang\docs\DEPRECATED_EXPERIMENTAL_PATHS.md`

Quyết định hiện tại: Bridge không phải runtime production.

## 3. Mô Hình Hệ Thống

Luồng user:

1. User nhập MT5 login, mật khẩu, và server trong Mini App.
2. Linux backend validate và lưu trạng thái account/deployment.
3. Backend gửi verification job hoặc start command xuống Windows runner qua Redis/control-plane integration.
4. Windows runner pull job về xử lý.
5. Verify-worker kiểm tra credential tài khoản.
6. Khi có `START_BOT`, Windows chọn slot IPC-ready.
7. Python worker đăng nhập tài khoản MT5 bằng runtime credential do backend cung cấp.
8. Python worker chạy chiến lược bot.
9. MT5 chỉ là broker execution adapter.

Ranh giới quan trọng:

- Linux backend không được chứa broker execution logic.
- MT5 không được sở hữu strategy logic.
- Python worker sở hữu strategy, runtime state, account check và risk guard.

## 4. Chính Sách Slot Hiện Tại

VPS này đang khóa ở 15 runtime MT5 slot:

- `slot_01` đến `slot_15`
- `slot_16` đến `slot_20` đang disabled/excluded
- Mô hình được chấp nhận: 15 terminal MT5 warm + verify workers
- Dung lượng production thực tế phụ thuộc vào `slots_start_eligible`

Trạng thái hiện tại:

| Hạng mục | Giá trị |
|---|---|
| Runtime MT5 slot đang chạy | 15 |
| Slot đã đăng ký | 15 |
| Slot IPC-ready | 1 |
| Slot start-eligible | 1 |
| Slot start-eligible đã biết | `slot_15` |
| Active job | 0 |
| Pending command | 0 |
| Pending verification request | 0 |
| Runner nhận account mới | true |

Không được nói với user rằng "15 bot đã sẵn sàng" chỉ vì 15 terminal đang mở. Dung lượng START thật là số slot có `start_eligible=true`.

## 5. Kiểm Tra Sức Khỏe Hằng Ngày

Chạy trong PowerShell:

```powershell
cd C:\hatang
$m = Invoke-RestMethod -Uri http://127.0.0.1:8811/ops/metrics -TimeoutSec 60
$m | Select-Object runner_id,node_control_pid,warm_guard_pid,running_slots,configured_slots,active_jobs,pending_commands,pending_verification_requests,slots_registered,slots_ipc_ready,slots_start_eligible,accepting_new_accounts,event_retry_pending,last_heartbeat_age_sec
$m.scale_vps | Select-Object allow_start_on_this_runner,reason,eligible_start_slots,ipc_ready_slots
```

Kỳ vọng cho limited go-live:

```text
running_slots >= 15
configured_slots = 15
slots_ipc_ready >= 1
slots_start_eligible >= 1
accepting_new_accounts = true
allow_start_on_this_runner = true
reason = scale_vps_capacity_available
active_jobs = đúng với số bot live đang chạy
pending_commands không được tăng liên tục
last_heartbeat_age_sec phải mới
```

Nếu `slots_start_eligible=0`, user sẽ không bật được bot. Backend có thể trả `503`.

## 6. Kiểm Tra Slot Inventory

Chạy lệnh read-only:

```powershell
cd C:\hatang
Get-ChildItem .\runner\app\storage\slot_registry -Filter "slot_*.json" |
  ForEach-Object {
    $j = Get-Content -Raw -LiteralPath $_.FullName | ConvertFrom-Json
    [pscustomobject]@{
      slot = $j.slot_id
      state = $j.state
      ipc_ready = $j.metadata.ipc_ready
      sticky_account_id = $j.sticky_account_id
      broker = $j.metadata.broker
      server = $j.metadata.server
      last_ipc_healthcheck_result = $j.metadata.last_ipc_healthcheck_result
      updated_at = $j.updated_at
    }
  } | Sort-Object slot
```

Dấu hiệu slot đủ điều kiện START:

- `state` là `IPC_READY`, `READY`, hoặc state tương thích với ready
- `ipc_ready=true`
- `last_ipc_healthcheck_result=PASS`
- `sticky_account_id` rỗng hoặc thuộc đúng account đang START
- broker/server khớp với tài khoản user
- không có active job đang sở hữu slot

Dấu hiệu phải reject/skip slot:

- `ipc_ready=false`
- `last_ipc_healthcheck_result` có `IPC_HEALTH_TIMEOUT`, `-10003`, hoặc `-10005`
- state là `DEGRADED`, `BROKEN`, `REJECTED`, `REBUILDING`, `VERIFYING`, `ACTIVE`, hoặc `STOPPING`
- sticky slot thuộc account khác

## 7. Xử Lý Lỗi Verify Tài Khoản

Khi user verify tài khoản thất bại trong Mini App:

1. Kiểm tra backend đã thật sự enqueue verification job chưa.
2. Trên Windows, kiểm tra pending verification:

```powershell
cd C:\hatang
$m = Invoke-RestMethod -Uri http://127.0.0.1:8811/ops/metrics -TimeoutSec 60
$m.pending_verification_requests
```

3. Nếu pending count là `0` và backend trả `503`, job nhiều khả năng chưa tới Windows.
4. Kiểm tra reason mới nhất:

```powershell
$m.scale_vps.reason
```

Các lý do phổ biến:

| Reason | Ý nghĩa | Hành động kỹ thuật |
|---|---|---|
| `no_ipc_ready_start_slots` | Không có slot sẵn sàng cho START | certify hoặc recover runtime slot; không retry bừa |
| backend/network 502/530 | Lỗi tunnel/API backend | escalate cho operator Linux/backend |
| verification queue tăng liên tục | Verify-worker có thể đang kẹt | kiểm tra log verify-worker; không kill nếu chưa map đúng |
| sai mật khẩu | Verify-worker callback phải trả invalid credentials | yêu cầu user nhập lại credential |

Không được kết luận "sai mật khẩu MT5" nếu verify-worker chưa thật sự chạy và chưa trả invalid credentials.

## 8. Xử Lý Lỗi Start Bot

Khi user bấm "Bật bot" và thất bại:

1. Kiểm tra Windows có nhận command mới không:

```powershell
cd C:\hatang
Get-ChildItem .\runner\app\storage\control_plane\commands -File |
  Sort-Object LastWriteTime -Descending |
  Select-Object -First 5 Name,LastWriteTime,Length
```

2. Kiểm tra active jobs:

```powershell
Get-ChildItem .\runner\app\storage\active_jobs -File -ErrorAction SilentlyContinue
```

3. Kiểm tra dung lượng START hiện tại:

```powershell
$m = Invoke-RestMethod -Uri http://127.0.0.1:8811/ops/metrics -TimeoutSec 60
$m.slots_start_eligible
$m.scale_vps.reason
```

Cách hiểu kết quả:

| Kết quả | Ý nghĩa |
|---|---|
| Không có command file mới, pending command `0` | Backend đã chặn trước Windows hoặc chưa gửi job |
| Command mới failed với `slot_not_ipc_ready` | Lúc dispatch, Windows chưa có slot IPC-ready hợp lệ |
| Active job được tạo | START đã vào worker path |
| Active job chứa plaintext password | Lỗi nghiêm trọng; escalate ngay |
| Slot được chọn nhưng worker báo login mismatch | Không chạy bot; kiểm tra log worker nhưng không in secret |

## 9. An Toàn Credential

Nguồn credential runtime:

- `START_BOT` bắt buộc dùng credential từ backend/package bundle.
- Worker phải fail closed nếu thiếu login, mật khẩu, hoặc server.
- Worker không được đọc credential từ slot `.ini`, `common.ini`, `terminal.ini`, hoặc state MT5 cũ.

Được phép ghi diagnostic:

- login đã mask
- server
- `password_present=true/false`
- error code
- slot id

Không được ghi diagnostic:

- mật khẩu đầy đủ
- secret token
- nội dung DPAPI
- backend auth key dạng raw
- plaintext password trong active job

## 10. Xử Lý DPAPI Demo Secret

DPAPI demo secret chỉ dùng cho smoke/certification có kiểm soát. Nó không phải nơi lưu credential user.

Lệnh kiểm tra được phép:

```powershell
powershell -ExecutionPolicy Bypass -File C:\ProgramData\SpiderOps\secrets\test_demo_mt5_secret_load.ps1
```

Kết quả kỳ vọng: báo load pass và không in mật khẩu.

Không được:

- paste mật khẩu demo vào chat hoặc report
- đưa mật khẩu vào command line
- đổi DPAPI secret thành plaintext `.env`
- reseal DPAPI dưới Windows user khác nếu đó không phải user/session runner được duyệt

## 11. Quy Tắc Certify Slot

Một slot chỉ được chuyển thành `ipc_ready=true` nếu certification chứng minh được:

- đúng path `terminal64.exe`
- không có active job conflict
- không có dirty credential state
- không có `provisioning_login.ini` active
- credential được load an toàn
- MT5 `terminal_info()` OK
- MT5 `account_info()` OK
- `account_info.login == expected_login`
- không đặt lệnh
- không leak secret

Cách xử lý khi certification fail:

| Lỗi | Hành động |
|---|---|
| `-10003` hoặc pipe server không trả lời | mark/giữ slot degraded; không retry vô hạn |
| `-10005` hoặc IPC timeout | mark/giữ slot degraded; không ép ready |
| login mismatch | fail closed; không chạy bot |
| DPAPI load failed | sửa đúng Windows user/session DPAPI trước khi retry |
| dirty credential modal pattern | không click UI; recycle hoặc rebuild slot theo quy trình được duyệt |

## 12. Reload Node Control An Toàn

Chỉ dùng khi code/config thay đổi cần reload runner process, hoặc khi slot registry trên disk đúng nhưng heartbeat/metrics bị stale.

Target được phép:

- `runner.services.node_control`

Target cấm:

- `terminal64.exe`
- terminal verify-worker
- broker package/template
- folder slot

Map process:

```powershell
cd C:\hatang
Get-CimInstance Win32_Process |
  Where-Object {
    $_.CommandLine -like "*C:\hatang*" -and
    ($_.CommandLine -like "*runner.services.node_control*" -or $_.CommandLine -like "*runner\watchdog.py*" -or $_.CommandLine -like "*runner/watchdog.py*")
  } |
  Select-Object ProcessId,ParentProcessId,Name,CommandLine |
  Sort-Object ProcessId
```

Nguyên tắc:

- watchdog phải tự restart `node_control`
- không stop warm guard nếu chưa được yêu cầu rõ
- không stop MT5 terminals

Sau reload, kiểm tra:

```powershell
$m = Invoke-RestMethod -Uri http://127.0.0.1:8811/ops/metrics -TimeoutSec 60
$m.node_control_pid
$m.slots_ipc_ready
$m.slots_start_eligible
$m.scale_vps.reason
```

## 13. Go-Live Gate

Không được mark runner ready nếu chưa thỏa toàn bộ điều kiện:

| Gate | Yêu cầu |
|---|---|
| `running_slots` | ít nhất 15 với VPS này |
| `slots_ipc_ready` | ít nhất 1 cho limited go-live |
| `slots_start_eligible` | ít nhất 1 |
| `accepting_new_accounts` | true |
| `scale_vps.allow_start_on_this_runner` | true |
| `active_jobs` | rõ ràng và đúng kỳ vọng |
| `pending_commands` | không tăng liên tục |
| heartbeat | backend nhận heartbeat mới |
| secret scan | không có plaintext password/token leak |
| order safety | không có real order trong smoke/dry-run |

Limited go-live hiện tại nghĩa là:

- có thể START user trên slot đủ điều kiện
- hiện chỉ có 1 slot đủ điều kiện đã biết
- không có nghĩa 15 user concurrent đã sẵn sàng
- scale production vẫn phụ thuộc vào số slot đã certify IPC-ready

## 14. Playbook Sự Cố Phổ Biến

### A. Mini App báo server bận

Kiểm tra:

```powershell
$m = Invoke-RestMethod -Uri http://127.0.0.1:8811/ops/metrics -TimeoutSec 60
$m.slots_start_eligible
$m.scale_vps.reason
```

Nếu reason là `no_ipc_ready_start_slots`, xử lý readiness của slot Windows.

Nếu reason là backend/network error, escalate cho backend operator.

### B. User không tắt được bot

Kiểm tra active jobs:

```powershell
Get-ChildItem C:\hatang\runner\app\storage\active_jobs -File -ErrorAction SilentlyContinue
```

Nếu không có active job, bot không chạy trên Windows. Backend/UI có thể đang hiển thị deployment state cũ.

### C. Backend báo pending verification

Nếu Windows pending verification là `0`, backend chưa dispatch hoặc job bị chặn trước runner.

Nếu Windows có pending verification file, kiểm tra verify-worker path và log. Không kill verify-worker nếu chưa được duyệt.

### D. Slot đã certify nhưng backend vẫn thấy không có IPC-ready slot

So sánh registry và heartbeat:

```powershell
Get-Content C:\hatang\runner\app\storage\slot_registry\slot_15.json -Raw
$m = Invoke-RestMethod -Uri http://127.0.0.1:8811/ops/metrics -TimeoutSec 60
$m.slot_inventory | Where-Object {$_.slot_id -eq "slot-15"}
```

Nếu registry ghi `IPC_READY=true` nhưng metrics báo false, reload `node_control` sau khi được duyệt.

## 15. Handoff Cuối Ca

Mỗi ghi chú bàn giao phải có:

- thời gian
- runner id
- `running_slots`
- `slots_ipc_ready`
- `slots_start_eligible`
- `active_jobs`
- `pending_commands`
- `pending_verification_requests`
- blocker hiện tại, nếu có
- hành động đã thực hiện
- có restart process nào không
- có đụng secret không
- có đặt lệnh thật không

Mẫu bàn giao:

```text
Thời gian:
Runner:
Running slots:
IPC-ready slots:
Start-eligible slots:
Active jobs:
Pending commands:
Pending verification:
Backend heartbeat:
Hành động đã làm:
File đã thay đổi:
Process đã restart:
Secret đã đụng:
Real order placed:
Blocker:
Hành động tiếp theo:
```

## 16. Quy Tắc Escalation

Phải escalate trước khi làm nếu:

- có khả năng ảnh hưởng tới lệnh thật
- nghi ngờ secret leak
- đang có live user active job
- có command đang chạy
- chưa rõ process owner
- Windows UI/session không ổn định
- slot state lệch giữa registry, manifest và heartbeat
- backend và Windows vẫn lệch sau hai heartbeat mới

## 17. Giới Hạn Đã Biết Hiện Tại

- Hiện chỉ `slot_15` được certify IPC-ready.
- `slot_01` đến `slot_14` có thể có terminal warm nhưng chưa start-eligible nếu chưa certify.
- `slot_16` đến `slot_20` đang disabled/excluded.
- Bridge/EA adapter không active cho production.
- `/ops/metrics` có thể chứa retry file lịch sử; ưu tiên xem heartbeat hiện tại, start eligibility và active jobs.
- Backend `503` có thể do heartbeat runner stale, không phải lúc nào cũng là server load thật.

## 18. Bảng Quyết Định Nhanh

| Tình huống | Quyết định go-live |
|---|---|
| `slots_start_eligible >= 1`, heartbeat đã publish, không có secret leak | cho phép limited go-live |
| `slots_start_eligible = 0` | không go-live |
| có active job nhưng không rõ owner | tạm dừng start mới và điều tra |
| backend không nhận heartbeat | không mở go-live mới đến khi backend path khỏe |
| nghi ngờ secret leak | dừng rollout, giữ evidence, escalate |
| có real order trong smoke/dry-run | critical fail, escalate ngay |

