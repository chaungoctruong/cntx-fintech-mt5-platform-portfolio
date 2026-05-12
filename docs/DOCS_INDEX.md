# Mục lục tài liệu (Runner MT5 Windows)

Mục tiêu: một đường vào rõ ràng cho vận hành và kỹ sư mới, thay vì phải mò hàng chục file Markdown rải rác. **Không xóa** các file cũ; mục lục này chỉ **phân loại** và gắn nhãn mức ưu tiên. Các sổ tay trong `docs/` dùng **tiếng Việt có dấu** (kèm thuật ngữ tiếng Anh khi cần).

---

## 1) Đọc trước (tài liệu chuẩn / cửa vào)

| Thứ tự | File | Ghi chú |
|--------|------|---------|
| 1 | [README.md](../README.md) | **Cửa vào sản phẩm:** phần mở đầu, mục lục 16 mục, tiền đề triển khai, kiến trúc (kèm sơ đồ), danh sách kiểm tra go-live, [§16 Liên hệ & hỗ trợ](../README.md#sec-16) (ma trận leo thang mẫu). |
| 1a | [AGENTS.md](../AGENTS.md) | **Bắt buộc khi chỉnh lệnh/Redis:** runner chỉ đọc lệnh + việc xác minh từ Redis; giá trị `RUNNER_TRANSPORT` khác `redis_queue` chỉ gây cảnh báo nhật ký, **không** đổi việc chỉ nhận qua Redis. |
| 2 | [runner/config/live_backend.env.example](../runner/config/live_backend.env.example) | Mẫu biến backend/Redis/đường dẫn (không chứa secret thật). |
| 3 | [runner/README.md](../runner/README.md) | Mục lục nội bộ `runner/`: **bảng 3 luồng** (vòng đời ứng dụng nhỏ / mặt phẳng điều khiển / kênh lệnh nội bộ). |
| 4 | [docs/QUY_TRINH_DOI_SERVER_RUNNER.md](QUY_TRINH_DOI_SERVER_RUNNER.md) | SOP đổi backend, đổi `NODE_ID`, đổi thư mục project. |
| 5 | [docs/DIAGNOSTIC_RECIPES.md](DIAGNOSTIC_RECIPES.md) | Sổ tay: đọc nhật ký → hành động (IPC MT5, Redis, xác minh). |
| 6 | [docs/LOGGING_CONVENTION.md](LOGGING_CONVENTION.md) | Quy ước nhật ký JSON, luân phiên tệp, khởi tạo — cần khi gỡ lỗi vận hành thật. |

---

## 2) Cài đặt và đưa vào vận hành

| File | Nội dung |
|------|-----------|
| [docs/SCALE_NEW_SERVER_RUNBOOK.md](SCALE_NEW_SERVER_RUNBOOK.md) | Sao chép nhãn, môi trường ảo, biến môi trường, kiểm tra đầu vào, sức khỏe — mở rộng nút Windows. |
| [docs/RELEASE_FREEZE_CHECKLIST.md](RELEASE_FREEZE_CHECKLIST.md) | Danh sách kiểm tra trước nhãn / phát hành. |
| [docs/CONFIG_MANIFEST_TEMPLATE.md](CONFIG_MANIFEST_TEMPLATE.md) | Manifest cấu hình (placeholder, không secret). |
| [tools/README.md](../tools/README.md) | Script vận hành gốc repo (kiểm tra đầu vào, `log_query`, đồng bộ biến môi trường, …). |
| [docs/QUY_TRINH_DOI_SERVER_RUNNER.md](QUY_TRINH_DOI_SERVER_RUNNER.md) | Đổi server, runner id, path; `check_connectivity`, `runner_live_status`. |
| [.env.redis_template](../.env.redis_template) | Khung cấu hình khi **chuyển đổi** sang vận chuyển Redis (đọc kỹ cảnh báo trong file). |
| [docs/BACKEND_REQUEST_REDIS_CUTOVER.md](BACKEND_REQUEST_REDIS_CUTOVER.md) | Yêu cầu gửi nhóm máy chủ: Tailscale + Redis. |
| [docs/REDIS_CUTOVER_RUNBOOK.md](REDIS_CUTOVER_RUNBOOK.md) | Sổ tay phía Windows sau khi máy chủ bàn giao Redis. |
| [runner/config/live_backend.env.example](../runner/config/live_backend.env.example) | Biến môi trường mẫu cho live backend. |

---

## 3) Kiến trúc & context sản phẩm

| File | Ghi chú |
|------|---------|
| [README.md](../README.md) — §4 Kiến trúc | Tóm tắt máy chủ điều khiển Linux + runner Windows + Redis + slot MT5; sơ đồ Mermaid. |
| [docs/BACKEND_LEASE_SPEC.md](BACKEND_LEASE_SPEC.md) | Đặc tả cho thuê đăng nhập phân tán (phía máy chủ; mặc định có thể tắt). |
| [docs/SECRET_ROTATION_CHECKLIST.md](SECRET_ROTATION_CHECKLIST.md) | Danh sách kiểm tra luân chuyển bí mật (vận hành). |
| [docs/WINDOWS_BACKEND_GO_LIVE_RUNBOOK.md](WINDOWS_BACKEND_GO_LIVE_RUNBOOK.md) | Sổ tay đưa vào vận hành liên quan máy chủ / Windows. |

**Lưu ý:** Trong lịch sử git, README từng liệt kê các tệp như `WINDOWS_RUNNER_CLUSTER_SPEC.md`, … — **các đường dẫn đó không có trong bản chụp repo hiện tại**. Coi đó là tài liệu ngoài repo hoặc đã di chuyển; dùng bảng *chuẩn* ở trên, [AGENTS.md](../AGENTS.md), [runner/README.md](../runner/README.md), và các `runner/**/README.md` cho kiến trúc module.

---

## 4) Sổ tay vận hành

| File | Nội dung |
|------|-----------|
| [docs/REDIS_CUTOVER_RUNBOOK.md](REDIS_CUTOVER_RUNBOOK.md) | Chuyển đổi Redis. |
| [docs/WINDOWS_BACKEND_GO_LIVE_RUNBOOK.md](WINDOWS_BACKEND_GO_LIVE_RUNBOOK.md) | Đưa vào vận hành Windows / máy chủ. |
| [docs/SECRET_ROTATION_CHECKLIST.md](SECRET_ROTATION_CHECKLIST.md) | Thu hồi khóa / API. |
| [docs/QUY_TRINH_DOI_SERVER_RUNNER.md](QUY_TRINH_DOI_SERVER_RUNNER.md) | Đổi server / runner / path. |

---

## 5) Debug MT5 & IPC

| File | Nội dung |
|------|-----------|
| [docs/DIAGNOSTIC_RECIPES.md](DIAGNOSTIC_RECIPES.md) | Xử lý theo triệu chứng. |
| [docs/fixmt5ipc.md](fixmt5ipc.md) | Ghi chép sửa IPC MT5 (tham khảo). |
| [docs/MT5_LOG_DEBUG_MAP.md](MT5_LOG_DEBUG_MAP.md) | Ánh xạ log MT5 → ý nghĩa debug. |

---

## 6) Module `runner/` (README nội bộ từng package)

Đường vào chi tiết code — **đọc sau** [runner/README.md](../runner/README.md) (mục lục có thứ tự + bảng 3 luồng):

| Package | README |
|---------|--------|
| Gateway / orchestrator / worker / storage | [runner/app/README.md](../runner/app/README.md) |
| Control plane consumer | [runner/control_plane/README.md](../runner/control_plane/README.md) |
| `node_control`, `RunnerManager` | [runner/services/README.md](../runner/services/README.md) |
| Command channel localhost | [runner/command_channel/README.md](../runner/command_channel/README.md) |
| Slot state & contract | [runner/slot_manager/README.md](../runner/slot_manager/README.md) |
| `RunnerCommand` / events | [runner/schemas/README.md](../runner/schemas/README.md), [runner/models/README.md](../runner/models/README.md) |
| MT5 adapter | [runner/mt5_adapter/README.md](../runner/mt5_adapter/README.md) |
| Risk / idempotency | [runner/risk_guard/README.md](../runner/risk_guard/README.md) |
| State sync | [runner/state_sync/README.md](../runner/state_sync/README.md) |
| Runtime launcher | [runner/runtime_launcher/README.md](../runner/runtime_launcher/README.md) |
| Event publisher / alerts | [runner/event_publisher/README.md](../runner/event_publisher/README.md), [runner/alerts/README.md](../runner/alerts/README.md) |
| Monitoring | [runner/monitoring/README.md](../runner/monitoring/README.md) |
| START_BOT flow map | [runner/app/worker/bot_runner/run_main_flow/README.md](../runner/app/worker/bot_runner/run_main_flow/README.md) |
| Executor lifecycle | [runner/executor_lifecycle/README.md](../runner/executor_lifecycle/README.md) |
| Config / env | [runner/config/README.md](../runner/config/README.md) |
| CLI `runner/tools` | [runner/tools/README.md](../runner/tools/README.md) |
| Thư mục log runtime `runner/logs` | [runner/logs/README.md](../runner/logs/README.md) |

---

## 7) Thử nghiệm / lab / ngữ cảnh lịch sử

| File | Ghi chú |
|------|---------|
| [labs/ea_bridge_minimal/README.md](../labs/ea_bridge_minimal/README.md) | Lab EA bridge tối giản — **không** coi là runbook production; không thay chính sách Redis/command trong [AGENTS.md](../AGENTS.md). |
| [docs/PROJECT_CONTEXT_FOR_CHATGPT_PRO.md](PROJECT_CONTEXT_FOR_CHATGPT_PRO.md) | Snapshot ngữ cảnh review (ngày trong file); **tham khảo lịch sử**, có thể lệch với `main` hiện tại. |
| [debug_logs/mt5_runtime_logs/_MISSING_PRODUCT_LOGS.md](../debug_logs/mt5_runtime_logs/_MISSING_PRODUCT_LOGS.md) | Ghi chú audit log tự động — **không** phải runbook chính thức. |

---

## 8) `engineer/`

| File | Ghi chú |
|------|---------|
| [engineer/README.md](../engineer/README.md) | Wrapper runtime bot, inventory, checklist — đọc trước khi đụng cấu trúc slot. |

---

## Nguồn chính vs tham khảo

- **Nguồn chính (vận hành + setup mới):** [README.md](../README.md), [AGENTS.md](../AGENTS.md), [runner/README.md](../runner/README.md), [runner/config/live_backend.env.example](../runner/config/live_backend.env.example), [docs/QUY_TRINH_DOI_SERVER_RUNNER.md](QUY_TRINH_DOI_SERVER_RUNNER.md), [docs/DIAGNOSTIC_RECIPES.md](DIAGNOSTIC_RECIPES.md), [docs/LOGGING_CONVENTION.md](LOGGING_CONVENTION.md), [tools/README.md](../tools/README.md), các runbook `docs/*RUNBOOK*.md` và [docs/SECRET_ROTATION_CHECKLIST.md](SECRET_ROTATION_CHECKLIST.md).
- **Tham khảo lịch sử / snapshot:** [docs/PROJECT_CONTEXT_FOR_CHATGPT_PRO.md](PROJECT_CONTEXT_FOR_CHATGPT_PRO.md), các file trong `debug_logs/` có `.md`.
- **Thử nghiệm:** `labs/**`.
