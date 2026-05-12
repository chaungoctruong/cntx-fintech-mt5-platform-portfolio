# runner/alerts - Nhiệm vụ và cách vận hành

## 1) Mục tiêu của module
`runner/alerts` là module phụ trách **cảnh báo lỗi vận hành** của Windows runner qua Telegram.

Nhiệm vụ chính:
- Phát hiện sự kiện/log có dấu hiệu lỗi nghiêm trọng.
- Chuyển nội dung kỹ thuật thành thông điệp dễ đọc cho vận hành (tiếng Việt).
- Gửi cảnh báo lên đúng chat Telegram.
- Giảm spam bằng cơ chế dedupe (không gửi lặp lại cùng lỗi trong khoảng thời gian ngắn).
- Loại bỏ trường nhạy cảm (password, token, api key, chat id...) trước khi đưa vào thông điệp.

## 2) Phạm vi phụ trách
Module này KHÔNG sửa lỗi hệ thống, chỉ làm 4 việc:
1. Nhận đầu vào từ `RunnerEvent` hoặc `logging.LogRecord`.
2. Đánh giá có cảnh báo hay không.
3. Tạo nội dung cảnh báo theo mẫu.
4. Gửi lên Telegram API.

## 3) Các file và vai trò

### `telegram.py`
Chứa class `TelegramErrorNotifier` và `TelegramLogHandler`.

- `TelegramErrorNotifier`:
  - Kiểm tra cấu hình có sẵn sàng hay chưa (`configured`).
  - Lọc event cảnh báo bằng `should_alert_event`.
  - Gửi cảnh báo cho:
    - Event runner (`notify_event`)
    - Lỗi gửi backend thất bại (`notify_backend_delivery_failure`)
    - Log record (`notify_log_record`)
  - Fingerprint + dedupe theo thời gian (`_try_reserve_dedupe_slot`) để tránh gửi trùng.
  - Gọi Telegram API `sendMessage`.

- `TelegramLogHandler`:
  - Logging handler mức `WARNING`.
  - Chuyển bản ghi log vào notifier để gửi Telegram nếu đạt điều kiện.

### `vietnamese_messages.py`
Chứa logic nội dung cảnh báo tiếng Việt:
- Bộ từ khóa nhận diện nguy cơ (`ALERT_TEXT_TOKENS`).
- Mapping nhóm lỗi -> tiêu đề/tóm tắt/hành động đề xuất (`AlertCopy`, `_classify`).
- Render thông điệp có cấu trúc để đội vận hành đọc nhanh:
  - Mức độ
  - Tóm tắt lỗi
  - Tài khoản/Phiên
  - Slot/VPS
  - Nơi báo
  - Mã chi tiết đã làm sạch
  - Hành động đề xuất
- Làm sạch dữ liệu nhạy cảm trước khi hiển thị.

### `__init__.py`
Export API công khai của module:
- `TelegramErrorNotifier`

## 4) Loại sự kiện được ưu tiên cảnh báo
Mặc định ưu tiên cao cho các event:
- `SLOT_DEGRADED`
- `SLOT_BROKEN`
- `COMMAND_REJECTED`
- `ORDER_REJECTED`

Ngoài ra:
- `RUNTIME_LOG` và `SLOT_STATE_CHANGED` sẽ cảnh báo nếu nội dung trúng từ khóa nguy cơ.
- Log level `ERROR` trở lên được cảnh báo.
- Log level thấp hơn vẫn có thể cảnh báo nếu chứa từ khóa nguy cơ.

## 5) Biến môi trường quan trọng
`TelegramErrorNotifier` đọc các biến từ `env`:

- `telegram_error_alerts_enabled` (bật/tắt cảnh báo)
- `telegram_error_bot_token` (bot token Telegram)
- `telegram_error_chat_id` (chat nhận cảnh báo, mặc định đã có sẵn)
- `telegram_error_timeout_sec` (timeout gọi API)
- `telegram_error_dedupe_sec` (thời gian chống gửi trùng)
- `telegram_error_max_text_chars` (giới hạn độ dài thông điệp)
- `telegram_error_tls_verify` (bật/tắt verify TLS)
- `node_id` hoặc `runner_id` (gắn danh tính VPS/runner vào cảnh báo)

## 6) Quy tắc an toàn thông tin
Module tự động bỏ hoặc ẩn các trường nhạy cảm:
- password
- account_password
- token / bot_token
- api_key / backend_api_key
- authorization
- credential_ref
- telegram_id / chat_id

Mục tiêu: người vận hành vẫn đủ thông tin để xử lý, nhưng không lộ secret.

## 7) Quy trình xử lý cảnh báo (để train nhân viên)
1. Runner phát sinh event/log.
2. Module kiểm tra event/log có thuộc nhóm cảnh báo không.
3. Nếu có:
   - Phân loại mức độ/nguyên nhân.
   - Tạo thông điệp tiếng Việt theo mẫu.
   - Dedupe để tránh spam.
   - Gửi Telegram.
4. Nhân viên vận hành đọc cảnh báo theo thứ tự:
   - Mức độ -> Tài khoản/Phiên -> Slot/VPS -> Mã chi tiết -> Nên làm.
5. Thực hiện hành động đề xuất và đối chiếu log hệ thống.

## 8) Giới hạn hiện tại
- Không tự động khắc phục lỗi, chỉ cảnh báo.
- Dedupe là theo fingerprint và cửa sổ thời gian, không phải anti-spam theo ngữ cảnh mở rộng.
- Chat ID mặc định đang hard-code; cần quản lý biến môi trường cẩn thận theo từng môi trường (dev/staging/prod).

## 9) Checklist onboarding nhanh
Nhân viên mới cần nắm:
- Sự khác nhau giữa event alert và log alert.
- 4 event ưu tiên cao cần phản ứng ngay.
- Cách đọc thông điệp (Mức -> Lỗi -> Nên làm).
- Không chia sẻ lại thông điệp có dữ liệu nội bộ ra ngoài.
- Khi cần leo thang (escalate) nếu lỗi lặp lại liên tục hoặc liên quan live trade.
