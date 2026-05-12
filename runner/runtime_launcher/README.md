# runner/runtime_launcher - Nhiệm vụ và luồng khởi chạy runtime

Đọc chính sách repo: [`../../AGENTS.md`](../../AGENTS.md) — lệnh điều khiển bot/verification qua **Redis**; module này chỉ spawn/dừng process theo slot sau khi control plane đã quyết định.

## 1) Mục tiêu của module
`runner/runtime_launcher` là lớp chịu trách nhiệm khởi chạy và dừng runtime bot theo slot một cách an toàn.

Nhiệm vụ chính:
- Chuẩn hóa payload job để spawn worker runtime.
- Quản lý ownership runtime (`runtime_owner_token`, `runtime_generation`).
- Hỗ trợ nhiều chế độ start:
  - attach terminal sẵn có
  - clean-slot start (khởi chạy sạch)
  - interactive handoff theo session policy
- Dừng runtime theo soft/hard stop có kiểm soát.
- Quản lý snapshot runtime phục vụ restore/retry.

Nói ngắn gọn: đây là “bộ điều khiển vòng đời runtime process” giữa control-plane và worker.

## 2) Các file chính và vai trò

### `launcher.py`
Chứa lõi `RuntimeLauncher` và kết quả `RuntimeLaunchResult`.

#### `RuntimeLaunchResult`
Trả kết quả launch gồm:
- `slot_id`, `worker_pid`, `adapter_pid`, `terminal_path`
- `active_job_path`
- trạng thái handoff (`handoff_pending`, `target_session_id`)
- cờ attach terminal và timeout ready tương ứng.

#### `RuntimeLauncher`
Nhóm chức năng chính:
- Quản lý file trạng thái:
  - `active_jobs`
  - `pending_jobs`
  - `detach_signals` / `detach_ack`
  - interactive launch request/response
- Build payload runtime từ `RunnerCommand` + `SlotRuntimeRecord`.
- Validate điều kiện start:
  - credentials runtime
  - IPC ready
  - resident worker
  - broker/server phù hợp slot
- Spawn worker/adapters theo runtime language.
- Hỗ trợ GsAlgo external runtime và cấu hình state backend.
- Điều phối stop:
  - soft detach trước
  - fallback hard kill nếu cần
  - cleanup artifacts + terminal kill theo policy.

---

### `snapshot_store.py`
Chứa logic lưu/đọc snapshot runtime:
- Sinh `snapshot_key` ổn định theo deployment/profile/account.
- Serialize snapshot an toàn JSON.
- Lưu envelope snapshot có metadata:
  - `saved_at`, `reason`, `strategy_id`, `bot_version`, `slot_id`, ...
- Load snapshot có kiểm tra compatibility theo job hiện tại.
- Peek metadata nhanh để quyết định có restore candidate hay không.

Ý nghĩa: hỗ trợ khởi động lại runtime nhanh và đúng ngữ cảnh job.

---

### `__init__.py`
Export API công khai:
- `RuntimeLauncher`
- `RuntimeLaunchResult`

## 3) Luồng start bot điển hình
1. Nhận `RunnerCommand` start bot + `SlotRuntimeRecord`.
2. Kiểm tra preconditions:
   - credential nguồn chuẩn
   - slot có đủ điều kiện IPC/start policy
3. Build payload runtime và gắn runtime ownership token/generation.
4. Chọn đường launch:
   - `prepared worker` reuse (nếu có)
   - `interactive handoff` (nếu policy/session yêu cầu)
   - spawn runtime trực tiếp
5. Ghi `active_job` + cập nhật trạng thái spawn/runtime.
6. Trả `RuntimeLaunchResult` cho lớp điều phối phía trên.

## 4) Luồng stop điển hình
1. Ưu tiên soft stop qua detach signal + chờ ack.
2. Nếu soft timeout hoặc fail (và policy cho phép), fallback hard stop process.
3. Kill slot terminal theo policy cấu hình.
4. Dọn artifacts:
   - launch request/response
   - execution artifacts
   - active job / detach files liên quan.

## 5) Các cơ chế an toàn đáng chú ý
- Runtime ownership:
  - `runtime_owner_token`
  - `runtime_generation`
  -> giúp tránh ghi đè/điều khiển nhầm runtime cũ.
- Secret handling:
  - ghi password sang runtime secret ref
  - scrub plaintext trong job payload.
- Pre-start clean:
  - có thể cưỡng bức kill terminal trước start để tránh trạng thái bẩn.
- Interactive handoff:
  - bảo đảm process MT5 khớp session policy (đặc biệt với môi trường interactive).

## 6) Checklist train nhân viên mới
1. Hiểu 3 kiểu start:
   - prepared attach
   - interactive handoff
   - spawn trực tiếp
2. Biết `active_jobs` là nguồn sự thật runtime hiện tại.
3. Khi start fail, kiểm tra theo thứ tự:
   - IPC/resident worker condition
   - broker/server mismatch
   - spawn pending/fatal runtime_state
4. Khi stop không sạch, kiểm tra:
   - detach ack có về không
   - policy hard kill có bật không
   - terminal còn PID nào không
5. Nắm snapshot store để phân tích restore candidate và mismatch.

## 7) Tóm tắt 1 câu để onboarding
`runner/runtime_launcher` là lớp điều khiển khởi chạy/dừng runtime bot theo slot với cơ chế ownership, handoff và cleanup an toàn để giảm lỗi vòng đời process.
