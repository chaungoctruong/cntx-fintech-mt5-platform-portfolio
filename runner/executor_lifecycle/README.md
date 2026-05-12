# runner/executor_lifecycle — Liên kết vòng đời executor

## 1) Mục tiêu
Gói nhẹ gom **liên kết / siêu dữ liệu** cho vòng đời executor (khởi tạo, gắn với slot/runtime), để tách bề mặt import khỏi các module nặng (`slot_manager`, `runtime_launcher`).

## 2) File

| File | Việc |
|------|------|
| `bindings.py` | Định nghĩa / export các dataclass liên kết hoặc factory phục vụ vòng đời executor (chi tiết trong mã nguồn). |
| `__init__.py` | Marker package; có thể re-export symbol cho import ngắn. |

## 3) Khi train nhân viên
- **Đọc sau** `runner/services/README.md` và `runner/runtime_launcher/README.md` — đa số logic thực nằm ở đó.
- Chỉ đụng thư mục này khi refactor/import surface hoặc khi stack trace trỏ vào `executor_lifecycle`.

## 4) Liên kết
- [`../../AGENTS.md`](../../AGENTS.md) (repo gốc) — chính sách Redis cho lệnh.
- [`../README.md`](../README.md) — mục lục `runner/`.
