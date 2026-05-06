# runner/app - Nhiệm vụ và luồng vận hành

## 1) Mục tiêu của `runner/app`
`runner/app` là phần lõi runtime của Windows runner MT5, chịu trách nhiệm:
- Nhận lệnh từ backend qua Redis.
- Chuẩn hóa lệnh và ghi vào hàng đợi nội bộ (`pending_jobs`).
- Điều phối slot (cold/warm/attached terminal) để chạy bot.
- Khởi tạo worker thực thi bot trên từng slot.
- Theo dõi vòng đời tiến trình, tự dọn dữ liệu rác, tự phục hồi một số trạng thái lỗi.
- Đồng bộ telemetry/event về Redis/backend để hệ thống trung tâm theo dõi.

Nói ngắn gọn: đây là “bộ não vận hành” của node runner trên VPS Windows.

## 2) Phạm vi module này làm / không làm
### Có làm
- Điều phối thực thi bot theo profile/deployment.
- Quản lý vòng đời MT5 terminal theo slot.
- Quản lý worker process và file trạng thái (`pending_jobs`, `active_jobs`, các sidecar).
- Gửi heartbeat node để backend biết node còn khả dụng.
- Áp dụng guard chống chạy trùng account/session.

### Không làm
- Không phải UI/API public cho người dùng cuối.
- Không thay backend business logic.
- Không lưu secret plaintext dài hạn trong storage vận hành.

## 3) Các thành phần chính

### `gateway/redis_listener.py` (điểm vào lệnh)
Nhiệm vụ:
- Lắng nghe Redis stream (global + node-specific consumer group).
- Parse payload lệnh, chuẩn hóa `cmd_type`.
- Validate dữ liệu đầu vào (profile, target node, command hỗ trợ).
- Ghi job file vào `pending_jobs`.
- ACK/NACK thông minh: lỗi parse thì ACK bỏ; lỗi ghi file thì không ACK để retry.
- Phát event trạng thái ban đầu như `connecting` hoặc `error`.

Lệnh chính được xử lý:
- `prepare_account`
- `start_bot`
- `soft_detach`
- `stop_bot`
- `profile_purge`

---

### `orchestrator/job_watcher.py` (bộ điều phối trung tâm)
Nhiệm vụ:
- Poll `pending_jobs`, phân luồng theo loại lệnh.
- Xử lý start/stop/soft-detach/profile-purge.
- Gán slot theo chiến lược:
  - warm slot
  - attached terminal
  - cold slot
- Spawn worker qua `ProcessManager`.
- Duy trì warm pool và cooldown slot.
- Chạy heartbeat node lên backend (`/api/nodes/report`).
- Chạy self-heal:
  - dọn `active_jobs` mồ côi
  - dọn sidecar cũ (ack/signal/tmp/warm registry stale)
- Guard chống duplicate account runtime.

Đây là tiến trình “điều phối sống” của runner.

---

### `worker/bootstrap.py` (entrypoint worker theo profile/slot)
Nhiệm vụ:
- Khởi động worker ở 2 chế độ:
  - `--warm <slot_id>`: warm loop
  - `<slot_id> <profile_id>`: chạy bot theo active job
- Đọc và validate job snapshot.
- Claim ownership an toàn cho `active_jobs/<profile>.json`.
- Gắn logger theo slot/profile.
- Lấy slot terminal lock (`slot_terminal_ipc_lock`) để tránh đụng MT5 cùng slot.
- Gọi `run_bot(...)` trong `worker.bot_runner`.
- Cleanup chắc chắn khi thoát:
  - release ownership
  - release lock
  - cleanup logger/handler.

Worker này là tiến trình trực tiếp thực thi vòng đời bot.

---

### `worker/runtime_provisioning_worker.py` (chuẩn bị slot IPC_READY)
Nhiệm vụ:
- Provision slot thành trạng thái sẵn sàng MT5 IPC.
- Chạy healthcheck IPC với số lần thử giới hạn.
- Đánh dấu slot state (`IPC_READY`, `DEGRADED`, `REJECTED`) trong registry.
- Ghi `slot_manifest.json` để phản ánh trạng thái provisioning.

Mục tiêu: tách bước “chuẩn bị runtime” khỏi luồng START_BOT để giảm side effect.

---

### `worker/resident_slot_worker.py` (worker thường trú theo slot)
Nhiệm vụ:
- Giữ ownership thường trú cho 1 slot.
- Duy trì healthcheck định kỳ cho slot terminal.
- Giữ slot ở trạng thái ready/warm hợp lệ để orchestrator có thể dùng.
- Cập nhật state store + manifest theo trạng thái mới nhất.

Nguyên tắc vận hành thể hiện rõ trong file:
`1 account -> 1 slot -> 1 terminal64.exe -> 1 resident worker`.

---

### `worker/slot_adapter_worker.py` (adapter execution theo slot)
Nhiệm vụ:
- Đọc request bridge theo slot (PLACE/MODIFY/CLOSE/SYNC_STATE).
- Trả response file cho từng request.
- Đồng bộ snapshot trạng thái giao dịch theo slot.
- Chạy được cả mode `auto` (thật) và `mock`.
- Có guard session/terminal/credential-state trước khi gọi MT5 thật.

Đây là lớp “adapter lệnh execution” tách biệt khỏi orchestrator chính.

## 4) Luồng tổng thể từ lệnh đến thực thi
1. Backend ghi lệnh vào Redis stream.
2. `gateway/redis_listener.py` đọc -> chuẩn hóa -> ghi `pending_jobs/*.json`.
3. `orchestrator/job_watcher.py` quét pending:
   - stop/detach/purge: xử lý cleanup tương ứng.
   - start/prepare: chọn slot phù hợp và spawn/attach worker.
4. `worker/bootstrap.py` chạy process bot trên slot.
5. Worker + orchestrator phát event/telemetry lên stream event.
6. Alerts/monitoring ở tầng trên nhận event để cảnh báo vận hành.

## 5) Dữ liệu vận hành quan trọng trong `storage`
Trong thực tế `runner/app` dùng mạnh các thư mục:
- `pending_jobs`: hàng đợi lệnh chờ xử lý.
- `active_jobs`: trạng thái job đang chạy.
- `warm_registry`: thông tin warm slot.
- `detach_signals` / `detach_ack`: handshake soft detach.
- `prepared_inbox`, `warm_inbox`: inbox theo cơ chế warm/prepare.
- `slot_registry` và manifest slot: trạng thái sức khỏe runtime.

## 6) Guard và chính sách an toàn vận hành
- Chống chạy trùng account bằng account guard.
- Chỉ nhận lệnh đúng `target_node` (nếu có ràng buộc).
- Lock terminal theo slot để tránh đụng process MT5.
- Spawn grace + self-heal để tránh xóa nhầm active job vừa spawn.
- Dedupe/cooldown warm slot để tránh loop lỗi liên tục.
- Cleanup sidecar theo TTL để storage không phình do file stale.

## 7) Các biến cấu hình có tác động lớn
Một số biến thường ảnh hưởng trực tiếp hành vi:
- Warm/cold behavior: `warm_pool_size`, `force_cold_start`, `disable_warm_standby`
- Stop behavior: `stop_bot_use_soft_detach`, `kill_terminal_on_stop`
- Slot policy: `max_slots`, `disabled_slot_ids` (và các biến disabled tương đương)
- Reclaim Redis: `redis_reclaim_enabled`, `redis_reclaim_poll_sec`, `redis_reclaim_min_idle_ms`
- Heartbeat: `heartbeat_sec`, `backend_url`, `backend_api_key`
- Lock/timeout: `slot_terminal_lock_timeout_sec`, `slot_terminal_lock_stale_sec`

Lưu ý: thay đổi các biến này có thể làm thay đổi toàn bộ chiến lược điều phối.

## 8) Checklist train nhân viên mới (gợi ý SOP)
1. Hiểu 3 vai trò: `gateway` -> `orchestrator` -> `worker`.
2. Nắm thư mục trạng thái: `pending_jobs` và `active_jobs`.
3. Biết khi nào start dùng warm/cold/attached terminal.
4. Biết quy trình stop:
   - soft detach (ưu tiên)
   - hard stop (khi cần cưỡng bức)
5. Biết đọc log theo thành phần:
   - gateway log
   - orchestrator log
   - slot/worker log
6. Khi lỗi kéo dài:
   - kiểm tra duplicate account
   - kiểm tra heartbeat backend
   - kiểm tra slot terminal lock và trạng thái MT5.

## 9) Tóm tắt nhiệm vụ để onboarding nhanh
Nếu cần mô tả 1 câu cho nhân viên mới:

`runner/app` là hệ điều hành thu nhỏ của node MT5 runner: nhận lệnh, điều phối slot, chạy worker, theo dõi sức khỏe runtime và giữ hệ thống ổn định khi có lỗi.
