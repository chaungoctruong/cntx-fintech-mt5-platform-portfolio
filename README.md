# Windows MT5 Runner (production-oriented)

Repo gốc vận hành: thư mục chứa `runner/`, `requirements.txt`, và `VERSION` (snapshot hiện tại: **0.1.0** — chỉ bump khi có quyết định release sản phẩm).

**Chỉ mục tài liệu:** [docs/DOCS_INDEX.md](docs/DOCS_INDEX.md) — đọc file này nếu bạn lạc giữa nhiều file Markdown.

### Release freeze / server scaling

- [docs/CONFIG_MANIFEST_TEMPLATE.md](docs/CONFIG_MANIFEST_TEMPLATE.md) — manifest cấu hình (placeholder, không secret).  
- [docs/SCALE_NEW_SERVER_RUNBOOK.md](docs/SCALE_NEW_SERVER_RUNBOOK.md) — clone tag, venv, env, preflight, health.  
- [docs/RELEASE_FREEZE_CHECKLIST.md](docs/RELEASE_FREEZE_CHECKLIST.md) — checklist trước tag / scale.  
- Preflight read-only: `tools/preflight_windows_runner.ps1`

---

## 1) Project overview

- **Repo này làm gì:** node Windows thực thi bot MetaTrader 5 theo lệnh từ control plane Linux (HTTP API + Redis stream/queue), quản lý slot/terminal/worker, đồng bộ trạng thái, heartbeat, verification account, và recovery có kiểm soát.
- **Vai trò Windows runner:** nhận command (`START_BOT`, `STOP_BOT`, verification, …), gán **một slot/terminal** rõ ràng cho từng luồng account, điều phối worker Python + MT5, phát event về backend. MT5 nhạy IPC/session nên runner chạy trong bối cảnh desktop tương tác đúng policy (xem runbook và `RUNNER_INTERACTIVE_SESSION_REQUIRED` trong `runner/config/live_backend.env.example`).
- **EA File Bridge:** khi bật luồng bridge, một phần giao tiếp có thể đi qua file/artifact thay vì chỉ dựa vào Python MT5 IPC — chi tiết kiến trúc: `runner/mt5_adapter/README.md`, `runner/app/worker/bot_runner/run_main_flow/README.md`.

---

## 2) Production safety rules

- **Không** chỉnh `.env` production trực tiếp trong phiên làm việc thử nghiệm; luôn backup, maintenance window, và checklist `docs/SECRET_ROTATION_CHECKLIST.md` / `docs/QUY_TRINH_DOI_SERVER_RUNNER.md`.
- **Không** kill `terminal64.exe`, tiến trình Python runner live, hay restart NSSM/service ngoài cửa sổ bảo trì đã thống nhất.
- **Không** xóa key Redis, truncate DB, hay chạy lệnh “cleanup” hàng loạt trên backend từ máy runner nếu không có runbook.
- **Không** dán secret (API key, password Redis, login MT5, token Telegram, …) vào chat, ticket, hay commit git. Chỉ dùng `runner/config/live_backend.env.example` và `.env.redis_template` làm **khung**; secret thật qua kênh bảo mật.
- **Không** coi thay đổi `requirements.txt` trên máy live là đủ: cài trong **venv mới**, kiểm tra trên staging trước khi rollout.

---

## 3) Architecture summary (rút gọn)

| Thành phần | Vai trò |
|------------|---------|
| **Linux control plane / backend** | API runner, dispatch command, nhận event/heartbeat, persistence phía SaaS. |
| **Windows runner (`node_control`)** | Tiến trình cổng: đăng ký node, ingest command (Redis hoặc HTTP poll), orchestrate `RunnerManager` + slot. |
| **MT5 slot / terminal** | Mỗi slot thư mục riêng dưới `engineer/slots/` (mặc định), clone từ template `engineer/templates/templates/`. |
| **Worker** | Tiến trình Python theo job/bot; giao tiếp MT5 qua adapter (worker-owned terminal, có thể kết hợp file bridge). |
| **Redis** | Stream/queue lệnh, consumer group, tùy chọn mirror event (theo env). |
| **EA File Bridge** | Tuỳ cấu hình chiến lược; xem tài liệu adapter và `labs/ea_bridge_minimal/` (lab, không phải SOP production). |

---

## 4) Directory map

| Đường dẫn | Mô tả ngắn |
|-----------|------------|
| `runner/` | Toàn bộ logic runtime: control plane, slot manager, launcher, MT5 adapter, schemas, monitoring. |
| `scripts/` | Script hỗ trợ vận hành (nếu có trong snapshot). |
| `tools/` | Tiện ích (ví dụ `log_query.py`, `ssh_tunnel_178.py` — cái sau cần `paramiko`, đã khai báo trong `requirements.txt`). |
| `docs/` | Runbook, diagnostic, logging, cutover Redis, SOP đổi server. |
| `engineer/` | Template MT5, slot runtime, packages — **dữ liệu slot là runtime**; không commit secret vào đây. |
| `logs/` | Log runner theo policy rotation (xem `docs/LOGGING_CONVENTION.md`). |
| `debug_logs/` | Thư mục debug cục bộ; có thể chứa file `.md` ghi chú, không phải nguồn chính thức. |
| `runtime_backups/` | Backup snapshot runtime (nếu được cấu hình tạo tại máy). |
| `nssm-2.24/` | NSSM dùng khi cài Windows service (môi trường cụ thể do vận hành quyết định). |
| `.env` | **Không** có trong git; tạo từ template/example trên server. |
| `.env.redis_template` | Khung biến khi cutover sang Redis transport — đọc cảnh báo đầu file. |
| `tests/` | Smoke/unit nhẹ (ví dụ `tests/test_ci_smoke.py`). |
| `VERSION` | Snapshot phiên bản tài liệu/artifact repo (hiện **0.1.0**). |

---

## 5) Fresh server setup

1. **Python:** khuyến nghị **3.12.x** (đồng bộ với ghi chú trong `requirements.txt`; cùng kiến trúc 64-bit với MT5).  
2. **Clone repo** về ổ cố định (tránh path quá dài; MT5 nhạy đường dẫn).  
3. **Tạo venv mới** (ví dụ PowerShell tại thư mục gốc repo):

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -r .\requirements.txt
```

4. **Sao chép cấu hình env:** dùng `runner/config/live_backend.env.example` làm checklist; tạo `.env` ở **gốc repo** hoặc `runner/.env` (loader chấp nhận cả hai — xem `runner/app/shared/config.py`). Với cutover Redis, đối chiếu thêm `.env.redis_template` và `docs/REDIS_CUTOVER_RUNBOOK.md`.  
5. **Runner id / backend / Redis:** đặt `NODE_ID`, `RUNNER_ID`, `BACKEND_URL` / `RUNNER_CONTROL_PLANE_URL`, `BACKEND_API_KEY`, và `REDIS_URL` / `BOT_COMMAND_QUEUE_REDIS_URL` (nếu transport không phải `http_poll` thuần).  
6. **MT5 template & slot:** đảm bảo `RUNNER_TEMPLATES_ROOT` trỏ tới thư mục có `terminal64.exe`; `RUNNER_SLOTS_ROOT` / `MT5_INSTANCES_DIR` trỏ tới `engineer/slots` (hoặc đường dẫn tuyệt đối đã chuẩn bị). Slot `slot_XX` phải tồn tại trước khi expect scheduler gán account.  
7. **Bring-up tiến trình chính:** entrypoint dự án là `python -m runner.services.node_control` (thường được NSSM/service bọc ngoài — cấu hình service thuộc vận hành, không mô tả chi tiết trong repo này).

---

## 6) Environment variables (theo nhóm)

> **Không** đặt giá trị thật vào tài liệu. Dùng `runner/config/live_backend.env.example` làm danh sách đầy đủ có comment.

| Nhóm | Biến tiêu biểu | Bắt buộc? |
|------|----------------|-----------|
| **Định danh node** | `NODE_ID` (hoặc `RUNNER_ID`) | Có |
| **Backend HTTP** | `BACKEND_URL` hoặc `RUNNER_CONTROL_PLANE_URL`, `BACKEND_API_KEY`, `BACKEND_RUNNER_API_PREFIX` | Có (khi `RUNNER_REQUIRE_BACKEND_CONNECTION=1`) |
| **Transport** | `RUNNER_TRANSPORT` / `RUNNER_COMMAND_TRANSPORT` (`redis_queue`, `http_poll`, `auto`) | Có (mặc định thường Redis) |
| **Redis** | `REDIS_URL`, `BOT_COMMAND_QUEUE_REDIS_URL`, các key queue/stream override nếu cần | Có nếu không dùng thuần `http_poll` |
| **Đường dẫn runtime** | `RUNNER_TEMPLATES_ROOT`, `TEMPLATES_ROOT`, `RUNNER_SLOTS_ROOT`, `MT5_INSTANCES_DIR`, `RUNNER_LOGS_DIR`, … | `TEMPLATES_ROOT`/`RUNNER_TEMPLATES_ROOT` bắt buộc (có default trong code nếu tồn tại thư mục chuẩn) |
| **An toàn / policy** | `RUNNER_MAX_SLOTS`, `RUNNER_REQUIRE_IPC_READY_FOR_START`, `RUNNER_INTERACTIVE_SESSION_REQUIRED`, … | Tùy môi trường; production nên bám example |
| **Telegram / alert** | `RUNNER_TELEGRAM_*`, `TELEGRAM_*` | Optional |
| **Tắt bắt buộc backend (chỉ tooling)** | `RUNNER_REQUIRE_BACKEND_CONNECTION=0` | Chỉ máy dev cục bộ |

Chi tiết đầy đủ và giá trị mẫu an toàn: **`runner/config/live_backend.env.example`**.

---

## 7) Common commands (read-only / an toàn)

Chạy trong thư mục gốc repo, Python từ venv:

```powershell
.\.venv\Scripts\python.exe --version
.\.venv\Scripts\python.exe -m pip check
.\.venv\Scripts\python.exe -m unittest discover -s tests -p "test_*.py"
.\.venv\Scripts\python.exe -m runner.app.check_connectivity
.\.venv\Scripts\python.exe -m runner.app.runner_live_status
```

Đọc log cục bộ (nếu cần):

```powershell
.\.venv\Scripts\python.exe .\tools\log_query.py --help
```

**Không** liệt kê ở đây các lệnh `redis-cli FLUSHALL`, kill process hàng loạt, hay thao tác DB destructive.

---

## 8) Deployment / runner bring-up checklist

- [ ] **Preflight:** Python + venv + `pip install -r requirements.txt` xong; `pip check` không báo broken deps.  
- [ ] **`.env`:** đủ biến theo `live_backend.env.example`; không commit file này.  
- [ ] **Backend:** `python -m runner.app.check_connectivity` → backend reachable.  
- [ ] **Redis:** cùng lệnh hoặc ping Redis theo runbook → PING OK (nếu transport cần Redis).  
- [ ] **MT5 template:** thư mục template có `terminal64.exe`.  
- [ ] **Slot folder:** `engineer/slots/slot_XX` tồn tại, quyền ghi phù hợp.  
- [ ] **Start runner:** `python -m runner.services.node_control` (hoặc service đã cấu hình tương đương).  
- [ ] **Heartbeat / state:** `runner_live_status` + log JSON (`docs/LOGGING_CONVENTION.md`) + xác nhận phía backend có node đăng ký.

---

## 9) Debug / troubleshooting (pointer)

| Triệu chứng | Nơi xử lý chi tiết |
|-------------|-------------------|
| MT5 IPC `-10003` / `-10001` / `-10005` | `docs/DIAGNOSTIC_RECIPES.md`, `docs/fixmt5ipc.md`, `docs/MT5_LOG_DEBUG_MAP.md` |
| Session / interactive desktop / NSSM session 0 | `runner/config/live_backend.env.example` (comment), `docs/DIAGNOSTIC_RECIPES.md` |
| Terminal không login / credential | Diagnostic recipes + verification flow trong `runner/control_plane/` |
| Bridge heartbeat / file bridge | `runner/mt5_adapter/README.md`, log slot tương ứng |
| Redis / backend callback timeout | `docs/DIAGNOSTIC_RECIPES.md`, `docs/REDIS_CUTOVER_RUNBOOK.md` |
| `runtime_state` kẹt bootstrapping | Diagnostic recipes + log phase trong LOGGING_CONVENTION |

---

## 10) Scaling notes

- Một VPS Windows chỉ nên chạy **số slot đồng thời** phù hợp RAM/CPU/ổ đĩa. `runner/config/live_backend.env.example` có thể minh họa `RUNNER_MAX_SLOTS` cao; **trần thực tế** do `runner/app/shared/config.py` áp dụng (clamp theo policy SaaS) — luôn đối chiếu code khi sizing.  
- **Mỗi account active:** một slot/terminal/worker riêng; không chia sẻ terminal giữa nhiều account production.  
- **Không** dispatch account khác vào slot sticky/reserved của account khác (policy scheduler phía Linux phải khớp; runner enforce slot contract — đọc `runner/slot_manager/README.md`).  
- Scale ngang: thêm **node Windows** + `NODE_ID` mới + queue Redis riêng cho node đó.

---

## 11) Rollback (chỉ tài liệu & dependency)

Nếu chỉ thay đổi `README.md`, `requirements.txt`, hoặc `docs/*.md`:

```powershell
git checkout -- README.md requirements.txt docs/DOCS_INDEX.md
# hoặc revert từng commit: git revert <commit_sha>
```

**Không** rollback runtime (`engineer/slots`, database, Redis) bằng tay qua lệnh ngẫu nhiên; dùng runbook và backup đã quy định.

---

## 12) Đọc thêm trong repo

- **Index toàn bộ Markdown:** [docs/DOCS_INDEX.md](docs/DOCS_INDEX.md)  
- **Bản đồ module `runner/` (đọc theo thứ tự):**  
  `runner/schemas/README.md` → `runner/models/README.md` → `runner/command_channel/README.md` → `runner/slot_manager/README.md` → `runner/runtime_launcher/README.md` → `runner/mt5_adapter/README.md` → `runner/state_sync/README.md` → `runner/event_publisher/README.md` → `runner/monitoring/README.md` → `runner/alerts/README.md`
