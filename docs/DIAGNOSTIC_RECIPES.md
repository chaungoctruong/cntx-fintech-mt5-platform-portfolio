# Sổ tay chẩn đoán — đọc nhật ký là biết việc cần làm

Tài liệu này dành cho **trợ lý AI và kỹ sư** đọc nhật ký vận hành rồi chọn hành động sửa nhanh. Mỗi mục có: mẫu nhật ký → nguyên nhân hay gặp → bước kiểm tra → cách xử lý.

Tham chiếu: nhật ký JSON Lines theo [LOGGING_CONVENTION.md](LOGGING_CONVENTION.md).

## Cách đọc một dòng nhật ký

Mỗi dòng JSON có 3 lớp thông tin:

| Lớp | Trường | Vai trò |
|---|---|---|
| **Sự kiện** | `level`, `message`, `phase`, `reason` | Cái gì đã xảy ra |
| **Đối tượng** | `slot_id`, `account_login`, `command_id`, `trace_id`, `event_id`, `terminal_path` | Trên đối tượng nào |
| **Diễn giải** | `extra.hint`, `exc_traceback`, `extra.duration_ms`, `extra.consecutive_failures` | Tại sao + cần làm gì |

**Quy tắc cho AI:** nếu một dòng ERROR có đủ `phase` + `reason` + `extra.hint` thì phần lớn trường hợp có thể đề xuất sửa mà không cần đọc thêm mã. Nếu thiếu `hint` thì mở mã nguồn theo trường `logger` (đường dẫn module Python).

## Ghép nối nhiều dòng nhật ký

Mỗi lệnh từ máy chủ đi qua nhiều dòng. Dùng `trace_id` (ưu tiên) hoặc `command_id` để gom:

```bash
# Windows — PowerShell
Select-String -Path .\runner\logs\*.log -Pattern '"trace_id": "01HSXY..."'
# Linux/macOS — bash + jq
cat runner/logs/*.log | jq 'select(.trace_id == "01HSXY...")' | jq -s 'sort_by(.ts)'
```

Một luồng đầy đủ thường có (theo thứ tự `ts`):
1. `runner.command_channel.listener_api` — `command received` (nhật ký kiểm toán)
2. `runner.control_plane.service` — gửi lệnh sau khi đọc từ Redis
3. `runner.control_plane.client` — `backend http response` (tra cứu gói)
4. `runner.runtime_launcher.launcher` — `slot_launch_*` (nếu START)
5. `runner.app.worker.bot_runner.*` — `[RUNTIME]` / `[MT5_INIT]` / `[MT5_VERIFY]`
6. `runner.mt5_adapter.file_bridge` — `mt5 ipc request *`
7. `runner.event_publisher` / `runner.control_plane.service` — đăng lên máy chủ

---

## Sổ tay 1 — Hết thời gian chờ IPC MT5 (`mt5 ipc request timed out waiting for responder`)

**Mẫu nhật ký:**
```json
{"level":"ERROR","logger":"runner.mt5_adapter.file_bridge","message":"mt5 ipc request timed out waiting for responder",
 "phase":"mt5_ipc_request","reason":"ipc_timeout","slot_id":"slot_03","command_type":"PLACE_ORDER",
 "duration_ms":10000,"extra":{"hint":"no response file written within timeout..."}}
```

**Khả năng cao**:
1. **EA / bên phản hồi MT5 không chạy** trong terminal (EA tách, tài khoản tắt giao dịch thuật toán) — 60%
2. **Terminal treo** (giao diện đứng, hộp thoại chặn) — 20%
3. **Hệ thống tệp chậm hoặc đầy** trên ổ chứa `engineer/slots/<slot>/Files/responses/` — 10%
4. **EA sập giữa lúc ghi**, để lại tệp yêu cầu mồ côi — 10%

**Bước kiểm tra**:
```bash
# 1. Có terminal MT5 nào còn sống cho slot này?
Get-Process terminal64 | Where-Object { $_.Path -like "*slot_03*" }

# 2. Bên phản hồi có xác nhận được không? Tìm tệp phản hồi cũ.
ls "C:/hatang/hethongwindownsmt5/engineer/slots/<slot_storage_id>/Files/responses/"

# 3. Lọc kiểm toán để xem lệnh này đã chạy bao lâu.
cat runner/logs/audit/commands.log | jq 'select(.command_id == "<id>")'

# 4. Đọc nhật ký terminal MT5 của slot.
ls "engineer/slots/<slot_storage_id>/Files/Logs/"
```

**Cách xử lý**:
- Dừng terminal đó + khởi động lại slot qua `STOP_BOT` rồi `START_BOT`. Nếu lặp lại, đặt `RUNNER_FORCE_RESTART_ON_IPC_TIMEOUT=1`.
- Xóa tệp yêu cầu mồ côi `engineer/slots/<id>/Files/requests/<request_id>.json`.
- Xác minh ổ chứa slot chưa đầy: `Get-PSDrive`.

---

## Sổ tay 2 — Lỗi HTTP máy chủ khi đăng (`backend event post failed`, `backend unreachable`)

**Mẫu nhật ký:**
```json
{"level":"WARNING","logger":"runner.control_plane.service","message":"backend event post failed",
 "exc_type":"RuntimeError","exc_message":"backend_http_502:...","extra":{"attempts":3}}
```

**Khả năng cao**:
- `502/503` — máy chủ đang khởi động lại hoặc hồ kết nối DB cạn — 40%
- `500` + `Internal Server Error` — lỗi máy chủ — 30%
- `Connection closed by server` — hết thời giữ kết nối, máy chủ giảm tải — 20%
- `backend_unreachable:[Errno 11001] getaddrinfo failed` — DNS hỏng VPS — 10%

**Bước kiểm tra**:
```bash
# Xem tình trạng máy chủ.
cat runner/logs/orchestrator.log | jq 'select(.logger == "runner.control_plane.client" and .level == "WARNING")' | tail -20

# Phân loại lỗi.
cat runner/logs/orchestrator.log | jq -r 'select(.exc_type == "RuntimeError") | .exc_message' | sort | uniq -c | sort -rn
```

**Cách xử lý**:
- Nếu `502/503` rải rác và tự phục hồi → theo dõi; bộ thử lại của bộ phát sự kiện sẽ gánh.
- Nếu `500` cùng một điểm cuối → chuyển nhóm máy chủ kèm `trace_id` đầu tiên.
- Nếu `backend_unreachable` → kiểm tra DNS / tường lửa ra ngoài trên VPS.

---

## Sổ tay 3 — Slot bootstrap fatal (`slot_bootstrap_failed:fatal_*`)

**Mẫu nhật ký**:
```json
{"level":"ERROR","logger":"runner.mt5_adapter.worker_managed","message":"slot bootstrap reported fatal state",
 "phase":"slot_start_or_attach","reason":"fatal_*","slot_id":"slot_03","duration_ms":...,
 "extra":{"hint":"worker wrote fatal_* state; check resident_slot_worker.log..."}}
```

**Bước kiểm tra**:
```bash
# 1. Đọc resident_slot_worker.log cùng slot_id, lấy phase=...fatal_* gần nhất.
cat runner/logs/resident_slot_worker.log | jq 'select(.slot_id == "slot_03")' | tail -50

# 2. Kiểm tra active_jobs/<account>.json — trường runtime_state.
cat engineer/slots/<id>/active_jobs/<account>.json | jq '.runtime_state, .last_error'

# 3. Kiểm tra nhật ký terminal MT5.
ls engineer/slots/<id>/Files/Logs/
```

**Bảng mã `reason`** (giá trị `fatal_*` hay gặp):
| Mã | Nguyên nhân | Cách xử lý |
|---|---|---|
| `fatal_credential_dirty` | Thông tin đăng nhập thay đổi giữa phiên, MT5 nghi ngờ | Buộc xác minh lại, xóa `Common/Login.ini`, khởi động lại |
| `fatal_terminal_missing` | `terminal64.exe` biến mất | Kiểm tra khu cách ly antivirus |
| `fatal_ipc_unhealthy` | EA tải nhưng IPC không phản hồi | Tải lại EA / xóa bộ nhớ đệm `engineer/slots/<id>/Files/cache/` |
| `fatal_mt5_initialize_failed` | MT5 không khởi tạo được | Kiểm tra `mt5_last_error` trên cùng dòng nhật ký |

---

## Sổ tay 4 — MT5 prelaunch refused (`missing_credentials`, `terminal_missing`, `terminal_spawn_failed`)

**Mẫu A**:
```json
{"level":"WARNING","logger":"runner.app.worker.bot_runner.mt5_core","message":"mt5 prelaunch refused: missing credentials",
 "phase":"mt5_prelaunch","reason":"missing_credentials",
 "extra":{"login_present":false,"password_present":true,"server_present":true,"hint":"..."}}
```

**Cách xử lý**: Gói máy chủ bị cắt thông tin đăng nhập. Đọc `runner.audit.commands.log` để xem lệnh có trường `account.login` không. Nếu có → máy chủ trả thiếu, báo lỗi. Nếu không → giao diện gửi sai.

**Mẫu B**:
```json
{"reason":"terminal_missing","extra":{"terminal_path_input":"...","terminal_path_resolved":"..."}}
```

**Cách xử lý**: VPS chưa cài môi giới đó. Chạy `python -m runner.app.warm_pool_report` để liệt kê môi giới có sẵn, đối chiếu với `account_server` được gửi.

**Mẫu C**:
```json
{"reason":"terminal_spawn_failed","extra":{"terminal_path":"...","slot_dir":"...","hint":"check Windows event log + permissions on terminal64.exe; antivirus may have killed the spawn"}}
```

**Cách xử lý**: Mở `eventvwr.msc` → Nhật ký ứng dụng, lọc theo thời điểm `ts`. Thường là Windows Defender / antivirus chặn. Thêm **ngoại lệ** cho `engineer/slots/`.

---

## Sổ tay 5 — Verification phase failure (`verification phase failure`)

**Mẫu nhật ký**:
```json
{"level":"WARNING","logger":"runner.control_plane.verification","message":"verification phase failure",
 "phase":"mt5_login_failed","account_login":"5205028","mt5_last_error":"..."}
```

**Bảng mã theo `phase`**:
| Phase | Nguyên nhân | Cách xử lý |
|---|---|---|
| `mt5_dirty_credential_state` | Slot có credential cũ kẹt | `recycle_slots --slot <id>` |
| `mt5_initialize_failed` | MT5 chưa chạy, IPC không dùng được | Đọc `mt5_last_error` để xem mã MT5; thường (-10004) là hết thời gian chờ |
| `mt5_login_failed` | Sai tên đăng nhập / mật khẩu / máy chủ hoặc môi giới khóa | Kiểm tra thông tin đăng nhập ở máy chủ; thử đăng nhập tay |
| `verify_login_failed` | Đăng nhập OK nhưng `account_info()` trả None | Mạng không ổn; thử lại sau 30 giây |
| `template_terminal_lock_timeout` | Slot mẫu đang dùng cho xác minh khác | Đợi hoặc tăng `template_terminal_lock_timeout_sec` |
| `verification_hard_timeout` | Quá hạn | Tăng `RUNNER_VERIFICATION_HARD_TIMEOUT_SEC` |

**Các bước xử lý**:
1. Lấy `verification_id` từ nhật ký.
2. Mở tệp theo dõi: `engineer/storage/control_plane/verifications/<id>.json` — chứa toàn bộ lịch sử các bước.
3. Tái hiện: `python -m runner.app.template_verification_worker --account-id <id>` (chỉ trên môi trường dev).

---

## Sổ tay 6 — Heartbeat publish failed liên tục

**Mẫu nhật ký**:
```json
{"level":"WARNING","logger":"runner.app.worker.bot_runner.heartbeat","message":"heartbeat publish failed",
 "phase":"heartbeat","reason":"event_publish_failed","slot_id":"slot_03","consecutive_failures":3}
```

Khi `consecutive_failures >= 5`, mức lên `ERROR` → kích hoạt Telegram.

**Cách xử lý nhanh**:
- Kiểm tra nhật ký `runner.control_plane.client` cùng khung giờ → lỗi HTTP máy chủ?
- Nếu máy chủ ổn nhưng nhịp tim lỗi → kiểm tra lệch schema (bộ phát sự kiện từ chối gói tin).
- Nhịp tim **không** tự dừng slot; bot vẫn chạy. Bảng điều khiển máy chủ sẽ báo "nhịp tim cũ" sau 60 giây.

---

## Sổ tay 7 — Slot stuck `BUSY` không về `READY`

**Mẫu nhật ký**: không có lỗi ERROR rõ, trạng thái slot từ `metrics_snapshot()` báo BUSY > 60 giây.

**Bước kiểm tra**:
```bash
# 1. Tìm `command_id` cuối cùng được gửi tới slot này.
cat runner/logs/audit/commands.log | jq 'select(.slot_id == "slot_03")' | tail -5

# 2. Theo dõi ngược luồng đó.
cat runner/logs/*.log | jq 'select(.command_id == "<id>")' | sort -k 'ts'
```

**Khả năng cao**:
- Tiến trình worker chết im lặng (sập MT5) → dùng `Get-Process python` xem PID worker còn không.
- Cầu nối IPC hết thời gian nhưng bên gọi không dọn trạng thái → kiểm tra nhật ký `mt5 ipc request timed out`.
- `node_control` mất → sẽ thấy `node_control absent` trong `system_watchdog.log`.

---

## Sổ tay 8 — Worker process crash (uncaught exception)

**Mẫu nhật ký**:
```json
{"level":"CRITICAL","message":"uncaught exception","extra":{"fatal":true},
 "exc_type":"...","exc_traceback":"..."}
```

Đây là nhật ký từ `_install_excepthook()` — chỉ ghi khi tiến trình sắp thoát.

**Cách xử lý**:
- Đọc đủ `exc_traceback`.
- Tìm `trace_id` / `command_id` cùng PID trong các tệp nhật ký khác để hiểu ngữ cảnh.
- Tái hiện trên dev với đầu vào đó.

---

## Phụ lục — Logger names → file mapping

| Logger | File | Mục đích |
|---|---|---|
| `runner.system_watchdog` | `runner/logs/system_watchdog.log` | Lớp bọc NSSM, khởi động lại `node_control` |
| `runner.services.node_control` | `runner/logs/node_control.log` | Điểm vào dịch vụ |
| `runner.services.runner_manager` | `runner/logs/orchestrator.log` | Điều phối slot |
| `runner.command_channel.listener_api` | `runner/logs/orchestrator.log` | API HTTP nhận lệnh |
| `runner.audit.commands` | `runner/logs/audit/commands.log` | **Kiểm toán** mọi lệnh từ máy chủ (90 ngày) |
| `runner.control_plane.client` | (theo thành phần) | Máy khách HTTP máy chủ |
| `runner.control_plane.service` | (theo thành phần) | Tiêu thụ Redis, xác minh, đăng sự kiện lên máy chủ |
| `runner.control_plane.verification` | (theo thành phần) | Xác minh thông tin đăng nhập tài khoản |
| `runner.mt5_adapter.file_bridge` | (theo thành phần) | Cầu nối IPC với EA MT5 |
| `runner.mt5_adapter.worker_managed` | (theo thành phần) | Bật slot / đồng bộ / lệnh |
| `runner.app.worker.bot_runner.*` | `runner/logs/slots/slot_<id>.log` + `runner/logs/accounts/<login>.log` | Vòng đời bot |
| `runner.runtime_launcher.launcher` | (theo thành phần) | Khởi chạy tiến trình con |
| **ERROR+ mọi logger** | `runner/logs/errors/central_errors.log` | Gom lỗi (30 ngày) + cảnh báo Telegram |

## Phụ lục — Khi nào báo người, khi nào để hệ thống tự xử

| Mẫu | Cảnh báo Telegram | Việc làm |
|---|---|---|
| ERROR đơn lẻ trong 60 giây | Có (gộp trùng 60 giây) | Kiểm tra; thường tự phục hồi |
| WARNING `consecutive_failures < 5` | Không | Hệ thống đang thử lại |
| ERROR `consecutive_failures >= 5` | Có | Cần can thiệp |
| CRITICAL (ngoại lệ chưa bắt) | Có (nhắc) | Tiến trình chết, watchdog khởi động lại — đọc traceback |
| `*_timeout` (ipc / xác minh / đăng nhập) | Không (mức WARNING) | Tự thử lại; nếu lặp > 3 lần trong 5 phút → leo thang |
| Trạng thái `fatal_*` | Có | Slot DEGRADED/BROKEN; cần tái chế slot |

---

**Khi viết mã mới:** nhật ký lỗi nên có đủ `phase` / `reason` / `extra.hint` để các sổ tay này còn giá trị. Xem [LOGGING_CONVENTION.md — mục 8](LOGGING_CONVENTION.md) về quy tắc.
