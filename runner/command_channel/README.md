# runner/command_channel - Nhiệm vụ và cách hoạt động

## 1) Mục tiêu của module
`runner/command_channel` là lớp nhận lệnh nội bộ cho runner, giúp:
- Nhận command từ HTTP hoặc TCP bridge.
- Xác thực command theo schema thống nhất (`RunnerCommand`).
- Đưa command vào kênh xử lý (sink/queue) an toàn.
- Đảm bảo thứ tự xử lý theo tài khoản khi cần.

Nói ngắn gọn: đây là “cổng vào command” **nội bộ** (localhost / tooling trên cùng máy) giữa bên gửi lệnh và bộ xử lý thực thi. Lệnh từ Linux vào runner theo đường chính do **`RunnerControlPlaneService` đọc Redis** (xem [`../../AGENTS.md`](../../AGENTS.md)); module này **không** thay thế hàng đợi Redis đó.

## 2) Module này làm gì / không làm gì
### Có làm
- Mở API nhận lệnh qua HTTP (`/commands`).
- Mở endpoint chỉ số đơn giản (`/metrics`, `/ops/metrics`).
- Hỗ trợ cầu nối TCP nhẹ để chuyển command giữa tiến trình.
- Cung cấp queue theo account để serialize lệnh theo từng tài khoản.

### Không làm
- Không quyết định logic nghiệp vụ giao dịch.
- Không trực tiếp khởi chạy tiến trình bot hoặc điều phối slot.
- Không thay thế orchestrator/gateway chính của hệ thống.

## 3) Các file chính và vai trò

### `listener_api.py`
Cung cấp `CommandListenerAPI` (HTTP lắng nghe) với các hành vi:
- `POST /commands`:
  - Phân tích cú pháp JSON body.
  - Xác thực bằng `RunnerCommand.model_validate(...)`.
  - Chuyển tiếp command qua:
    - `bridge_client.submit(...)` nếu cấu hình TCP bridge client.
    - Hoặc `sink(command)` nếu cấu hình callback trực tiếp.
  - Trả `202` nếu nhận thành công, `400` nếu lỗi.
- `GET /metrics` và `GET /ops/metrics`:
  - Trả payload từ `metrics_provider`.
  - Có cache TTL để tránh load nặng liên tục (`RUNNER_METRICS_CACHE_TTL_SEC`).

Phù hợp khi cần endpoint HTTP gọn để hệ thống khác bắn lệnh.

---

### `message_bridge.py`
Chứa cặp bridge TCP:
- `TCPMessageBridgeServer`:
  - Mở server TCP.
  - Nhận từng dòng JSON (newline-delimited).
  - Xác thực thành `RunnerCommand`.
  - Đẩy vào `sink`.
  - Trả JSON response `{ok, command_id|error}`.
- `TCPMessageBridgeClient`:
  - Kết nối TCP tới bridge server.
  - Gửi command đã chuẩn hóa (`to_payload()`).
  - Nhận response JSON đồng bộ.

Phù hợp khi cần bridge nội bộ nhanh, ít overhead hơn HTTP stack đầy đủ.

---

### `local_queue.py`
Chứa `AccountCommandQueue` để điều phối command theo tài khoản:
- Mục tiêu chính: **serialize lệnh theo account**, nhưng vẫn cho phép song song giữa các account khác nhau.
- Cách hoạt động:
  - `put(...)`: thêm command vào bucket theo `account_queue_key`.
  - `get(...)`: lấy command tiếp theo theo account đã sẵn sàng.
  - Trả về `CommandLease` với `ack()`.
  - Chỉ khi `ack()` thì queue mới cho lệnh kế tiếp cùng account chạy.

Ý nghĩa vận hành:
- Tránh race condition khi nhiều lệnh cùng account đến gần nhau.
- Vẫn giữ throughput tốt vì account khác vẫn chạy song song.

---

### `__init__.py`
Export public API của package:
- `AccountCommandQueue`
- `CommandListenerAPI`
- `TCPMessageBridgeClient`
- `TCPMessageBridgeServer`

## 4) Luồng xử lý command điển hình
1. Nguồn gửi gọi HTTP `POST /commands` hoặc gửi TCP bridge.
2. Module phân tích + xác thực payload thành `RunnerCommand`.
3. Command được đẩy vào sink (hoặc queue theo account).
4. Hệ xử lý phía sau nhận command đã chuẩn hóa để thực thi.

## 5) Chuẩn an toàn và ổn định
- Xác thực schema sớm để chặn payload lỗi từ đầu vào.
- Tách rõ lớp nhận lệnh (`command_channel`) và lớp thực thi (orchestrator/worker).
- Queue theo account giúp tránh ghi đè trạng thái do xử lý đồng thời cùng tài khoản.
- Endpoint chỉ số có bộ nhớ đệm TTL giảm tải khi hệ giám sát gọi liên tục.

## 6) Checklist train nhân viên mới
1. Hiểu 2 đường vào command: HTTP API và TCP bridge.
2. Biết mọi command đều phải qua `RunnerCommand` validation.
3. Nắm nguyên tắc queue:
   - Cùng account: tuần tự.
   - Khác account: có thể song song.
4. Biết `ack()` trong `CommandLease` là bắt buộc để mở khóa lệnh kế tiếp của account đó.
5. Biết endpoint chỉ số có bộ nhớ đệm, nên số liệu có thể trễ vài giây theo TTL.

## 7) Tóm tắt 1 câu để onboarding
`runner/command_channel` là lớp tiếp nhận và chuẩn hóa command cho runner, bảo đảm đầu vào hợp lệ và kiểm soát thứ tự xử lý theo từng tài khoản.
