# runner/mt5_adapter - Nhiệm vụ và kiến trúc adapter MT5

## 1) Mục tiêu của module
`runner/mt5_adapter` là lớp adapter thực thi lệnh giao dịch theo slot, giúp tách:
- Lớp điều phối runtime (orchestrator/control-plane)
- Khỏi lớp giao tiếp thực tế với worker MT5 theo từng slot.

Nhiệm vụ chính:
- Chuẩn hóa interface thao tác execution theo slot.
- Tạo/attach session runtime cho slot.
- Đồng bộ trạng thái positions/orders.
- Thực thi lệnh `PLACE_ORDER`, `CLOSE_ORDER` qua bridge tới worker.

## 2) Module này làm / không làm
### Có làm
- Định nghĩa protocol chung cho execution adapter.
- Cung cấp adapter thật kiểu worker-managed qua file bridge.
- Cung cấp adapter mock cho test.

### Không làm
- Không trực tiếp điều phối lifecycle slot toàn cục.
- Không tự sinh chiến lược giao dịch.
- Không thay thế control-plane verification.

## 3) Các file chính và vai trò

### `base.py`
Định nghĩa contract lõi:
- `MT5OrderResult`: kết quả thao tác lệnh (accepted/reason/payload).
- `MT5SlotSession`: snapshot session của slot đang attach (slot, terminal, worker, account/deployment, owner token, runtime generation...).
- `SlotExecutionAdapter` (Protocol): interface chuẩn gồm:
  - `resolve_terminal_path`
  - `start_or_attach`
  - `sync_state`
  - `place_order`
  - `close_order`

Ý nghĩa: toàn hệ thống gọi adapter qua interface thống nhất, không phụ thuộc implementation cụ thể.

---

### `file_bridge.py`
Chứa `FileBridgeClient` giao tiếp với worker qua file request/response:
- Ghi request JSON vào thư mục bridge theo `slot_id`.
- Worker đọc qua helper `runner.app.shared.execution_bridge_files` (đổi tên `.json` → `.processing` khi bắt đầu xử lý, tránh xử lý trùng).
- Poll file response theo `request_id` đến khi timeout.
- Gắn metadata runtime ownership:
  - `runtime_owner_token`
  - `runtime_generation`
- Trả `BridgeResponse` chuẩn hóa.

Ý nghĩa: bridge đơn giản, tách process an toàn, dễ debug theo file artifact.

---

### `worker_managed.py`
Chứa 2 adapter:

#### `WorkerManagedMT5Adapter` (adapter thực)
- Resolve terminal path theo slot.
- `start_or_attach(...)`:
  - theo dõi `active_jobs/<profile>.json`
  - chỉ attach khi `runtime_state == running`
  - bắt lỗi nếu state fatal hoặc timeout.
- `sync_state(...)`:
  - gọi bridge command `SYNC_STATE`
  - nếu bridge lỗi thì fallback snapshot từ file persisted.
- `place/close_order(...)`:
  - gửi command tương ứng qua bridge
  - trả `MT5OrderResult`.

#### `MockExecutionAdapter` (adapter test)
- Không dùng MT5 thật.
- Trả session/snapshot giả lập.
- Luôn trả lệnh thành công để phục vụ unit/integration test.

---

### `__init__.py`
Export API công khai:
- `MT5OrderResult`, `MT5SlotSession`, `SlotExecutionAdapter`
- `WorkerManagedMT5Adapter`, `MockExecutionAdapter`

## 4) Luồng execution điển hình
1. Thành phần điều phối chọn slot và có `SlotRuntimeRecord`.
2. Gọi `adapter.start_or_attach(record, timeout_sec)` để lấy `MT5SlotSession`.
3. Gọi `adapter.sync_state(session)` để lấy trạng thái hiện tại.
4. Khi cần giao dịch:
   - `place_order(...)`
   - `close_order(...)`
5. Adapter gửi request qua file bridge tới worker slot và nhận phản hồi.

## 5) Điểm cần lưu ý vận hành
- Session attach phụ thuộc `active_jobs` và `runtime_state`; nếu worker chưa lên `running` sẽ timeout.
- Bridge timeout là lỗi thường gặp khi worker treo/chết hoặc inbox/outbox file lỗi.
- `runtime_owner_token` và `runtime_generation` giúp giảm nguy cơ gửi lệnh nhầm runtime cũ.
- `sync_state` có fallback snapshot để hệ thống không “mù hoàn toàn” khi bridge tạm lỗi.

## 6) Checklist train nhân viên mới
1. Thuộc 2 lớp chính:
   - `WorkerManagedMT5Adapter` (production)
   - `MockExecutionAdapter` (test)
2. Hiểu bridge file là giao tiếp liên tiến trình theo slot.
3. Khi lỗi execution, kiểm tra theo thứ tự:
   - `active_jobs` có đúng slot/profile không
   - `runtime_state` đã `running` chưa
   - request/response file bridge có sinh ra không
   - worker slot còn sống không
4. Nắm rằng adapter chỉ là “cầu nối execution”, không phải nơi quyết định business logic.

## 7) Tóm tắt 1 câu để onboarding
`runner/mt5_adapter` là lớp cầu nối chuẩn hóa giữa runtime điều phối và worker MT5 theo slot, đảm bảo thao tác execution đi qua một interface thống nhất, dễ kiểm soát và dễ test.
