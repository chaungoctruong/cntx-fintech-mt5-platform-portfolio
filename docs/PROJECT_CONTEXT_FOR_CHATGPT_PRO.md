# Ngữ cảnh dự án — gửi người rà soát cấp cao

Ngày soạn: 2026-05-04, múi giờ Asia/Bangkok.

**Mục đích:** gửi tệp này cho người rà soát (ChatGPT Pro hoặc tương đương) để đánh giá mức độ sẵn sàng đưa vào vận hành thật.

**An toàn:** tài liệu **cố ý không** chứa mật khẩu thật, khóa API, mật khẩu tài khoản hay nội dung `.env`. Nếu cần bí mật, truyền qua kênh bảo mật, không dán vào chat.

**Tài liệu chuẩn (ưu tiên khi đối chiếu nhánh `main`):** [README.md](../README.md) · [docs/DOCS_INDEX.md](DOCS_INDEX.md) · [AGENTS.md](../AGENTS.md). Tệp này là **ảnh chụp để rà soát**; chi tiết triển khai có thể đã lệch thời.

---

## Tóm tắt một dòng

Dự án là **cụm runner MT5 trên Windows** chạy bot giao dịch GsAlgo do **máy chủ Linux điều khiển**, có slot MT5 ấm, nhận lệnh qua Redis, giám sát worker khi chạy, hỗ trợ cập nhật cấu hình DCA nóng, và các lớp khôi phục / watchdog. Rào cản chính trước go-live: máy chủ Linux phải **chỉ cho một bản triển khai đang chạy trên mỗi tài khoản**, và API trạng thái bot trả **502** làm mất đồng bộ nến / trạng thái.

---

## Kho mã và nhánh

### Kho runner Windows

- Đường dẫn cục bộ: `C:\hatang`
- Remote: `https://github.com/chaungoctruong/hethongwindownsmt5.git`
- Nhánh: `main`
- Một số mã gộp gần đây (tiêu đề gốc tiếng Anh trong lịch sử git):
  - `a078a54` … watchdog cụm
  - `16a20bc` … cấu hình nóng + làm mượt runner
  - `8556a3f` … đồng bộ dọn cục bộ
  - `e212e28` … siết luồng dừng / khôi phục
  - `6ef4021` … manifest slot / mẫu
- Trạng thái git lúc rà soát: sạch, theo `origin/main`.

### Kho bot GsAlgo

- Đường dẫn: `C:\hatang\bot-trading\GsAlgo`
- Remote: `https://github.com/chaungoctruong/GSalgo`
- Nhánh: `main`
- Một số mã gộp gần đây:
  - `a94ae65` … cầu nối trạng thái máy chủ + tải lại cấu hình
  - `de16b7a` … tham số rủi ro cấu hình được
  - `96d2f16` … bỏ một số cổng lỗ liên tiếp
- Trạng thái git: sạch.

---

## Kiến trúc tổng quan

**Phía Windows**

- `runner/watchdog.py` — điểm vào dịch vụ NSSM; giữ các thành phần chính sống; khởi động lại khi lỗi kiểm tra sức khỏe.
- `runner/services/node_control.py` — dịch vụ điều khiển chính; API cục bộ `8811`; cầu nối `18811`.
- `runner/services/runner_manager.py` — điều phối lệnh tới quản lý slot; hỗ trợ `START_BOT`, `STOP_BOT`, `UPDATE_BOT_CONFIG`, lệnh sàn, `SYNC_STATE`; vòng đối soát khởi động chờ, sống MT5, khôi phục, dựng lại slot.
- `runner/slot_manager/manager.py` — vòng đời slot; gán slot; bật/tắt bot; cấu hình; khôi phục.
- `runner/runtime_launcher/launcher.py` — gói cấu hình khi chạy; khởi động worker; cập nhật nóng DCA.
- `runner/app/worker/bootstrap.py` và `runner/app/worker/bot_runner/*` — worker theo tài khoản / bản triển khai; khởi tạo MT5; nhịp tim; ảnh chụp; vỏ chiến lược.
- `engineer/gsalgo_mt5_bot/src/app/runner_impl.py` — lớp mỏng khởi chạy GsAlgo thật; theo dõi cây tiến trình; cập nhật `active_jobs` (các trường `runtime_worker_pid`, `external_bot_*`).
- `runner/app/storage/*` — trạng thái khi chạy, job đang hoạt động, đăng ký slot, lệnh mặt phẳng điều khiển, cấu hình / nhật ký bot.

**Phía Linux / máy chủ**

- Không nằm trong workspace Windows này.
- Sở hữu Mini App API, quản lý triển khai, luồng cập nhật cấu hình, tạo lệnh, thu sự kiện.
- Đường dẫn tham chiếu (từ lần rà Linux trước):
  - `frontend-v2/components/Bot/Mt5BotControlPanel.tsx`
  - `backend_ai/backend/app/schemas/control_plane.py`
  - `backend_ai/backend/app/orchestration/deployment_manager.py`
  - `backend_ai/backend/app/orchestration/deployment_config.py`
  - `backend_ai/backend/app/events/runner_event_ingest.py`

---

## Trạng thái khi chạy (tại thời điểm soạn tệp — có thể đã đổi)

- Dịch vụ Windows `SpiderRunnerCluster`: đang chạy.
- API `127.0.0.1:8811`: đang lắng nghe.
- Cầu nối `127.0.0.1:18811`: đang lắng nghe.
- Số job đang hoạt động: `1`.
- Ví dụ tài khoản / bản triển khai / slot / PID trong tệp gốc — **chỉ mang tính minh họa lịch sử**, không dùng làm hiện trạng thật nếu đã lệch ngày.

---

## Thay đổi quan trọng gần đây

1. **Cập nhật cấu hình DCA nóng trên Windows** — lệnh `UPDATE_BOT_CONFIG`; các tệp: `runner/schemas/commands.py`, `runner/services/runner_manager.py`, `runner/slot_manager/manager.py`, `runner/runtime_launcher/launcher.py`.
2. **GsAlgo tải lại cấu hình khi chạy** — `bot-trading/GsAlgo/bot.py` theo dõi thời gian sửa tệp cấu hình.
3. **Giám sát** — bộ nhớ đệm chỉ số; theo dõi cây tiến trình GsAlgo ngoài.
4. **Watchdog** — khôi phục `runner/watchdog.py` làm điểm vào NSSM.

---

## Đã chạy kiểm tra

- `python -m compileall` trên `runner` và `engineer/gsalgo_mt5_bot`: đạt.
- `compileall` trên `bot-trading/GsAlgo`: đạt.
- Thử khói cập nhật DCA cục bộ: PID không đổi khi nhận `UPDATE_BOT_CONFIG`.

---

## Sự cố: worker mồ côi / hai bản triển khai

**Diễn biến:** cùng một tài khoản có hai bản triển khai chạy song song vài phút (bản cũ trên slot cũ vẫn phát sự kiện trong khi bản mới đã ghi đè `active_jobs`).

**Giả thuyết gốc:** `active_jobs/<account>.json` chỉ theo tài khoản; khi bản triển khai mới ghi đè tệp, tiến trình cũ mất “tay cầm” theo dõi nhưng vẫn chạy.

**Việc cần máy chủ:** trước `START_BOT` mới phải `STOP_BOT` bản cũ và đợi `BOT_STOPPED` (hoặc trạng thái terminal rõ ràng).

---

## Rào cản go-live đã biết

1. **Một bản triển khai đang chạy trên mỗi tài khoản** — máy chủ phải tìm và dừng bản cũ; không chỉ dựa vào `account_id`.
2. **Bật/tắt DCA khi bot chạy** — dùng `UPDATE_BOT_CONFIG`, không tạo bản triển khai mới trừ khi Windows báo không hỗ trợ.
3. **API trạng thái 502** — nhật ký `backend_state_http_502`; cần sửa đường dẫn (ví dụ tiền tố `/api/v2/runner/bot-state/gsalgo`) trước go-live nếu cần lưu nến / trạng thái.
4. **Khôi phục dưới lỗi thật** — thử kill worker / con GsAlgo trên môi trường thử; xác nhận không nhân đôi bản triển khai.
5. **Bí mật** — không commit thư mục lưu runtime có mật khẩu; kiểm tra `.gitignore`.

---

## Tệp nên đọc kỹ

**Runner Windows:** `runner/schemas/commands.py`, `runner/services/runner_manager.py`, `runner/slot_manager/manager.py`, `runner/runtime_launcher/launcher.py`, `runner/app/orchestrator/job_watcher.py`, `runner/app/orchestrator/recovery.py`, `runner/monitoring/mt5_liveness.py`, `runner/services/mt5_recovery_coordinator.py`, `runner/watchdog.py`, `runner/app/worker/bot_runner/active_job_owner.py`, `runner/app/worker/bot_runner/run_main.py`, `engineer/gsalgo_mt5_bot/src/app/runner_impl.py`.

**GsAlgo:** `bot-trading/GsAlgo/bot.py`, `backend_state_store.py`, `state_store_factory.py`, `app_config.py`.

**Linux:** luồng quản lý triển khai, handler DCA, builder payload lệnh, thu sự kiện `BOT_STOPPED` / `BOT_STARTED` / `BOT_CONFIG_UPDATED`, tra cứu bản triển khai đang hoạt động.

---

## Danh sách kiểm tra go-live đề xuất

1. **Linux:** siết một-tài-khoản-một-bản-triển-khai; thử DCA nóng; kiểm thử chống nhân đôi.
2. **Windows:** thử `UPDATE_BOT_CONFIG`; không nhân đôi cây tiến trình; thử khôi phục sau kill có chủ đích.
3. **Trạng thái máy chủ:** sửa 502; xác nhận `store_candle` thành công.
4. **Vận hành:** dịch vụ tự khởi động sau reboot; watchdog là điểm vào NSSM; nhật ký không đầy ổ.
5. **An toàn:** không gửi `.env` qua chat; bí mật ngoài git.

---

## Câu hỏi cho người rà soát

1. Hợp đồng “một bản triển khai đang chạy / tài khoản” có đủ để chặn worker trùng không?
2. `active_jobs` nên theo `account_id` hay `deployment_id` hay cặp `(account_id, deployment_id)`?
3. `UPDATE_BOT_CONFIG` có đủ cho DCA hay nên tổng quát hóa?
4. Lỗi API trạng thái nào phải chặn go-live?
5. Thiết kế khôi phục có an toàn khi worker chết mà MT5 còn sống không?
6. Cần thêm thử nghiệm nào trước khi giao dịch tiền thật?
7. Tín hiệu STOP/DETACH có nên gắn với `deployment_id` / mã sở hữu runtime không?
8. Nhật ký / chỉ số nào phải thành cảnh báo cứng?
9. Rủi ro lưu mật khẩu runtime cục bộ?
10. Sổ tay go-live tối thiểu: khởi động, dừng, DCA, dọn mồ côi, hoàn tác?

---

## Định dạng kết quả mong muốn từ người rà soát

- Kết luận: sẵn sàng / chưa / sẵn sàng có điều kiện.
- Rào cản xếp theo mức độ.
- Đề xuất đổi mã theo kho.
- Thử nghiệm và tiêu chí đạt.
- Sổ tay vận hành.
- Lo ngại an ninh.
