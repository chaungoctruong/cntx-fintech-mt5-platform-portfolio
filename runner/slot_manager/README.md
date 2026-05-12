# runner/slot_manager - Quản lý vòng đời slot runtime

## 1) Nhiệm vụ chính
`runner/slot_manager` là trung tâm quản lý trạng thái và vòng đời của từng slot MT5 trên node runner.

Module này chịu trách nhiệm:
- Theo dõi và persist trạng thái slot (`EMPTY`, `READY`, `ACTIVE`, `DEGRADED`, `BROKEN`, ...).
- Chọn slot phù hợp khi nhận `START_BOT`.
- Điều phối `START_BOT` / `STOP_BOT` / `UPDATE_BOT_CONFIG`.
- Chuyển tiếp lệnh execution (`PLACE_ORDER`, `CLOSE_ORDER`, `SYNC_STATE`) tới adapter.
- Đối soát định kỳ để phát hiện tiến trình lỗi và degrade/break slot.
- Tự động rebuild slot hỏng và auto-recovery MT5 khi đủ điều kiện.

Nói ngắn gọn: đây là “bộ não trạng thái slot” của runner.

**Giới hạn node:** cấu hình `max_slots` bị **clamp tối đa 10** slot MT5 / một máy Windows (SaaS); muốn nhiều MT5 song song → thêm node runner.

## 2) File chính và vai trò

### `manager.py`
Lớp `SlotManager` chứa toàn bộ điều phối cho slot:
- Quản lý danh sách `SlotRuntimeRecord` trong memory + đồng bộ với state store.
- Dùng `SlotStateMachine` để chuyển trạng thái có kiểm soát.
- Đăng sự kiện trạng thái (`SLOT_STATE_CHANGED`, `SLOT_DEGRADED`, `SLOT_BROKEN`) và nhật ký runtime.
- Tạo/duy trì `LocalRiskGuard` theo từng slot cho execution command.
- Tích hợp:
  - `RuntimeLauncher` (launch/stop/update runtime)
  - `StateSyncService` (sync state/position)
  - `MT5TerminalLivenessWatchdog` (đánh giá tình trạng MT5)
  - `MT5RecoveryCoordinator` (lập kế hoạch/phục hồi MT5).

Các API vận hành quan trọng:
- `start_bot(command)`
- `stop_bot(command, keep_sticky=True)`
- `update_bot_config(command)`
- `route_execution_command(command, request)`
- `reconcile_slots()`
- `rebuild_broken_slots()`
- `recover_mt5_failures()`
- `resume_pending_starts()`
- `resume_pending_recoveries()`
- `can_run_verification(slot_id, account_id)`

---

### `state_store.py`
Lớp `SlotStateStore` lưu/đọc trạng thái slot trên file JSON:
- Lưu theo file `slot_xx.json`.
- Ghi an toàn bằng file tạm + `replace` (giảm rủi ro file hỏng khi ghi dở).
- Tự bootstrap record mặc định nếu slot chưa có dữ liệu.
- Hỗ trợ load từng slot, load toàn bộ, và iterate record.

Đây là nguồn dữ liệu bền vững để khôi phục trạng thái slot qua lần restart.

---

### `__init__.py`
Export lazy `SlotManager` và `SlotStateStore` để import thống nhất.

## 3) Luồng start bot (cốt lõi)
1. `start_bot` kiểm tra `CommandType`, bot bị disable hay không, profile runner có đủ năng lực không.
2. Kiểm tra account đã active chưa (idempotent replay nếu cùng deployment).
3. Áp dụng quyết định scale VPS (`allow_start_on_this_runner`).
4. Chọn slot theo ưu tiên:
   - sticky slot đúng account (và khớp credential nếu có),
   - slot neutral chưa sticky,
   - slot reusable.
5. Gắn binding + chuyển slot sang `PREPARING`.
6. Gọi `RuntimeLauncher.launch_start(...)`.
7. Nếu launch thành công:
   - phát `BOT_WORKER_STARTED`,
   - active slot và watch state sync.
8. Nếu lỗi:
   - phát `BOT_START_FAILED` (runtime log),
   - cleanup runtime snapshot/job,
   - đưa slot về trạng thái an toàn (`READY`/`REBUILDING` tùy ngữ cảnh).

## 4) Luồng stop/update/execute
- **`stop_bot`**
  - Tìm active slot theo account/deployment (có fallback active job).
  - Chuyển `STOPPING`, phát `BOT_STOP_REQUESTED`.
  - Gọi launcher stop và unwatch state sync.
  - Chuyển về `WARM_IDLE` / `IPC_READY` / `READY` tùy cấu hình + metadata.
  - Phát `BOT_STOPPED`.
  - Có nhánh idempotent cleanup nếu account không còn active.

- **`update_bot_config`**
  - Chỉ cho slot active/warm-bound hợp lệ.
  - Hot-update runtime config không cần stop worker/MT5.
  - Ghi metadata cập nhật và phát `RUNTIME_LOG` (`BOT_CONFIG_UPDATED`).

- **`route_execution_command`**
  - Chỉ nhận khi slot `ACTIVE`.
  - Chạy `LocalRiskGuard` trước khi gửi lệnh.
  - Bổ sung `trace_id`, `command_id`, `runtime_owner_token`, `runtime_generation` vào request.
  - Chuyển tiếp sang adapter (`place/close/sync`) và phát sự kiện kết quả.

## 5) Reconcile và tự chữa lỗi
- **`reconcile_slots()`**
  - Kiểm tra worker/adapter/terminal theo slot.
  - Đánh dấu `DEGRADED` khi lỗi mới phát sinh.
  - Nếu đã degraded mà lỗi kéo dài -> chuyển `BROKEN`.

- **`rebuild_broken_slots()`**
  - Tự rebuild slot `BROKEN` (trừ một số trường hợp MT5 cần recovery riêng).
  - Cleanup runtime + clear binding.
  - Chuyển `REBUILDING` -> `READY`.

- **`recover_mt5_failures()`**
  - Dựa trên liveness report để quyết định có recycle/recover.
  - Quản lý ngân sách thử lại, thời gian nguội, siêu dữ liệu lỗi.
  - Có thể phục hồi về `ACTIVE` nếu MT5/worker/adapter ổn định lại.
  - Khi quá ngân sách recovery sẽ đưa slot về `BROKEN`.

## 6) Cơ chế an toàn quan trọng
- Chuyển trạng thái đi qua `SlotStateMachine` để tránh nhảy trạng thái sai.
- Persist state thường xuyên vào file store để chống mất trạng thái khi khởi động lại tiến trình.
- Gate verification (`can_run_verification`) chặn slot busy/unhealthy/đang cooldown.
- Sticky account chỉ là affinity lịch sử, không được chặn vô lý slot sạch cho account mới.
- Risk guard per-slot chống lệnh trade nguy hiểm/lặp lại.
- Event/runtime log đầy đủ để truy vết nguyên nhân fail/start/stop/recovery.

## 7) Checklist onboard nhân viên mới
1. Đọc `SlotState`/`SlotStateMachine` trong `runner/models` trước.
2. Đọc `start_bot`, `stop_bot`, `route_execution_command` để nắm flow chính.
3. Đọc `reconcile_slots`, `rebuild_broken_slots`, `recover_mt5_failures` để hiểu self-healing.
4. Đọc `state_store.py` để hiểu cơ chế persist và khởi tạo slot mặc định.
5. Kiểm tra metadata quan trọng trong record:
   - `ipc_ready`, `resident_worker_*`
   - `runtime_generation`, `runtime_owner_token_present`
   - `mt5_recovery_*`
   - `verification_*`
6. Thực hành: gửi chuỗi START -> PLACE_ORDER -> STOP và đối chiếu event/state theo từng bước.

## 8) Tóm tắt 1 câu cho training
`runner/slot_manager` là lớp điều phối trạng thái slot đầu-cuối: chọn slot, chạy/dừng bot, route execution, và tự chữa lỗi để node runner giữ được tính ổn định production.
