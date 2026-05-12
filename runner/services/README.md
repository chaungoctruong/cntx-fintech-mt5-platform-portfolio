# runner/services - Tầng điều phối service của runner

## 1) Nhiệm vụ chính
`runner/services` là lớp orchestration ở mức service/process cho Windows runner.
Module này chịu trách nhiệm:
- Dựng và vận hành `RunnerManager` (điều phối command loop + reconcile loop).
- Khởi động **listener nội bộ** `command_channel` (HTTP/TCP **localhost** — xem `runner/command_channel/README.md`); đây là cổng phụ, song song với consumer Redis của control plane.
- Điều phối lifecycle node với control-plane/registration/metrics.
- Lập kế hoạch và thực thi recovery MT5 khi slot bị suy giảm/hỏng.
- Hỗ trợ dựng kế hoạch chạy resident worker theo dải slot.

Nói ngắn gọn: đây là “lớp điều hành node runner” nối phần `app/*` với luồng vận hành thực tế.

## 2) Phạm vi và không phạm vi
### Trong phạm vi
- Quản lý vòng đời service dài hạn của runner node.
- Điều phối command vào `SlotManager`.
- Reconcile liên tục để resume/recover/rebuild slot.
- Recovery workflow cho MT5 theo liveness report.

### Ngoài phạm vi
- Không chứa logic trade chi tiết (place/close thực thi ở lớp adapter/slot manager).
- Không tự định nghĩa schema command/event (dùng từ `runner/schemas`).
- Không thay thế control-plane API contract (chỉ tích hợp và gọi).

## 3) Vai trò từng file

### `runner_manager.py`
Lõi điều phối runtime:
- Khởi tạo các thành phần chính: `ProcessManager`, `RuntimeLauncher`, `SlotManager`, `StateSyncService`, `HeartbeatAgent`.
- Dùng `AccountCommandQueue` để serialize command theo account.
- Chạy nhiều worker thread cho `_command_loop`.
- Dispatch command theo `CommandType`:
  - `START_BOT`, `STOP_BOT`, `UPDATE_BOT_CONFIG`
  - `PLACE_ORDER`, `CLOSE_ORDER`, `SYNC_STATE`
- Chạy `_reconcile_loop` định kỳ để:
  - resume interactive handoff/recovery còn dở
  - release sticky slot hết hạn
  - reconcile/degrade/recover/rebuild slot
- Phát `COMMAND_REJECTED` khi command fail trong dispatch.

---

### `node_control.py`
Entry point service node control:
- Nạp env và validate env bắt buộc (`ensure_required_env`, `ensure_live_backend_env`).
- Tạo `BackendIntegratedEventPublisher` (có thể mirror Redis stream).
- Khởi chạy theo thứ tự:
  1. `RunnerManager`
  2. `RunnerControlPlaneService`
  3. `RunnerRegistrationAgent`
  4. `TCPMessageBridgeServer`
  5. `CommandListenerAPI` (HTTP)
- Expose metrics qua `collect_runner_metrics(...)`.
- Xử lý shutdown tuần tự, dừng các service theo chiều ngược lại.

---

### `mt5_recovery_coordinator.py`
Điều phối recovery MT5 cho slot:
- Tạo `MT5RecoveryPlan` từ `SlotRuntimeRecord` + `MT5LivenessReport`.
- Xác định scope recovery: terminal/adapter/worker/full-stack.
- Tạo danh sách step (stop, clear bridge, restart, restore snapshot, sync state).
- Kiểm tra điều kiện chặn recovery:
  - active job thiếu hoặc identity mismatch
  - credential đã consumed nhưng không còn nguồn credential hợp lệ
  - một số lỗi backend/credential/runtime state không recover được
- Hỗ trợ 2 nhánh:
  - restart tự động
  - queue interactive handoff nếu runtime yêu cầu
- Phát `RUNTIME_LOG` cho các mốc: started/completed/failed/blocked.

---

### `resident_slot_supervisor.py`
Supervisor dạng “skeleton” cho resident worker:
- Build command chạy `runner.app.worker.resident_slot_worker` theo range slot.
- Trả về plan trước (dry run) hoặc thực thi thật (`execute=True`).
- Có che dữ liệu nhạy cảm trong `to_dict()` của plan.

Phù hợp cho thao tác vận hành batch theo dải slot.

---

### `__init__.py`
Export lazy `RunnerManager` cho API bề mặt của package.

## 4) Luồng vận hành điển hình
1. Node start bằng `node_control.py`.
2. `RunnerControlPlaneService` đọc **Redis** → đẩy `RunnerCommand` vào `RunnerManager` (queue nội bộ theo account).
3. **Tuỳ chọn:** `CommandListenerAPI` / `TCPMessageBridgeServer` nhận lệnh **localhost** (tooling / tích hợp nội bộ) → cùng sink vào `RunnerManager` — không thay cho Redis của control plane.
4. Command vào `AccountCommandQueue`, xử lý tuần tự theo account.
5. `RunnerManager` dispatch xuống `SlotManager` để thực thi.
6. Song song, reconcile loop chạy liên tục để ổn định hệ thống.
7. Khi MT5 degraded/broken, recovery coordinator lập plan và recover.
8. Event/metrics được phát sang control-plane và hệ thống giám sát.

## 5) Cơ chế an toàn quan trọng
- **Serialize theo account:** tránh race condition giữa lệnh cùng tài khoản.
- **Command timeout + completion handle:** giảm treo lệnh vô hạn.
- **Reject event rõ lý do:** mọi lỗi dispatch được phát `COMMAND_REJECTED`.
- **Recovery có điều kiện chặn:** không phục hồi “mù” khi thiếu credential hoặc trạng thái fatal.
- **Interactive handoff:** tránh restart sai ngữ cảnh khi cần phiên người dùng tương tác.
- **Shutdown có thứ tự:** giảm rò rỉ process và trạng thái dở dang.

## 6) Biến cấu hình/điểm vận hành cần chú ý
- `RUNNER_PROFILE_CLASS`: profile tài nguyên của node.
- `RUNNER_COMMAND_WORKERS`: số thread xử lý command.
- `RUNNER_RECONCILE_INTERVAL_SEC`: chu kỳ reconcile.
- `cold_start_concurrency`, `heartbeat_sec`, `worker_telemetry_sec` (đọc qua `RunnerEnv`).
- Cờ mirror stream backend (`publish_backend_stream_mirror`) ảnh hưởng đường phát event.

## 7) Checklist onboard nhân viên mới
1. Đọc `node_control.py` để hiểu chuỗi khởi động toàn node.
2. Đọc `RunnerManager.start()` và `_dispatch()` để nắm command flow.
3. Đọc `_reconcile_loop()` để hiểu tác vụ tự chữa nền.
4. Đọc `MT5RecoveryCoordinator.plan_recovery()` và `recover_record()` để nắm recovery path.
5. Chạy dry-run `ResidentSlotSupervisor.build_plan()` để quen cấu trúc command resident worker.
6. Xác thực log/event khi cố tình gửi command sai để thấy cơ chế `COMMAND_REJECTED`.

## 8) Tóm tắt 1 câu cho training
`runner/services` là tầng điều hành node runner: nhận lệnh, điều phối thực thi, tự reconcile/recover MT5, và giữ node hoạt động ổn định theo chuẩn vận hành production.
