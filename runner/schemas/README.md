# runner/schemas - Chuẩn dữ liệu command và event

## 1) Mục tiêu của module
`runner/schemas` định nghĩa schema chuẩn cho dữ liệu trao đổi trong hệ thống runner:
- Command gửi vào runner.
- Event phát ra từ runner.
- Ví dụ payload mẫu để test/integration/onboarding.

Nói ngắn gọn: đây là “hợp đồng dữ liệu” để các thành phần backend, orchestrator, worker và monitoring hiểu nhau thống nhất.

## 2) Các file chính và vai trò

### `commands.py`
Định nghĩa schema lệnh:
- `RuntimeLanguage`: `python`, `cpp`, `adapter`
- `CommandType`:
  - `START_BOT`
  - `STOP_BOT`
  - `UPDATE_BOT_CONFIG`
  - `PLACE_ORDER`
  - `CLOSE_ORDER`
  - `SYNC_STATE`
- `AccountCredentials`: thông tin account MT5.
- `BotPackageSpec`: metadata bot cần chạy.
- `RiskPolicy`: policy guard cơ bản (order/basket rate).
- `RunnerCommand`: object command chuẩn, có validator:
  - `START_BOT` bắt buộc có `bot`.

Ngoài field raw, `RunnerCommand` còn có helper:
- `account_id`, `profile_id`, `login`, `server`
- `account_queue_key()`
- `to_payload()`

---

### `events.py`
Định nghĩa schema sự kiện runtime:
- `EventType`: nhiều loại event vận hành như:
  - heartbeat/state/runtime log
  - bot lifecycle
  - order lifecycle
  - slot cleanup/terminal kill
  - command rejected
- `RunnerEvent`: model event chuẩn với metadata trace/command/account/deployment/slot.
- `to_payload()`:
  - flatten `payload` + field metadata thành một dict gửi stream/backend.

---

### `examples.py`
Chứa dữ liệu mẫu để test/tài liệu:
- Mẫu command cho từng `CommandType`.
- Mẫu event quan trọng (`BOT_STARTED`, `HEARTBEAT`, `ORDER_FILLED`, `ORDER_REJECTED`, ...).
- `contract_examples()` gom toàn bộ example thành 1 object.

Phù hợp để:
- test contract nhanh
- mock payload trong integration test
- train nhân viên mới đọc luồng dữ liệu thực tế.

---

### `__init__.py`
Export API schema công khai để import thống nhất giữa các module.

## 3) Quy tắc thực tế cần nắm
- Mọi **`RunnerCommand`** / **`RunnerEvent`** đi qua control plane + `RunnerManager` nên bám theo schema này.
- **Lệnh lifecycle miniapp** (start/stop trên stream gateway) là JSON trong `pending_jobs` — **không** bắt buộc là instance `RunnerCommand`; khi train, phân biệt rõ hai hình dạng payload (xem `app/README.md` §0 và §4).
- Dữ liệu trace (`trace_id`, `command_id`) cần giữ xuyên suốt để debug end-to-end.
- `START_BOT` bắt buộc có `BotPackageSpec`; thiếu sẽ fail validation sớm.
- `to_payload()` là dạng serialize chuẩn để phát ra stream/backend.

## 4) Luồng dữ liệu điển hình
1. Backend tạo `RunnerCommand` đúng `CommandType`.
2. Runner validate schema.
3. Runner xử lý lệnh.
4. Runner phát `RunnerEvent` theo trạng thái thực thi.
5. Event được serialize bằng `to_payload()` và gửi đi.

## 5) Checklist train nhân viên mới
1. Thuộc các enum chính:
   - `CommandType`
   - `EventType`
   - `RuntimeLanguage`
2. Hiểu 2 model lõi:
   - `RunnerCommand`
   - `RunnerEvent`
3. Biết dùng `examples.py` để dựng payload test nhanh.
4. Khi thêm command/event mới, phải:
   - thêm enum tương ứng
   - cập nhật model field nếu cần
   - cập nhật sample trong `examples.py`.

## 6) Tóm tắt 1 câu để onboarding
`runner/schemas` là lớp hợp đồng dữ liệu chuẩn hóa command và event, giúp toàn hệ thống runner giao tiếp nhất quán và dễ kiểm thử.
