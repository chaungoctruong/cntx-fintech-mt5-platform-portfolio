# runner/config — File mẫu cấu hình (không chứa secret thật)

## 1) Mục tiêu
Thư mục này chỉ chứa **ví dụ** cấu hình để onboard / review PR — **không** dùng trực tiếp làm `.env` production (secret phải lấy từ vault/quy trình nội bộ).

## 2) File

| File | Việc |
|------|------|
| `live_backend.env.example` | Checklist biến môi trường khi nối backend live (Redis URL, `NODE_ID`, API key placeholder, …). |
| `runner_node.example.json` | Mẫu metadata node (nếu dùng flow deploy đọc JSON). |
| `brokers.example.json` | Mẫu cấu hình broker (tham chiếu). |

## 3) Liên kết
- [`../README.md`](../README.md) — mục lục `runner/`.
- [`../../AGENTS.md`](../../AGENTS.md) — chính sách Redis + transport.
