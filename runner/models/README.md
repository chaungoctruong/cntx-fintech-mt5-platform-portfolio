# runner/models - Nhiệm vụ và chuẩn dữ liệu lõi

Xem chính sách lệnh tổng thể: [`../../AGENTS.md`](../../AGENTS.md) (Redis-only cho intake lệnh; HTTP là API phụ trợ).

## 1) Mục tiêu của module
`runner/models` chứa các model lõi cho runtime slot của runner:
- Chuẩn hóa trạng thái slot và vòng đời slot.
- Chuẩn hóa binding giữa slot và account/deployment.
- Chuẩn hóa quy ước tên slot giữa storage nội bộ và contract với backend.
- Định nghĩa policy tài nguyên theo profile runner (light/normal/heavy).

Nói ngắn gọn: đây là lớp “domain model” để mọi thành phần khác nói cùng một ngôn ngữ trạng thái.

## 2) File nào làm gì

### `slot_runtime.py`
Là file quan trọng nhất, định nghĩa:
- `RunnerProfileClass`: `light`, `normal`, `heavy`.
- `SlotState`: toàn bộ state lifecycle của slot (EMPTY, READY, ACTIVE, DEGRADED, BROKEN, ...).
- `SlotFailureCategory`: phân loại lỗi (MT5, credential, process, ...).
- `SlotBinding`: dữ liệu gắn account/deployment/bot vào slot.
- `SlotRuntimeRecord`: bản ghi runtime đầy đủ của một slot.
- `SlotStateMachine`: luật chuyển trạng thái hợp lệ + persist/emit hook.
- `runner_profile_supports(...)`: kiểm tra compatibility bot profile và runner profile.

---

### `slot_contract.py`
Chứa quy ước mapping và dữ liệu contract cho control-plane:
- `slot_storage_id(...)`: chuẩn hóa id theo dạng storage (ví dụ `slot_01`).
- `slot_contract_id(...)`: chuẩn hóa id theo dạng contract/backend (ví dụ `slot-01`).
- `slot_control_plane_state(...)`: gom nhiều state runtime thành nhóm trạng thái control-plane (`ready`, `allocated`, `degraded`, `broken`).
- `slot_inventory_entry(...)`: dựng payload inventory đầy đủ cho từng slot (start eligibility, IPC, resident worker, verification, recovery MT5...).
- `summarize_mt5_recovery(...)`: tổng hợp tình trạng recovery MT5 toàn node.

---

### `resource_policy.py`
Định nghĩa policy tài nguyên runner theo profile:
- `RunnerResourcePolicy`: dataclass policy.
- `DEFAULT_RESOURCE_POLICIES`: bộ mặc định cho light/normal/heavy.
- `resolve_runner_resource_policy(...)`: resolve policy hiệu lực theo `runner_profile` và `max_slots`.

---

### `__init__.py`
Export các model công khai để module khác import thống nhất.

## 3) Ý nghĩa vận hành thực tế
`runner/models` là “single source of truth” cho state slot.
Khi gateway/orchestrator/control_plane/registration báo tình trạng slot, tất cả đều dựa vào các model này để:
- Tránh lệch nghĩa giữa các service.
- Tránh bug do đổi tên state hoặc mapping không đồng bộ.
- Bảo đảm payload gửi backend nhất quán theo contract.

## 4) Các điểm quan trọng cần nắm khi train nhân viên

### State runtime vs state control-plane
- Runtime state trong `SlotState` rất chi tiết (ví dụ `IPC_CHECKING`, `RESIDENT_STARTING`, `VERIFYING`...).
- Control-plane state chỉ là nhóm tổng quát (`ready`, `allocated`, `degraded`, `broken`) để backend/scheduler quyết định nhanh.

### Start eligibility không chỉ dựa vào “slot rảnh”
Trong `slot_contract.py`, slot được xem là có thể nhận account mới còn phụ thuộc:
- `ipc_ready`
- resident worker còn sống/fresh heartbeat
- verification cooldown
- binding hiện tại
- chính sách clean start

=> Nhìn “READY” chưa đủ, phải nhìn thêm `start_eligible` và `start_block_reason`.

### Quy ước ID slot
- Nội bộ file/storage dùng `slot_01`.
- Contract/backend dùng `slot-01`.
- Luôn dùng helper chuyển đổi, không hard-code chuỗi.

## 5) Checklist onboarding nhanh
1. Thuộc 3 enum chính: `RunnerProfileClass`, `SlotState`, `SlotFailureCategory`.
2. Hiểu `SlotRuntimeRecord` là record chuẩn của mỗi slot.
3. Khi debug điều phối slot, ưu tiên đọc:
   - `slot_control_plane_state`
   - `start_eligible`
   - `start_block_reason`
4. Không tự tạo mapping state thủ công ở module khác; dùng hàm trong `slot_contract.py`.
5. Khi thêm state mới, phải cập nhật:
   - state machine transition
   - mapping control-plane
   - logic inventory/recovery nếu liên quan.

## 6) Tóm tắt 1 câu để onboarding
`runner/models` là lớp chuẩn hóa trạng thái slot và policy tài nguyên của runner, giúp toàn hệ thống điều phối và quan sát slot theo cùng một contract.
