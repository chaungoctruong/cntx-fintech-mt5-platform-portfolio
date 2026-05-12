# runner/app - Nhiệm vụ và luồng vận hành

## 0) Chính sách chung (đọc trước khi train)
- Repo gốc: [`../../AGENTS.md`](../../AGENTS.md) — **lệnh + job verification** vào runner chỉ qua **Redis** (đúng key theo `RunnerEnv`). `RUNNER_TRANSPORT` / `RUNNER_COMMAND_TRANSPORT` chỉ mang tính ghi nhận; giá trị khác `redis_queue` bị bỏ qua (có cảnh báo log).
- Mục lục toàn bộ README trong `runner/`: [`../README.md`](../README.md).
- **HTTP(S)** backend vẫn dùng cho đăng ký, heartbeat, bundle, post event — **không** là kênh hàng đợi lệnh thứ hai song song với Redis.
- **Hai luồng lifecycle khác Redis key** (cần `.env` khớp backend):
  - **Gateway** (`gateway/redis_listener.py`): stream `MT5_COMMAND_STREAM_KEY` (+ stream theo node) → file `pending_jobs/`.
  - **Control plane** (package `runner/control_plane`, chạy trong node service): queue/stream `MT5_RUNNER_COMMAND_QUEUE` → `RunnerCommand` → `RunnerManager` (không đi qua `pending_jobs`).
- Giới hạn SaaS: **tối đa 10 slot MT5 / một node Windows** (`RunnerEnv.max_slots` bị clamp; scale ngang = thêm máy runner).

## 1) Mục tiêu của `runner/app`
`runner/app` là phần lõi runtime của Windows runner MT5, chịu trách nhiệm:
- Nhận nhánh lifecycle từ **gateway** (Redis stream → `pending_jobs`) và điều phối slot/worker tương ứng.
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

### `gateway/redis_listener.py` (điểm vào lệnh lifecycle qua stream)
Nhiệm vụ:
- Lắng nghe Redis stream (global + node-specific consumer group).
- Parse payload lệnh, chuẩn hóa `cmd_type` (`command_normalize.py`).
- Validate dữ liệu đầu vào (profile, target node, command hỗ trợ).
- Ghi job file vào `pending_jobs`.
- ACK có điều kiện: lỗi trước khi có side effect bền → **không ACK** để PEL retry / **XAUTOCLAIM** khi bản tin pending quá idle.
- Log/audit có cờ `from_idle_pending` (bản tin được xử lý lại sau XAUTOCLAIM, khác nghĩa HTTP “claim” cũ).
- Phát event trạng thái ban đầu như `connecting` hoặc `error`.

**Phạm vi lệnh trên stream này:** chỉ lifecycle (`prepare_account`, `start_bot`, `soft_detach`, `stop_bot`, `profile_purge`). Các `cmd_type` khác → log `[CMD_UNSUPPORTED]` và thường vẫn ACK (không ghi `pending_jobs`); **lệnh trade** (`PLACE_ORDER`, …) dùng luồng `RunnerCommand` / control plane.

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
- Ghi nhận ownership an toàn cho `active_jobs/<profile>.json` (đồng bộ PID/token với job đang chạy).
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

### Nhánh A — Lifecycle qua file (`pending_jobs`, điển hình miniapp / stream chuẩn gateway)
1. Backend `XADD` đúng **stream** mà gateway subscribe (`MT5_COMMAND_STREAM_KEY` + stream theo node — xem `RunnerEnv`).
2. `gateway/redis_listener.py` đọc (consumer group + ACK; có vòng **XAUTOCLAIM** cho bản tin pending idle) → chuẩn hóa `cmd_type` → ghi `pending_jobs/*.json`.
3. `orchestrator/job_watcher.py` quét pending: stop / soft_detach / purge / start / prepare → spawn hoặc cleanup qua `ProcessManager`.
4. `worker/bootstrap.py` chạy bot trên slot (đọc `active_jobs`).
5. Event/telemetry: Redis stream event + HTTP backend tùy publisher/control plane.

### Nhánh B — `RunnerCommand` (control plane + `RunnerManager`, không qua bước 2 ở trên)
1. Backend đẩy payload vào **Redis queue/stream** `MT5_RUNNER_COMMAND_QUEUE` (và verification queue riêng).
2. `runner/control_plane/service.py` consume → `RunnerManager.submit_and_wait` → `slot_manager` (START/STOP/PLACE_ORDER/…).

### Lệnh giao dịch (`PLACE_ORDER` / `CLOSE_ORDER`)
- Đi chủ yếu qua **nhánh B** + `slot_manager.route_execution_command` → `mt5_adapter` / file bridge worker — **gateway stream không** enqueue các lệnh này vào `pending_jobs` (nếu gửi nhầm vào stream gateway, bản tin có thể bị ACK nhưng không thực thi trade).

### File Python nằm trực tiếp dưới `app/` (không trong thư mục con ở trên)
| File | Việc ngắn gọn |
|------|----------------|
| `check_connectivity.py` | Kiểm tra môi trường (Redis, route HTTP GET bootstrap/probe read-only). |
| `engine_loader.py` | Catalog bot / discovery phục vụ orchestrator. |
| `runner_live_status.py` | Session desktop / policy slot tương tác. |
| `session_shards.py`, `session_shard_report.py` | Chia nhóm slot / báo cáo shard. |
| `warm_pool_report.py`, `warm_slot_guard.py` | Warm pool và guard cooldown. |
| `recycle_slots.py` | Tiện ích dọn / recycle slot. |
| `mt5_recovery_probe.py` | Probe phục hồi MT5. |
| `interactive_*.py`, `template_verification_worker.py` | Handoff / verification tương tác hoặc template. |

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
- Redis stream idle pending (XAUTOCLAIM): `redis_xautoclaim_enabled`, `redis_xautoclaim_poll_sec`, `redis_xautoclaim_min_idle_ms`, `redis_xautoclaim_batch` — env `MT5_XAUTOCLAIM_*` (legacy `MT5_RECLAIM_*` vẫn đọc được)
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
