# run_main_flow

Gói này tách luồng runtime **START_BOT** khỏi bề mặt import cũ của
`bot_runner/run_main.py`.

Bản đồ gỡ lỗi:

- `../run_main.py`
  - Wrapper tương thích; import hiện có nên tiếp tục dùng đường dẫn này.
- `orchestrator.py`
  - Điều phối vòng đời **START_BOT**: gắn/đăng nhập MT5, trạng thái active job,
    nhịp tim, cầu nối thực thi, tách terminal, dọn dẹp, bàn giao strategy.
- `guards/local_bot_trading.py`
  - Khóa cứng chạy `bot-trading` cục bộ trên Windows khi bot production
    thuộc luồng webhook TradingView từ backend Linux.

Hướng tách thêm sau này:

- `credentials/`
  - Tham chiếu mật khẩu runtime, credential chuẩn bị khởi động, fallback theo slot.
- `terminal/`
  - Kiểm tra owner terminal MT5, cấu hình algo, xác thực trade-ready.
- `state/`
  - Cập nhật active job, đánh dấu fatal/terminal, tệp prepared-start.
- `cleanup/`
  - Dọn phiên MT5 lỗi, dọn khi detach, giữ trạng thái idle.

Giữ `run_bot(...)` export từ `../run_main.py` để worker và import cũ
không phải đổi trong lúc luồng này tiếp tục được tách nhỏ.

---

## (VI) Hướng dẫn nhanh cho vận hành / train

| File | Việc chính |
|------|------------|
| `orchestrator.py` | Vòng đời **START_BOT** trên worker: MT5 init/login, `active_jobs`, heartbeat, execution bridge / EA bridge, detach, cleanup, handoff strategy. |
| `guards/local_bot_trading.py` | Khóa chạy bot **local** `bot-trading` khi production dùng luồng signal từ backend — tránh hai nguồn điều khiển xung đột. |
| `../run_main.py` | Wrapper tương thích import; code mới vẫn có thể import từ đây. |

**Liên quan chính sách lệnh:** lệnh điều khiển bot từ backend vào node chủ yếu qua **Redis** + control plane / `RunnerManager` (xem [`../../../../../AGENTS.md`](../../../../../AGENTS.md)). Thư mục này chỉ chứa **logic chạy bot sau khi** job đã vào slot/worker.

**Gợi ý đọc thêm:** [`../../../README.md`](../../../README.md) (tổng quan `runner/app`).
