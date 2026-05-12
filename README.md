# Runner MT5 trên Windows

**Phần mềm chạy trên Windows** (kiểu “tác nhân” tự động) cho MetaTrader 5: nhận **lệnh điều khiển bot** và **việc xác minh tài khoản** qua **Redis**, đồng bộ trạng thái với **máy điều khiển Linux** qua **HTTPS** (đăng ký, nhịp tim hoạt động, gói cấu hình, sự kiện, gọi ngược). Thiết kế cho **môi trường vận hành thật** — tách bạch slot / terminal / worker, **khôi phục** có kiểm soát.

| | |
|---|---|
| **Phiên bản** | Số phát hành: chỉ đọc [VERSION](VERSION) (tránh lệch số giữa README và bản build đính kèm). |
| **Mức độ ổn định** | Hướng **vận hành thật**; trước **1.x** vẫn có thể đổi hành vi — mỗi lần nâng nhãn (*tag*) cần đọc [docs/RELEASE_FREEZE_CHECKLIST.md](docs/RELEASE_FREEZE_CHECKLIST.md) và sổ tay liên quan. |
| **Nền tảng** | Windows **64-bit**, Python **3.12.x** (đồng bộ [requirements.txt](requirements.txt)), MT5 `terminal64.exe` **cùng bản 64-bit** với Python. |
| **Kênh lệnh** | `RUNNER_TRANSPORT` / `RUNNER_COMMAND_TRANSPORT` = `redis_queue` (giá trị khác bị bỏ qua, có cảnh báo trong nhật ký; **không** mở nhận lệnh qua HTTP). |
| **Tiến trình chính** | `python -m runner.services.node_control` (thường bọc NSSM / Windows Service). |

---

## Tài liệu điều hướng (đọc theo vai trò)

| Vai trò | Bắt đầu từ |
|---------|------------|
| **Vận hành & độ tin cậy hệ thống** | [docs/DOCS_INDEX.md](docs/DOCS_INDEX.md) · [docs/SCALE_NEW_SERVER_RUNBOOK.md](docs/SCALE_NEW_SERVER_RUNBOOK.md) · [docs/RELEASE_FREEZE_CHECKLIST.md](docs/RELEASE_FREEZE_CHECKLIST.md) · script kiểm tra đầu vào [tools/preflight_windows_runner.ps1](tools/preflight_windows_runner.ps1) |
| **Kỹ sư tích hợp / máy chủ điều khiển** | [AGENTS.md](AGENTS.md) · [runner/config/live_backend.env.example](runner/config/live_backend.env.example) · [docs/REDIS_CUTOVER_RUNBOOK.md](docs/REDIS_CUTOVER_RUNBOOK.md) |
| **Hỗ trợ tự động / đào tạo nhanh** | [AGENTS.md](AGENTS.md) · [runner/README.md](runner/README.md) (bảng **3 luồng** lệnh trong `runner/`) |
| **Hỗ trợ / leo thang sự cố** | Điền kênh nội bộ (chat, ca trực, ticket) — khung mẫu: [§16 Liên hệ & hỗ trợ](#sec-16). |

Bản kê cấu hình (chỗ giữ chỗ, không bí mật): [docs/CONFIG_MANIFEST_TEMPLATE.md](docs/CONFIG_MANIFEST_TEMPLATE.md).

---

## Mục lục

1. [Tổng quan sản phẩm](#sec-1)  
2. [Tiền đề trước khi triển khai](#sec-2)  
3. [Quy tắc an toàn & bảo mật](#sec-3)  
4. [Kiến trúc vận hành](#sec-4)  
5. [Cấu trúc thư mục repo](#sec-5)  
6. [Cài đặt máy Windows runner mới](#sec-6)  
7. [Biến môi trường (nhóm)](#sec-7)  
8. [Lệnh vận hành (chỉ đọc — an toàn)](#sec-8)  
9. [Quan sát, nhật ký & kiểm thử tự động](#sec-9)  
10. [Danh sách kiểm tra đưa vào vận hành thật](#sec-10)  
11. [Xử lý sự cố (chỉ dẫn nhanh)](#sec-11)  
12. [Mở rộng quy mô](#sec-12)  
13. [Hoàn tác tài liệu / thư viện phụ thuộc](#sec-13)  
14. [Đọc sâu trong repo](#sec-14)  
15. [Bản quyền & trách nhiệm](#sec-15)  
16. [Liên hệ & hỗ trợ](#sec-16)

---

<a id="sec-1"></a>

## 1) Tổng quan sản phẩm

### Vấn đề & giá trị

- **Vấn đề:** cần một **máy Windows (nút runner)** thực thi bot MT5 theo điều phối tập trung, với **hợp đồng slot** rõ ràng (một tài khoản vận hành thật đang hoạt động ↔ một slot / terminal / worker), đồng thời báo **nhịp tim** và **sự kiện** về máy chủ điều khiển.  
- **Giá trị:** tách biệt **điều khiển** (Redis + chính sách) khỏi **thực thi** (giao tiếp nội bộ MT5, phiên desktop), giảm rủi ro can thiệp tay trên terminal đang chạy giao dịch.

### Phạm vi & ranh giới

| Trong phạm vi | Ngoài phạm vi (sản phẩm này không thay thế) |
|---------------|---------------------------------------------|
| Tiêu thụ lệnh / xác minh từ **Redis**, điều phối slot, worker Python, bộ nối MT5 | Chiến lược giao dịch, tín hiệu EA, quản trị tài khoản broker phía người dùng |
| HTTPS tới máy chủ điều khiển: đăng ký nút, nhịp tim, gói cấu hình, sự kiện, gọi ngược | **Không** dùng HTTP làm hàng đợi lệnh điều khiển bot cho runner (xem [AGENTS.md](AGENTS.md)) |
| Khôi phục / tách có kiểm soát theo sổ tay nội bộ | Thay thế hoàn toàn dịch vụ đám mây thuê phần mềm hoặc cơ sở dữ liệu phía máy chủ — đây chỉ là tác nhân phía Windows |

### Thuật ngữ (rút gọn)

| Thuật ngữ | Ý nghĩa vận hành |
|-----------|------------------|
| **Nút máy / runner** | Một máy Windows (hoặc một tiến trình `node_control` gắn `NODE_ID` / `RUNNER_ID`) trong **cụm máy**. |
| **Slot** | Thư mục terminal MT5 được sao chép từ mẫu; gán cho tài khoản theo bộ lập lịch. |
| **`RunnerCommand`** | Gói lệnh điều khiển (START / STOP / …) — tiêu thụ từ Redis. |
| **Việc xác minh** | Luồng xác minh tài khoản / mật khẩu sàn — **cùng kênh Redis** với luồng lệnh, không dùng HTTP làm kênh chính. |
| **3 luồng lệnh** | Vòng đời ứng dụng nhỏ (luồng theo nút), mặt phẳng lệnh (`RunnerCommand` + xác minh), kênh lệnh nội bộ máy (`command_channel`) — chi tiết: [runner/README.md](runner/README.md). |

### Vai trò kỹ thuật & tuỳ chọn cầu nối

- **Tác nhân:** nhận lệnh (`START_BOT`, `STOP_BOT`, xác minh, …), gán slot, điều phối worker Python + MT5, phát sự kiện.  
- **Phiên làm việc / giao tiếp nội bộ MT5:** MT5 nhạy màn hình tương tác — cấu hình theo quy tắc (`RUNNER_INTERACTIVE_SESSION_REQUIRED` trong [runner/config/live_backend.env.example](runner/config/live_backend.env.example)).  
- **Cầu nối tệp EA (tuỳ chọn):** một phần giao tiếp có thể qua tệp; mô tả kỹ thuật: [runner/mt5_adapter/README.md](runner/mt5_adapter/README.md), [runner/app/worker/bot_runner/run_main_flow/README.md](runner/app/worker/bot_runner/run_main_flow/README.md). Thử nghiệm (**không** thay quy trình vận hành thật): [labs/ea_bridge_minimal/README.md](labs/ea_bridge_minimal/README.md).

---

<a id="sec-2"></a>

## 2) Tiền đề trước khi triển khai

Trước khi chạy bước cài đặt (mục 6), tổ chức cần có tối thiểu:

- **Redis** kết nối được từ máy Windows, quyền truy cập / mật khẩu theo chính sách mạng; tên **hàng đợi / luồng** khớp `NODE_ID` / `RUNNER_ID` với máy chủ điều khiển.  
- **Địa chỉ HTTPS máy chủ** + khóa giao diện (khi `RUNNER_REQUIRE_BACKEND_CONNECTION=1`) cho đăng ký và nhịp tim.  
- **Mẫu MT5** (có `terminal64.exe`) và **danh sách slot** (`slot_XX`) đã chuẩn bị trên ổ đĩa; quyền ghi phù hợp.  
- **Chính sách màn hình:** xác nhận máy chạy đúng phiên tương tác nếu bắt buộc (xem file môi trường mẫu / sổ tay chẩn đoán).  
- **Sổ tay nội bộ** khi sự cố (Redis, giao tiếp MT5, phiên làm việc) — bắt đầu từ [docs/DIAGNOSTIC_RECIPES.md](docs/DIAGNOSTIC_RECIPES.md).

---

<a id="sec-3"></a>

## 3) Quy tắc an toàn & bảo mật

### Vận hành an toàn

- **Không** chỉnh `.env` vận hành thật trong phiên thử nghiệm tùy hứng; luôn có bản sao lưu, cửa sổ bảo trì, và [docs/SECRET_ROTATION_CHECKLIST.md](docs/SECRET_ROTATION_CHECKLIST.md) / [docs/QUY_TRINH_DOI_SERVER_RUNNER.md](docs/QUY_TRINH_DOI_SERVER_RUNNER.md).  
- **Không** dừng `terminal64.exe`, tiến trình Python runner đang phục vụ, hay khởi động lại NSSM / dịch vụ ngoài lịch bảo trì.  
- **Không** xóa khóa Redis, cắt ngắn cơ sở dữ liệu, hay dọn dẹp hàng loạt trên máy chủ điều khiển từ máy runner nếu không có sổ tay.  
- **Không** coi chỉnh [requirements.txt](requirements.txt) trên máy thật là đủ: luôn **môi trường ảo mới**, xác minh trên môi trường thử trước khi triển khai.

### Bảo mật dữ liệu & secret

- **Không** đưa bí mật (khóa API, mật khẩu Redis, đăng nhập MT5, mã Telegram, …) vào chat, ticket, hay git. Khung an toàn: [runner/config/live_backend.env.example](runner/config/live_backend.env.example), [.env.redis_template](.env.redis_template).  
- **Nhật ký:** tuân [docs/LOGGING_CONVENTION.md](docs/LOGGING_CONVENTION.md) để tránh lộ dữ liệu nhạy cảm; mã chỉ hiển thị dạng rút gọn nếu có ghi nhật ký.  
- **Mạng:** Redis và máy chủ điều khiển chỉ mở đúng VLAN / quy tắc tường lửa đã phê duyệt; không mô tả bố cục mạng cụ thể trong README — ghi trong tài liệu nội bộ tổ chức.

---

<a id="sec-4"></a>

## 4) Kiến trúc vận hành

### Bảng thành phần

| Thành phần | Vai trò |
|------------|---------|
| **Máy chủ Linux (điều khiển)** | HTTPS: giao diện cho runner (đăng ký, nhịp tim, gói cấu hình, sự kiện, gọi ngược…). **Hàng đợi lệnh / việc xác minh cho runner nằm ở Redis** — runner không lấy lệnh qua HTTP. |
| **Windows runner (`node_control`)** | HTTPS: đăng ký / nhịp tim. **Redis:** tiêu thụ lệnh + việc xác minh. Điều phối `RunnerManager` + slot. Thêm **vòng đời** (luồng theo nút) và **kênh lệnh nội bộ** (`command_channel` trên máy) — [runner/README.md](runner/README.md). |
| **MT5 slot / terminal** | Thư mục riêng dưới `engineer/slots/` (mặc định), sao chép từ `engineer/templates/templates/`. |
| **Worker** | Python theo tác vụ / bot; MT5 qua bộ nối (terminal thuộc worker; có thể kết hợp cầu nối tệp). |
| **Redis** | Hàng đợi / luồng cho `RunnerCommand` + xác minh (khóa theo `RunnerEnv` / biến môi trường), nhóm tiêu thụ; phản chiếu sự kiện tuỳ cấu hình. |

### Sơ đồ luồng dữ liệu (tổng quan)

```mermaid
flowchart LR
  subgraph CP["Linux — máy điều khiển"]
    BE["Máy chủ HTTPS"]
    SCH["Bộ lập lịch / gửi lệnh"]
  end
  R[("Redis\nhàng đợi / luồng")]
  subgraph WIN["Windows — nút runner"]
    NC["node_control"]
    RM["RunnerManager"]
    SL["Slot / MT5"]
  end
  SCH -->|"đẩy lệnh /\nviệc xác minh"| R
  R -->|"tiêu thụ"| NC
  BE <-->|"đăng ký nhịp tim\nsự kiện gọi ngược"| NC
  NC --> RM --> SL
```

Ngoài luồng trên, **ứng dụng nhỏ vòng đời** (luồng theo nút) và **kênh lệnh nội bộ** (`command_channel` trên máy) được mô tả trong [runner/README.md](runner/README.md); đây là chi tiết triển khai, không vẽ lại đủ trên sơ đồ rút gọn.

---

<a id="sec-5"></a>

## 5) Cấu trúc thư mục repo

| Đường dẫn | Mô tả |
|-----------|--------|
| [`runner/`](runner/README.md) | Logic khi chạy: điều khiển, slot, khởi chạy, bộ nối, giám sát — **mục lục:** [runner/README.md](runner/README.md). |
| `scripts/` | Script vận hành gốc repo (ví dụ `install_system_watchdog_nssm.ps1`); tách với `tools/`. |
| [`tools/`](tools/README.md) | Kiểm tra trước khi chạy, nhật ký, đường hầm — [tools/README.md](tools/README.md); ví dụ [tools/log_query.py](tools/log_query.py), [tools/ssh_tunnel_178.py](tools/ssh_tunnel_178.py) (`paramiko` trong [requirements.txt](requirements.txt)). |
| [`docs/`](docs/DOCS_INDEX.md) | Sổ tay vận hành, chẩn đoán, quy ước nhật ký — **mục lục:** [docs/DOCS_INDEX.md](docs/DOCS_INDEX.md). |
| `engineer/` | Mẫu MT5, slot khi chạy, gói cài — **dữ liệu slot là dữ liệu khi chạy**; không đưa bí mật vào git. |
| [`labs/`](labs/ea_bridge_minimal/README.md) | Thử nghiệm; **không** thay sổ tay vận hành thật. |
| `logs/` | Nhật ký gốc repo — [docs/LOGGING_CONVENTION.md](docs/LOGGING_CONVENTION.md). |
| `debug_logs/` | Gỡ lỗi cục bộ; không phải nguồn chính thức. |
| `runtime_backups/` | Bản sao lưu dạng chụp nhanh (tuỳ cấu hình). |
| `nssm-2.24/` | NSSM cho Windows Service (tuỳ môi trường). |
| `.env` | Không trong git; tạo trên máy chủ từ file mẫu. |
| [`.env.redis_template`](.env.redis_template) | Khung cutover Redis — đọc cảnh báo đầu file. |
| `tests/` | Kiểm thử nhẹ — ví dụ [tests/test_ci_smoke.py](tests/test_ci_smoke.py). |
| `.github/workflows/` | Kiểm thử tự động trên kho mã — [runner-tests.yml](.github/workflows/runner-tests.yml). |
| [VERSION](VERSION) | **Nguồn số phiên bản** phát hành / bản build đính kèm (đọc file để biết hiện tại). |

---

<a id="sec-6"></a>

## 6) Cài đặt máy Windows runner mới

1. **Python 3.12.x** — đồng bộ ghi chú trong [requirements.txt](requirements.txt); 64-bit khớp MT5.  
2. **Sao chép** kho mã lên ổ cố định (đường dẫn ngắn, tránh lỗi MT5).  
3. **Môi trường ảo Python** (PowerShell tại gốc repo):

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -r .\requirements.txt
```

4. **Biến môi trường:** danh sách kiểm tra [runner/config/live_backend.env.example](runner/config/live_backend.env.example); tạo `.env` ở **gốc repo** hoặc `runner/.env` (bộ nạp: [runner/app/shared/config.py](runner/app/shared/config.py)). Chuyển đổi Redis: [.env.redis_template](.env.redis_template) + [docs/REDIS_CUTOVER_RUNBOOK.md](docs/REDIS_CUTOVER_RUNBOOK.md).  
5. **Định danh & kết nối:** `NODE_ID`, `RUNNER_ID`, `BACKEND_URL` / `RUNNER_CONTROL_PLANE_URL`, `BACKEND_API_KEY`, `REDIS_URL` / `BOT_COMMAND_QUEUE_REDIS_URL` (**bắt buộc** cho tiến trình tiêu thụ Redis). Nên `RUNNER_TRANSPORT=redis_queue` và `RUNNER_COMMAND_TRANSPORT=redis_queue` — [AGENTS.md](AGENTS.md).  
6. **MT5:** `RUNNER_TEMPLATES_ROOT` trỏ thư mục có `terminal64.exe`; `RUNNER_SLOTS_ROOT` / `MT5_INSTANCES_DIR` → `engineer/slots` (hoặc đường dẫn tuyệt đối). Slot `slot_XX` phải tồn tại trước khi bộ lập lịch gán tài khoản.  
7. **Chạy:** `python -m runner.services.node_control` (NSSM / dịch vụ do vận hành). Một số hệ thống triển khai cần thêm `runner/watchdog.py` cho cổng / điều phối — [runner/README.md](runner/README.md).

---

<a id="sec-7"></a>

## 7) Biến môi trường (nhóm)

> Không đặt bí mật thật vào tài liệu. Danh sách đầy đủ có chú thích trong file: [runner/config/live_backend.env.example](runner/config/live_backend.env.example).

| Nhóm | Biến tiêu biểu | Bắt buộc? |
|------|----------------|-----------|
| **Định danh nút** | `NODE_ID` (hoặc `RUNNER_ID`) | Có |
| **Máy chủ HTTP** | `BACKEND_URL` hoặc `RUNNER_CONTROL_PLANE_URL`, `BACKEND_API_KEY`, `BACKEND_RUNNER_API_PREFIX` | Có khi `RUNNER_REQUIRE_BACKEND_CONNECTION=1` |
| **Kênh lệnh** | `RUNNER_TRANSPORT` / `RUNNER_COMMAND_TRANSPORT` — chỉ `redis_queue` có ý nghĩa | Có |
| **Redis** | `REDIS_URL`, `BOT_COMMAND_QUEUE_REDIS_URL`, override key nếu cần | Có |
| **Đường dẫn khi chạy** | `RUNNER_TEMPLATES_ROOT`, `TEMPLATES_ROOT`, `RUNNER_SLOTS_ROOT`, `MT5_INSTANCES_DIR`, `RUNNER_LOGS_DIR`, … | Thư mục gốc mẫu bắt buộc (có mặc định nếu thư mục chuẩn tồn tại) |
| **An toàn / chính sách** | `RUNNER_MAX_SLOTS`, `RUNNER_REQUIRE_IPC_READY_FOR_START`, `RUNNER_INTERACTIVE_SESSION_REQUIRED`, … | Vận hành thật: bám file mẫu |
| **Telegram / cảnh báo** | `RUNNER_TELEGRAM_*`, `TELEGRAM_*` | Tuỳ chọn |
| **Chỉ công cụ** | `RUNNER_REQUIRE_BACKEND_CONNECTION=0` | Chỉ phát triển cục bộ |

---

<a id="sec-8"></a>

## 8) Lệnh vận hành (chỉ đọc — an toàn)

Từ thư mục gốc repo, Python trong môi trường ảo:

```powershell
.\.venv\Scripts\python.exe --version
.\.venv\Scripts\python.exe -m pip check
.\.venv\Scripts\python.exe -m unittest discover -s tests -p "test_*.py"
.\.venv\Scripts\python.exe -m runner.app.check_connectivity
.\.venv\Scripts\python.exe -m runner.app.runner_live_status
```

Đọc nhật ký cục bộ:

```powershell
.\.venv\Scripts\python.exe .\tools\log_query.py --help
```

Script `tools/`: [tools/README.md](tools/README.md). **Không** liệt kê lệnh có thể làm hỏng hệ thống (`redis-cli FLUSHALL`, dừng hàng loạt tiến trình, …) tại đây.

---

<a id="sec-9"></a>

## 9) Quan sát, nhật ký & kiểm thử tự động

| Chủ đề | Tài liệu / công cụ |
|--------|-------------------|
| **Nhịp tim / trạng thái tức thời** | `python -m runner.app.runner_live_status` (mục 8); máy chủ điều khiển phải thấy nút sau khi đưa vào vận hành. |
| **Nhật ký có cấu trúc** | [docs/LOGGING_CONVENTION.md](docs/LOGGING_CONVENTION.md); thư mục `logs/` và tuỳ cấu hình `runner/logs/` — [runner/logs/README.md](runner/logs/README.md). |
| **Chỉ số / sức khỏe nội bộ runner** | [runner/monitoring/README.md](runner/monitoring/README.md), [runner/alerts/README.md](runner/alerts/README.md). |
| **Kiểm thử tự động trên kho mã** | Quy trình [.github/workflows/runner-tests.yml](.github/workflows/runner-tests.yml) — chạy khi đẩy mã / yêu cầu gộp theo cấu hình nhánh. |

---

<a id="sec-10"></a>

## 10) Danh sách kiểm tra đưa vào vận hành thật

- [ ] **Kiểm tra trước khi chạy:** môi trường ảo + `pip install -r requirements.txt` + `pip check` ổn ([requirements.txt](requirements.txt)).  
- [ ] **`.env`:** đủ biến theo [runner/config/live_backend.env.example](runner/config/live_backend.env.example); không đưa vào git.  
- [ ] **Máy chủ điều khiển:** `python -m runner.app.check_connectivity` → kết nối được.  
- [ ] **Redis:** ping / xác minh theo [docs/REDIS_CUTOVER_RUNBOOK.md](docs/REDIS_CUTOVER_RUNBOOK.md) hoặc sổ tay nội bộ → ổn.  
- [ ] **Mẫu MT5:** có `terminal64.exe`.  
- [ ] **Slot:** `engineer/slots/slot_XX` tồn tại, quyền ghi đúng.  
- [ ] **Khởi động:** `python -m runner.services.node_control` (hoặc dịch vụ tương đương).  
- [ ] **Quan sát:** `runner_live_status` + nhật ký JSON ([docs/LOGGING_CONVENTION.md](docs/LOGGING_CONVENTION.md)) + máy chủ điều khiển thấy nút đã đăng ký.

---

<a id="sec-11"></a>

## 11) Xử lý sự cố (chỉ dẫn nhanh)

| Triệu chứng | Tài liệu |
|-------------|----------|
| Mã lỗi giao tiếp nội bộ MT5 `-10003` / `-10001` / `-10005` | [Sổ tay chẩn đoán](docs/DIAGNOSTIC_RECIPES.md), [sửa lỗi IPC MT5](docs/fixmt5ipc.md), [bản đồ nhật ký MT5](docs/MT5_LOG_DEBUG_MAP.md) |
| Phiên làm việc / màn hình tương tác / NSSM phiên 0 | [runner/config/live_backend.env.example](runner/config/live_backend.env.example), [sổ tay chẩn đoán](docs/DIAGNOSTIC_RECIPES.md) |
| Terminal / thông tin đăng nhập / xác minh | [Sổ tay chẩn đoán](docs/DIAGNOSTIC_RECIPES.md) + [runner/control_plane/README.md](runner/control_plane/README.md) |
| Cầu nối / cầu nối tệp | [runner/mt5_adapter/README.md](runner/mt5_adapter/README.md), nhật ký slot |
| Redis / hết thời gian gọi ngược | [Sổ tay chẩn đoán](docs/DIAGNOSTIC_RECIPES.md), [sổ tay chuyển đổi Redis](docs/REDIS_CUTOVER_RUNBOOK.md) |
| `runtime_state` kẹt giai đoạn khởi tạo | [Sổ tay chẩn đoán](docs/DIAGNOSTIC_RECIPES.md) + [docs/LOGGING_CONVENTION.md](docs/LOGGING_CONVENTION.md) |

---

<a id="sec-12"></a>

## 12) Mở rộng quy mô

- **Sức chứa:** số slot đồng thời theo RAM / CPU / ổ; `RUNNER_MAX_SLOTS` trong [runner/config/live_backend.env.example](runner/config/live_backend.env.example) có thể minh họa cao — **trần thực tế** do [runner/app/shared/config.py](runner/app/shared/config.py) giới hạn cứng; định cỡ phải đối chiếu mã nguồn.  
- **Mỗi tài khoản vận hành thật:** một slot / terminal / worker; không chia sẻ terminal.  
- **Bộ lập lịch:** không gán tài khoản vào slot dính / dành riêng của tài khoản khác — [runner/slot_manager/README.md](runner/slot_manager/README.md).  
- **Mở rộng ngang:** thêm nút Windows + `NODE_ID` / `RUNNER_ID` + **khóa Redis (hàng đợi / luồng) khớp nút** theo máy chủ điều khiển — không bắt buộc một máy Redis riêng từng máy; tiến trình tiêu thụ phải đọc đúng khóa theo nút.

---

<a id="sec-13"></a>

## 13) Hoàn tác tài liệu / thư viện phụ thuộc

Chỉ đổi README / requirements / docs:

```powershell
git checkout -- README.md requirements.txt docs/DOCS_INDEX.md
# hoặc: git revert <mã_gộp_git>
```

**Không** hoàn tác `engineer/slots`, cơ sở dữ liệu, Redis bằng thao tác tay ngẫu nhiên — dùng sổ tay và bản sao lưu đã quy định.

---

<a id="sec-14"></a>

## 14) Đọc sâu trong repo

- **Mục lục tài liệu (Markdown):** [docs/DOCS_INDEX.md](docs/DOCS_INDEX.md)  
- **Runner (3 luồng + package):** [runner/README.md](runner/README.md)  
- **Thứ tự đọc gợi ý:** [runner/app/README.md](runner/app/README.md) → [runner/control_plane/README.md](runner/control_plane/README.md) → [runner/services/README.md](runner/services/README.md) → [runner/command_channel/README.md](runner/command_channel/README.md) → [runner/slot_manager/README.md](runner/slot_manager/README.md) → [runner/schemas/README.md](runner/schemas/README.md) → [runner/models/README.md](runner/models/README.md) → [runner/mt5_adapter/README.md](runner/mt5_adapter/README.md) → [runner/risk_guard/README.md](runner/risk_guard/README.md) → [runner/state_sync/README.md](runner/state_sync/README.md) → [runner/runtime_launcher/README.md](runner/runtime_launcher/README.md) → [runner/event_publisher/README.md](runner/event_publisher/README.md) → [runner/monitoring/README.md](runner/monitoring/README.md) → [runner/alerts/README.md](runner/alerts/README.md) → [runner/app/worker/bot_runner/run_main_flow/README.md](runner/app/worker/bot_runner/run_main_flow/README.md) → [runner/executor_lifecycle/README.md](runner/executor_lifecycle/README.md) → [runner/config/README.md](runner/config/README.md) → [runner/tools/README.md](runner/tools/README.md) → [runner/logs/README.md](runner/logs/README.md)

---

<a id="sec-15"></a>

## 15) Bản quyền & trách nhiệm

- Repo **không** kèm sẵn file giấy phép (`LICENSE`) công khai trong bản chụp này; **điều khoản sử dụng, phân phối và bảo mật dữ liệu** do chủ sở hữu mã nguồn / tổ chức triển khai quy định.  
- Dữ liệu giao dịch, thông tin nhận dạng cá nhân, thông tin đăng nhập sàn: xử lý theo **chính sách tuân thủ nội bộ** (quy định bảo vệ dữ liệu / kiểm toán bảo mật nếu áp dụng) — không mô tả chi tiết trong README.  
- Báo cáo lỗ hổng bảo mật: theo **quy trình an ninh** của tổ chức bạn (thêm địa chỉ thư / cổng nội bộ vào bản sao repo của tổ chức nếu cần).

---

<a id="sec-16"></a>

## 16) Liên hệ & hỗ trợ

Repo mã nguồn **không** gắn địa chỉ chat / thư cố định — mỗi tổ chức triển khai tự gán kênh. Dùng bảng dưới làm **khung sản phẩm** (sao chép vào trang tài liệu nội bộ hoặc điền trực tiếp trong bản sao repo của tổ chức).

### Ma trận leo thang (mẫu — điền tại chỗ)

| Mức độ / tình huống | Ai xử lý | Kênh (điền) |
|---------------------|----------|-------------|
| **Mức 1** — nút không tiêu thụ Redis, toàn bộ slot đứng | Ca trực nền tảng | *Ví dụ: kênh `#runner-incidents`* |
| **Mức 2** — một slot / giao tiếp nội bộ MT5, xác minh thất bại | Nhóm vận hành runner Windows | *Ví dụ: hàng đợi ticket `RUNNER`* |
| **Mức 3** — câu hỏi cấu hình, nâng bản vá nhỏ | Nhóm phát triển / tích hợp | *Ví dụ: kênh chat `#engineering`* |
| **Bảo mật / lộ bí mật** | An ninh + luân chuyển bí mật | *Theo sổ tay nội bộ* |

### Thông tin nên kèm khi mở ticket (tối thiểu)

- `NODE_ID` / `RUNNER_ID`, mã gộp hoặc nhãn phiên bản triển khai; nội dung [VERSION](VERSION) tại thời điểm sự cố.  
- Đã chạy `python -m runner.app.check_connectivity` và `runner_live_status` — **kết quả tóm tắt** (đạt / không đạt, không dán bí mật).  
- Nhật ký đã **ẩn thông tin nhạy cảm** theo [docs/LOGGING_CONVENTION.md](docs/LOGGING_CONVENTION.md); mô tả triệu chứng + khung giờ (UTC).  
- Nếu liên quan Redis: xác nhận đã đối chiếu [docs/REDIS_CUTOVER_RUNBOOK.md](docs/REDIS_CUTOVER_RUNBOOK.md) hoặc sổ tay mạng nội bộ.

### Thời gian đáp ứng (thỏa thuận dịch vụ) — gợi ý ghi trong tài liệu nội bộ tổ chức

README này **không** cam kết mức đáp ứng pháp lý. Tổ chức nên định nghĩa riêng (ví dụ: mức 1 xác nhận trong 15 phút làm việc) và ghi trong tài liệu vận hành nội bộ.

---

*Tài liệu README gốc repo. **Phiên bản phát hành:** chỉ dựa vào [VERSION](VERSION). **Cập nhật nội dung README:** 2026-05-12.*
