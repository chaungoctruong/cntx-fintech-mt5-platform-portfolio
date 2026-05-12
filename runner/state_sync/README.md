# runner/state_sync - Đồng bộ trạng thái runtime theo chu kỳ

Luồng này chạy **sau** khi slot đã active và adapter MT5 đã attach — không liên quan trực tiếp tới hàng đợi lệnh Redis đầu vào (xem [`../../AGENTS.md`](../../AGENTS.md)).

## 1) Nhiệm vụ chính
`runner/state_sync` chịu trách nhiệm đồng bộ trạng thái MT5 runtime từ adapter và phát event quan sát ra hệ thống.

Cụ thể module này:
- Theo dõi danh sách slot đang chạy (`watch_slot` / `unwatch_slot`).
- Poll trạng thái định kỳ qua `adapter.sync_state(...)`.
- Phát event `POSITION_UPDATED` khi snapshot thay đổi (hoặc khi force sync).
- Phát `HEARTBEAT` đều đặn cho từng slot đang watch.
- Phát event execution liên quan lệnh gần nhất (như `ORDER_FILLED` / `ORDER_REJECTED`) từ `last_execution`.

Nói ngắn gọn: đây là “nhịp tim + state feed” của slot runtime.

## 2) File và vai trò

### `service.py`
Chứa lớp `StateSyncService` - service nền chạy bằng thread:
- Giữ registry session theo `slot_id`.
- Lưu hash snapshot gần nhất để chống phát trùng `POSITION_UPDATED`.
- Lưu `last_execution_seq` để chống phát trùng execution event.
- Cung cấp:
  - `watch_slot(session)`
  - `unwatch_slot(slot_id)`
  - `sync_once(..., force=False)` cho luồng sync chủ động
  - `start()` / `stop()` cho vòng poll nền.

### `__init__.py`
Export `StateSyncService`.

## 3) Luồng hoạt động chuẩn
1. Khi slot active, `SlotManager` gọi `watch_slot(MT5SlotSession)`.
2. Thread nền của `StateSyncService` chạy mỗi `poll_sec`.
3. Mỗi vòng:
   - gọi `adapter.sync_state(session)`
   - phân tích `last_execution` để phát event execution nếu có seq mới
   - phát `POSITION_UPDATED` nếu snapshot thay đổi
   - luôn phát `HEARTBEAT` để thể hiện slot còn sống.
4. Khi slot dừng/cleanup, gọi `unwatch_slot` để gỡ theo dõi.

## 4) Quy tắc chống trùng event
- **Snapshot dedupe:** dùng `json.dumps(..., sort_keys=True)` trên payload state đã lược bớt một số field biến động (`last_execution`, `updated_at`) để so hash.
- **Execution dedupe:** dựa vào `execution_seq`; seq trùng sẽ không phát lại event execution.
- **Force sync:** `sync_once(..., force=True)` sẽ phát `POSITION_UPDATED` ngay cả khi hash không đổi.

## 5) Event được phát
- `POSITION_UPDATED`
  - Phản ánh snapshot vị thế/order/account hiện tại.
  - Có thêm `runtime_generation`, `runtime_owner_token_present`.
- `HEARTBEAT`
  - Trạng thái sống của slot (`state_sync=ok`, `worker_pid`, `terminal_running`, ...).
- `ORDER_FILLED` / `ORDER_REJECTED` (khi `last_execution.event_type` tương ứng).
- `RUNTIME_LOG`
  - Ghi log chi tiết execution gần nhất để truy vết.

## 6) Lưu ý vận hành
- `poll_sec` có chặn tối thiểu 1 giây để tránh poll quá dày.
- `stop()` dùng event + join thread, giúp shutdown gọn.
- `unwatch_slot` đồng thời xóa cache hash/seq để phiên sau không bị “kế thừa” dữ liệu cũ.
- Session truyền vào cần đúng `slot_id`, `account_id`, `deployment_id`, `runtime_generation` để event có ngữ cảnh chính xác.

## 7) Checklist onboard nhân viên mới
1. Đọc `sync_once` và `_publish_snapshot` để hiểu event flow chính.
2. Đọc `_publish_execution_events` để hiểu cách map `last_execution` sang event domain.
3. Nắm rõ khác biệt:
   - `POSITION_UPDATED` (state thay đổi)
   - `HEARTBEAT` (nhịp sống định kỳ)
4. Kiểm tra tác động của `force=True` trong các luồng command `SYNC_STATE`.
5. Thực hành:
   - watch 1 slot
   - tạo thay đổi position/order
   - kiểm tra chuỗi event phát ra và hành vi dedupe.

## 8) Tóm tắt 1 câu cho training
`runner/state_sync` là dịch vụ nền lấy snapshot từ MT5 adapter và phát feed trạng thái/heartbeat có chống trùng để hệ thống luôn thấy đúng tình trạng runtime theo thời gian thực.
