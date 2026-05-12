# `runner/` — Mục lục tài liệu nội bộ

Đọc **trước tiên** chính sách chung (repo gốc): [`../AGENTS.md`](../AGENTS.md) — lệnh + job verification chỉ từ **Redis**; HTTP backend dùng cho API (heartbeat, bundle, event, callback), **không** thay cho hàng đợi lệnh.

## Đường dữ liệu lệnh (tóm tắt để không nhầm)

| Luồng | Redis / cổng | File / module tiêu thụ |
|--------|----------------|-------------------------|
| **Ứng dụng nhỏ vòng đời** (bật/tắt/tách mềm/dọn) | Luồng theo `MT5_COMMAND_STREAM_KEY` + luồng theo nút (`RunnerEnv`) | `app/gateway/redis_listener.py` → `storage/pending_jobs/` → `app/orchestrator/job_watcher.py` |
| **Mặt phẳng điều khiển** (`RunnerCommand`, START/STOP, PLACE/CLOSE…) | Hàng đợi / luồng theo `MT5_RUNNER_COMMAND_QUEUE`, xác minh theo `MT5_RUNNER_VERIFICATION_QUEUE` | `control_plane/service.py` → `services/runner_manager.py` → `slot_manager/` |
| **Lệnh nội bộ / công cụ** | Không qua Redis công khai | `command_channel/` (HTTP/TCP máy cục bộ) → đổ vào `RunnerManager` |

## README theo thư mục (train lần lượt)

1. [`app/README.md`](app/README.md) — cổng, điều phối, worker, lưu trữ.
2. [`control_plane/README.md`](control_plane/README.md) — tiêu thụ Redis + HTTP máy chủ + xác minh.
3. [`services/README.md`](services/README.md) — `node_control`, `RunnerManager`, khôi phục.
4. [`command_channel/README.md`](command_channel/README.md) — trình lắng nghe nội bộ.
5. [`slot_manager/README.md`](slot_manager/README.md) — trạng thái slot, bật/tắt, tuyến thực thi.
6. [`schemas/README.md`](schemas/README.md) — `RunnerCommand` / `RunnerEvent`.
7. [`models/README.md`](models/README.md) — trạng thái slot, mã hợp đồng.
8. [`mt5_adapter/README.md`](mt5_adapter/README.md) — cầu nối tới worker MT5.
9. [`risk_guard/README.md`](risk_guard/README.md) — giới hạn tốc độ / idempotent.
10. [`state_sync/README.md`](state_sync/README.md) — hỏi trạng thái, vị trí sự kiện.
11. [`runtime_launcher/README.md`](runtime_launcher/README.md) — khởi chạy / dừng tiến trình khi chạy.
12. [`event_publisher/README.md`](event_publisher/README.md) — đẩy luồng Redis + nhánh Telegram phát sự kiện.
13. [`monitoring/README.md`](monitoring/README.md) — nhịp tim, sống, chỉ số.
14. [`alerts/README.md`](alerts/README.md) — thông báo Telegram.
15. [`app/worker/bot_runner/run_main_flow/README.md`](app/worker/bot_runner/run_main_flow/README.md) — bản đồ tệp luồng `START_BOT`.
16. [`executor_lifecycle/README.md`](executor_lifecycle/README.md) — ràng buộc executor (mỏng).
17. [`config/README.md`](config/README.md) — tệp `.env` / JSON mẫu.
18. [`tools/README.md`](tools/README.md) — dòng lệnh trong gói `runner/tools`.
19. [`logs/README.md`](logs/README.md) — thư mục nhật ký mặc định trên nút.

**Cấu hình mẫu (không secret):** [`config/live_backend.env.example`](config/live_backend.env.example).

**Tiến trình giữ cổng / điều phối sống:** tệp `watchdog.py` trong thư mục `runner/` (tham số `--help` / `MODE` trong mã nguồn — dùng khi cấu hình NSSM hoặc dịch vụ Windows).

**Script vận hành repo (ngoài `runner/tools`):** thư mục [`../tools/README.md`](../tools/README.md) ở gốc repo (kiểm tra đầu vào, `log_query`, đồng bộ biến môi trường, …).
