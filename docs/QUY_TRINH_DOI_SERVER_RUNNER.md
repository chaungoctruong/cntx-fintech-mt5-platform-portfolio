# Quy Trình Đổi Server Và Runner (SOP Nội Bộ)

Tài liệu này dùng để hướng dẫn nhân viên vận hành khi:
- đổi VPS/Linux backend,
- đổi tên runner (ví dụ `runner-win-02` sang `runner-win-03`),
- hoặc chuyển thư mục dự án trên máy Windows.

---

## 1) File cần chỉnh

Chỉnh tại:

- `hethongwindownsmt5/.env`

Không chỉnh code trước, chỉ cần cập nhật đúng biến môi trường.

---

## 2) Đổi server backend (IP/domain mới)

### Bước 1: Cập nhật các biến bắt buộc trong `.env`

- `BACKEND_URL`
- `RUNNER_CONTROL_PLANE_URL`
- `BACKEND_API_KEY`
- `REDIS_URL`
- `BOT_COMMAND_QUEUE_REDIS_URL`

Ví dụ:

```env
BACKEND_URL=http://<ip-hoặc-domain-mới>
RUNNER_CONTROL_PLANE_URL=http://<ip-hoặc-domain-mới>
BACKEND_API_KEY=<api-key-mới>
REDIS_URL=redis://<user>:<pass>@<ip-redis-mới>:6379/0
BOT_COMMAND_QUEUE_REDIS_URL=redis://<user>:<pass>@<ip-redis-mới>:6379/0
```

### Bước 2: Khởi động lại runner

- Nếu chạy tay: restart tiến trình `node_control`.
- Nếu chạy service: restart service NSSM.

### Bước 3: Xác minh kết nối

Chạy lần lượt:

```powershell
cd C:\hatang\hethongwindownsmt5
.\.venv\Scripts\python.exe -m runner.app.check_connectivity
.\.venv\Scripts\python.exe -m runner.app.runner_live_status
```

Kỳ vọng sau khi chạy hai lệnh trên:

- **Backend:** trạng thái reachable.  
- **Redis:** trạng thái reachable / PING OK.  
- **Runner:** `runner_id` khớp cấu hình.  
- **Cổng nội bộ:** API / bridge localhost lắng nghe bình thường (nếu áp dụng).

---

## 3) Đổi runner name (ví dụ `runner-win-02` -> `runner-win-03`)

### Bước 1: Sửa đồng bộ các biến định danh

- `NODE_ID`
- `RUNNER_ID`
- `RUNNER_LABEL`
- `RUNNER_HOST`

### Bước 2: Sửa queue theo runner mới

- `MT5_RUNNER_COMMAND_QUEUE`
- `MT5_RUNNER_VERIFICATION_QUEUE`

Ví dụ:

```env
NODE_ID=runner-win-03
RUNNER_ID=runner-win-03
RUNNER_LABEL=runner-win-03
RUNNER_HOST=runner-win-03
MT5_RUNNER_COMMAND_QUEUE=mt5:runner:runner-win-03:commands
MT5_RUNNER_VERIFICATION_QUEUE=mt5:runner:runner-win-03:verification
```

### Bước 3: Khởi động lại runner và kiểm tra

- restart `node_control` hoặc service NSSM,
- kiểm tra lại `runner_live_status`,
- kiểm tra backend đã thấy runner mới đăng ký/heartbeat.

---

## 4) Đổi thư mục project trên máy Windows

Nếu chuyển project sang ổ/thư mục khác, cập nhật:

- `RUNNER_TEMPLATES_ROOT`
- `TEMPLATES_ROOT`
- `RUNNER_SLOTS_ROOT`
- `MT5_INSTANCES_DIR`

Yêu cầu:
- `RUNNER_TEMPLATES_ROOT` phải chứa `terminal64.exe`,
- thư mục slots phải tồn tại và có quyền ghi.

---

## 5) Checklist nhanh sau mỗi lần đổi cấu hình

1. Lưu `.env`.
2. Restart runner.
3. Chạy `check_connectivity`.
4. Chạy `runner_live_status`.
5. Bắn thử `START_BOT` và `STOP_BOT` trên 1 account test.
6. Xác nhận event backend nhận đủ (`BOT_STARTED`, `BOT_STOPPED`).

---

## 6) Lỗi thường gặp và cách xử lý

- **Lỗi 401 `invalid_backend_api_key`**  
  Sai `BACKEND_API_KEY` hoặc sai header auth.

- **Runner không nhận command**  
  Sai `MT5_RUNNER_COMMAND_QUEUE` hoặc runner name không khớp.

- **Timeout khi gọi backend**  
  Sai `BACKEND_URL`, sai port, hoặc firewall chặn.

- **Kết nối Redis thất bại**  
  Sai user/password/IP Redis hoặc bị firewall chặn cổng `6379`.

- **START_BOT fail do template/path**  
  Sai `RUNNER_TEMPLATES_ROOT` hoặc thiếu `terminal64.exe`.

---

## 7) Nguyên tắc vận hành an toàn

- Không commit file `.env` chứa secret lên git công khai.
- Mỗi lần đổi cấu hình phải lưu lại log thay đổi (ai đổi, đổi gì, lúc nào).
- Ưu tiên test trên account staging trước khi chạy account thật.

