# runner/control_plane - Cầu nối runner <-> Linux backend

**Cập nhật vận hành:** bộ xử lý hàng đợi lệnh và xác minh chạy trong tiến trình node (`runner.services.node_control`), đọc **Redis** (`runner_command_queue_key`, `runner_verification_queue_key` trong `RunnerEnv`). HTTP (`LinuxBackendClient`) dùng cho bundle, đăng sự kiện, gọi lại giao lệnh, đăng ký node — **không** thay cho hàng đợi Redis. Xem thêm [`../../AGENTS.md`](../../AGENTS.md).

## 1) Nhiệm vụ chính
`runner/control_plane` là lớp tích hợp giữa Windows runner và backend Linux.

Module này chịu trách nhiệm:
- Nhận command/verification job từ hàng đợi backend (Redis list/stream).
- Chuẩn hóa dữ liệu backend thành `RunnerCommand` nội bộ.
- Gửi trạng thái giao lệnh (`dispatched`, `acknowledged`, `failed`) về backend.
- Gửi event runtime về backend, có idempotency + retry khi lỗi mạng.
- Điều phối luồng verification account MT5 và callback kết quả.
- Đăng ký metadata node/slot định kỳ để backend scheduler biết năng lực runner.

Nói ngắn gọn: đây là “cổng điều phối control-plane” của runner.

## 2) Vai trò từng file

### `service.py`
Chứa 2 khối quan trọng:
- `BackendIntegratedEventPublisher`
  - Đăng sự kiện lên backend (và tùy chọn phản chiếu sang luồng Redis).
  - Lưu event vào store để retry không mất dữ liệu khi backend tạm lỗi.
  - Gửi cảnh báo Telegram khi giao event backend thất bại.
- `RunnerControlPlaneService`
  - Chạy luồng xử lý cho hàng đợi lệnh và hàng đợi xác minh.
  - Phân tích tin nhắn, xử lý trạng thái giao lệnh idempotent.
  - Hydrate `START_BOT` bằng package từ backend trước khi submit vào manager.
  - Điều phối verification queue theo slot, retry callback, recover verification orphan.

---

### `client.py`
`LinuxBackendClient` và helper chuẩn hóa payload:
- HTTP client: `fetch_bundle`, `fetch_deployment_package`, `post_event`, `post_registration`, `post_command_delivery`, bootstrap/readiness **GET** (probe read-only), v.v.
- Chuẩn hóa headers/auth/API key.
- `fetch_command(command_id)`: đọc command theo id (hỗ trợ tích hợp/kiểm tra) — **không** phải vòng lấy lệnh chính; lệnh chính đến qua **Redis** ở `RunnerControlPlaneService`.
- `resolve_runner_command(...)`: cố parse schema chuẩn, fallback từ Linux row cũ.
- `hydrate_start_command(...)`: hợp nhất command với deployment/account package từ backend.

File này là điểm then chốt để đảm bảo tương thích contract giữa Windows runner và backend Linux.

---

### `verification.py`
`AccountVerifier` cho kiểm tra account MT5:
- Chọn slot/template slot verification.
- Chuẩn bị terminal/config, init/login/verify session MT5.
- Hỗ trợ nhiều mode:
  - subprocess verification
  - warm attach
  - template no-kill
  - terminal log fast-path
- Có lock để tránh đụng nhau khi init MT5.
- Trả kết quả verification chuẩn hóa để callback backend và cập nhật slot state.

---

### `registration.py`
`RunnerRegistrationAgent`:
- Xây payload đăng ký runner (version, capability, scale_vps, slot inventory, bot catalog).
- Sync định kỳ với backend.
- Có signature để chỉ gửi lại khi trạng thái thực sự thay đổi.

Giúp scheduler backend có cái nhìn đúng về trạng thái và khả năng nhận tải của node.

---

### `idempotency.py`
`FileBackedIdempotencyStore`:
- Lưu record idempotency theo key dưới dạng JSON file.
- Hỗ trợ `get/put/merge/iter`.
- Ghi file an toàn với temp file + `os.replace` + retry (phù hợp môi trường Windows dễ lock file).

Store này được dùng cho command delivery, verification và event retry state.

---

### `bot_catalog.py`
Quét catalog bot từ thư mục bot-trading:
- Đọc manifest/bootstrap metadata, sanitize thông tin nhạy cảm.
- Trả danh sách bot/codes/names cho registration + heartbeat.
- Hỗ trợ exclude bot theo cấu hình.

Manifest-only registry note:
- Khi `BOT_TRADING_ROOT` **trỏ tới** `bot-runner` hoặc thư mục gốc có `_catalog_policy.json`, scanner chạy ở chế độ **manifest-only**: chỉ các thư mục con trực tiếp có `bot_manifest.json` hợp lệ mới được đưa vào catalog báo cáo.
- Thư mục con có tên bắt đầu bằng `_` hoặc `.` (ví dụ `_templates/`) **không** được quét thành một bot.

---

### `__init__.py`
File package marker (không export logic chính).

## 3) Luồng command control-plane
1. Consumer đọc message từ **Redis** (kiểu key có thể là stream hoặc list — `_pop_queue_message` trong `service.py`).
2. Parse/resolve command về `RunnerCommand`.
3. Kiểm tra command đã xử lý chưa (idempotency store).
4. Gửi trạng thái `dispatched`.
5. Với `START_BOT`, fetch package và hydrate command.
6. Submit vào `RunnerManager` và chờ kết quả.
7. Gửi `acknowledged` hoặc `failed` về backend.
8. Nếu lỗi, phát event `COMMAND_REJECTED`/`RUNTIME_LOG`.

## 4) Luồng verification control-plane
1. Consumer nhận verification job từ queue.
2. Xếp hàng theo slot để tránh verify chồng chéo cùng slot.
3. Lock slot verification (`begin_verification`) nếu không dùng template mode.
4. Fetch account bundle từ backend.
5. Chạy `AccountVerifier.verify(...)` (direct hoặc interactive handoff).
6. Callback kết quả về backend.
7. Chạy hậu xử lý:
   - `finish_verification(...)`
   - đánh dấu category lỗi (credential/mt5/unknown)
   - trigger recovery nếu là lỗi MT5 có thể hồi phục.
8. Nếu callback lỗi, chuyển `callback_pending` và retry theo lịch.

## 5) Cơ chế an toàn quan trọng
- Idempotency cho command/event/verification để tránh xử lý trùng.
- Event publish có retry loop, không mất event khi backend gián đoạn ngắn.
- Verification queue theo slot + busy-slot guard, tránh race condition.
- Hard timeout/deadline cho verification, tránh job treo vô hạn.
- Mapping lỗi verification thành category chuẩn để backend quyết định retry/chặn đúng.
- Registration chỉ sync khi payload thay đổi để giảm tải backend.

## 6) Biến môi trường/vận hành cần chú ý
- **Bắt buộc cho live:** `REDIS_URL` hoặc `BOT_COMMAND_QUEUE_REDIS_URL` (writer), `NODE_ID` / `RUNNER_ID`, backend URL + API key (xem `ensure_required_env` / `RunnerEnv`).
- `RUNNER_TRANSPORT` / `RUNNER_COMMAND_TRANSPORT`: nên đặt `redis_queue` (giá trị khác bị bỏ qua, có log cảnh báo).
- Backend:
  - `backend_url`, `backend_api_key`, `backend_api_header_name`
  - `backend_auth_bearer_enabled`, `backend_http_timeout_sec`
- Queue/consumer:
  - `runner_command_queue_key`, `runner_verification_queue_key`
  - `control_plane_consumer_count`
- Verification:
  - `verification_*` (timeout, callback retry, template mode, subprocess mode, handoff)
- Event retry:
  - `runner_event_retry_sec`
- Registration:
  - `runner_registration_enabled`, `runner_registration_interval_sec`

## 7) Checklist onboard nhân viên mới
1. Đọc `service.py` để nắm vòng đời consumer command/verification.
2. Đọc `client.py` để hiểu contract backend và hydrate `START_BOT`.
3. Đọc `verification.py` để nắm đầy đủ các mode verify MT5.
4. Đọc `idempotency.py` để hiểu vì sao command/event không bị xử lý lặp.
5. Đọc `registration.py` + `bot_catalog.py` để hiểu dữ liệu scheduler nhìn thấy từ runner.
6. Thực hành 2 ca:
   - command success + failed delivery
   - verification success + callback pending retry.

## 8) Tóm tắt 1 câu cho training
`runner/control_plane` là lớp tích hợp sản xuất giữa runner và backend Linux: nhận/giao lệnh, verify account, publish event có retry-idempotency, và đăng ký năng lực node để scheduler phân tải an toàn.
