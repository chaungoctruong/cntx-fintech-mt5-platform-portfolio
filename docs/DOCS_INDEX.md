# Documentation index (Windows MT5 Runner)

Mục tiêu: một đường vào rõ ràng cho vận hành và kỹ sư mới, thay vì phải mò hàng chục file Markdown rải rác. **Không xóa** các file cũ; index này chỉ **phân loại** và gắn nhãn mức ưu tiên.

---

## 1) Đọc trước (canonical / entry)

| Thứ tự | File | Ghi chú |
|--------|------|---------|
| 1 | [README.md](../README.md) | Entry chính: setup server mới, an toàn production, checklist, lệnh read-only. |
| 2 | [runner/config/live_backend.env.example](../runner/config/live_backend.env.example) | Mẫu biến backend/Redis/đường dẫn (không chứa secret thật). |
| 3 | [docs/QUY_TRINH_DOI_SERVER_RUNNER.md](QUY_TRINH_DOI_SERVER_RUNNER.md) | SOP đổi backend, đổi `NODE_ID`, đổi thư mục project. |
| 4 | [docs/DIAGNOSTIC_RECIPES.md](DIAGNOSTIC_RECIPES.md) | Cookbook: đọc log → hành động (MT5 IPC, Redis, verification). |
| 5 | [docs/LOGGING_CONVENTION.md](LOGGING_CONVENTION.md) | Chuẩn log JSON, rotation, bootstrap — cần khi debug production. |

---

## 2) Setup & bring-up

| File | Nội dung |
|------|-----------|
| [docs/QUY_TRINH_DOI_SERVER_RUNNER.md](QUY_TRINH_DOI_SERVER_RUNNER.md) | Đổi server, runner id, path; `check_connectivity`, `runner_live_status`. |
| [.env.redis_template](../.env.redis_template) | Khung cấu hình khi cutover sang Redis transport (đọc kỹ cảnh báo trong file). |
| [docs/BACKEND_REQUEST_REDIS_CUTOVER.md](BACKEND_REQUEST_REDIS_CUTOVER.md) | Yêu cầu gửi backend/Tailscale + Redis. |
| [docs/REDIS_CUTOVER_RUNBOOK.md](REDIS_CUTOVER_RUNBOOK.md) | Runbook phía Windows sau khi backend giao Redis. |
| [runner/config/live_backend.env.example](../runner/config/live_backend.env.example) | Biến môi trường mẫu cho live backend. |

---

## 3) Kiến trúc & context sản phẩm

| File | Ghi chú |
|------|---------|
| [README.md](../README.md) § Architecture | Tóm tắt control plane Linux + runner Windows + slot MT5. |
| [docs/BACKEND_LEASE_SPEC.md](BACKEND_LEASE_SPEC.md) | Spec lease đăng nhập phân tán (backend; mặc định có thể OFF). |
| [docs/SECRET_ROTATION_CHECKLIST.md](SECRET_ROTATION_CHECKLIST.md) | Checklist xoay secret (vận hành). |
| [docs/WINDOWS_BACKEND_GO_LIVE_RUNBOOK.md](WINDOWS_BACKEND_GO_LIVE_RUNBOOK.md) | Runbook go-live liên quan backend/Windows. |

**Lưu ý:** Trong lịch sử git, README từng liệt kê các file như `AGENTS.md`, `WINDOWS_RUNNER_CLUSTER_SPEC.md`, `ARCHITECTURE_RUNNER.md`, `docs/RUNNER_CONTROL_PLANE_SLOT_ARCHITECTURE.md`, `docs/CURRENT_WINDOWS_RUNNER_PRODUCT_ARCHITECTURE.md`, `docs/DEPRECATED_EXPERIMENTAL_PATHS.md` — **các path đó không có trong snapshot repo hiện tại**. Coi đó là tài liệu ngoài repo hoặc đã di chuyển; dùng bảng *canonical* ở trên và `runner/**/README.md` cho kiến trúc module.

---

## 4) Runbook & vận hành

| File | Nội dung |
|------|-----------|
| [docs/REDIS_CUTOVER_RUNBOOK.md](REDIS_CUTOVER_RUNBOOK.md) | Cutover Redis. |
| [docs/WINDOWS_BACKEND_GO_LIVE_RUNBOOK.md](WINDOWS_BACKEND_GO_LIVE_RUNBOOK.md) | Go-live Windows/backend. |
| [docs/SECRET_ROTATION_CHECKLIST.md](SECRET_ROTATION_CHECKLIST.md) | Xoay khóa/API. |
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

Đường vào chi tiết code (đọc sau khi nắm entry ở trên):

- `runner/schemas/README.md`, `runner/models/README.md`
- `runner/command_channel/README.md`, `runner/event_publisher/README.md`, `runner/alerts/README.md`
- `runner/app/README.md`, `runner/services/README.md`, `runner/slot_manager/README.md`, `runner/runtime_launcher/README.md`
- `runner/mt5_adapter/README.md`, `runner/risk_guard/README.md`, `runner/state_sync/README.md`, `runner/monitoring/README.md`, `runner/control_plane/README.md`

---

## 7) Thử nghiệm / lab / ngữ cảnh lịch sử

| File | Ghi chú |
|------|---------|
| [labs/ea_bridge_minimal/README.md](../labs/ea_bridge_minimal/README.md) | Lab EA bridge tối giản — **không** coi là runbook production. |
| [docs/PROJECT_CONTEXT_FOR_CHATGPT_PRO.md](PROJECT_CONTEXT_FOR_CHATGPT_PRO.md) | Snapshot ngữ cảnh review (ngày trong file); **tham khảo lịch sử**, có thể lệch với `main` hiện tại. |
| [debug_logs/mt5_runtime_logs/_MISSING_PRODUCT_LOGS.md](../debug_logs/mt5_runtime_logs/_MISSING_PRODUCT_LOGS.md) | Ghi chú trong thư mục debug — **không** phải runbook chính thức. |

---

## 8) `engineer/`

| File | Ghi chú |
|------|---------|
| [engineer/README.md](../engineer/README.md) | Template, slot, package runtime (đọc trước khi đụng cấu trúc slot). |

---

## Nguồn chính vs tham khảo

- **Nguồn chính (vận hành + setup mới):** `README.md`, `runner/config/live_backend.env.example`, `docs/QUY_TRINH_DOI_SERVER_RUNNER.md`, `docs/DIAGNOSTIC_RECIPES.md`, `docs/LOGGING_CONVENTION.md`, các runbook trong `docs/*RUNBOOK*.md` và `docs/SECRET_ROTATION_CHECKLIST.md`.
- **Tham khảo lịch sử / snapshot:** `docs/PROJECT_CONTEXT_FOR_CHATGPT_PRO.md`, các file trong `debug_logs/` có `.md`.
- **Thử nghiệm:** `labs/**`.
