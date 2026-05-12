# runner/event_publisher - Nhiệm vụ và cách hoạt động

## 1) Mục tiêu của module
`runner/event_publisher` là lớp xuất bản sự kiện runtime của runner ra Redis stream, đồng thời kích hoạt cảnh báo Telegram cho các sự kiện quan trọng.

Nhiệm vụ chính:
- Nhận `RunnerEvent` từ các thành phần runtime.
- Chuẩn hóa payload event theo contract dùng chung.
- Đẩy event vào Redis stream để backend hoặc bên tiêu thụ stream phía sau xử lý.
- Bắn alert Telegram khi event có dấu hiệu lỗi/rủi ro.

## 2) Module này làm / không làm
### Có làm
- Định nghĩa interface publisher (`EventPublisher`).
- Cung cấp publisher in-memory phục vụ test/dev.
- Cung cấp publisher Redis phục vụ production.
- Chuẩn hóa event bằng `build_event(...)` trước khi publish stream chính.

### Không làm
- Không quyết định logic nghiệp vụ của bot.
- Không xử lý retry/backoff phức tạp khi Redis lỗi.
- Không thay thế control-plane event delivery lên backend HTTP.
- **Không** nhận lệnh lifecycle miniapp từ stream gateway (`pending_jobs`) — đó là luồng `app/gateway` + file job.

## 3) Các class chính

### `EventPublisher` (Protocol)
Interface thống nhất:
- `publish(event: RunnerEvent) -> None`

Giúp các module khác phụ thuộc vào abstraction thay vì phụ thuộc implementation cụ thể.

---

### `InMemoryEventPublisher`
Publisher đơn giản cho test:
- Lưu event vào `self.events` (list trong memory).
- Không gửi Redis, không gọi network.

Phù hợp cho unit test hoặc dry-run.

---

### `RedisEventPublisher`
Publisher chính cho stream event vận hành:
- Chuyển `RunnerEvent` thành payload (`event.to_payload()`).
- Chuẩn hóa trường qua `build_event(...)` để đúng schema stream.
- Ghi vào Redis stream `event_stream_key` (maxlen 100000).
- Gọi `TelegramErrorNotifier.notify_event(..., source="redis_event_publisher")`.

Ý nghĩa:
- Vừa phát event cho backend pipeline.
- Vừa phát cảnh báo runtime gần real-time cho vận hành.

---

### `SchemaRedisEventPublisher`
Publisher phụ cho stream schema execution:
- Gửi trực tiếp `event.to_payload()` vào `execution_event_stream_key`.
- Không chạy bước render `build_event(...)`.
- Không tích hợp Telegram notifier.

Phù hợp cho luồng cần payload schema gốc để các consumer chuyên biệt xử lý.

## 4) Luồng xử lý điển hình
1. Thành phần runtime tạo `RunnerEvent`.
2. Gọi `publisher.publish(event)`.
3. Publisher serialize JSON payload.
4. Ghi vào Redis stream tương ứng.
5. (Với `RedisEventPublisher`) kiểm tra và gửi alert Telegram nếu event thuộc nhóm rủi ro.

## 5) Điểm cần lưu ý vận hành
- Nếu thiếu thư viện `redis`, event sẽ bị drop và ghi warning log.
- Mỗi lần publish hiện tại tạo Redis client mới rồi đóng ngay.
- Stream có `maxlen=100000`, cần giám sát retention phía consumer/backend.
- Telegram alert phụ thuộc cấu hình `TelegramErrorNotifier` trong env.

## 6) Checklist train nhân viên mới
1. Phân biệt 2 stream:
   - `event_stream_key` (event chuẩn hóa, có thể kèm alert)
   - `execution_event_stream_key` (event schema gốc)
2. Nắm khi nào dùng in-memory publisher (test) và Redis publisher (runtime thật).
3. Biết cảnh báo Telegram nằm ở nhánh `RedisEventPublisher`.
4. Khi mất event, kiểm tra theo thứ tự:
   - redis library có cài chưa
   - `redis_url` đúng chưa
   - key stream có đúng env không
   - consumer backend có đọc stream không

## 7) Tóm tắt 1 câu để onboarding
`runner/event_publisher` là lớp đẩy sự kiện runtime của runner ra Redis stream và (với publisher chính) phát cảnh báo Telegram cho lỗi quan trọng.
