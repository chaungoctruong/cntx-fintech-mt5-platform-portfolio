# Sổ tay thử nghiệm: Runner Windows + máy chủ Linux

Tài liệu này ghi lại **danh sách kiểm tra** vận hành để đưa runner MT5 trên Windows kết nối **máy chủ thử** với **máy chủ điều khiển Linux**. Mục tiêu là tránh lặp lại các lỗi đã gặp khi **đưa vào vận hành lần đầu**: sai cổng máy chủ, thiếu `.env`, thiếu khóa hàng đợi, Redis lộ công khai, MT5 chạy nhầm phiên làm việc, và slot sạch bị chặn bởi trạng thái ấm / giao tiếp nội bộ cũ.

Không đưa bí mật môi trường thử vào git. File `.env` thử phải được truyền qua kênh an toàn.

> **Chuẩn hiện tại (2026):** runner chỉ nhận **lệnh** qua **Redis** (địa chỉ ghi — *writer URL* — và đúng khóa hàng đợi / luồng). Chi tiết: `AGENTS.md` ở gốc repo. Các ví dụ `.env` trong tài liệu này dùng `RUNNER_TRANSPORT=redis_queue` / `RUNNER_COMMAND_TRANSPORT=redis_queue`.

## 1. Kiến trúc trách nhiệm

### Máy chủ Linux (điều khiển)

Máy chủ Linux đóng vai trò **mặt phẳng điều khiển**:

- Quản lý người dùng / tài khoản / bản triển khai.
- Lưu **nguồn dữ liệu chuẩn** trong PostgreSQL.
- **Đẩy lệnh** qua Redis.
- Nhận đăng ký runner, nhịp tim hoạt động, sự kiện, kết quả giao hàng.
- Cấp gói tài khoản và gói triển khai cho runner Windows.
- Không gọi giao diện lập trình MetaTrader 5.
- Không gửi lệnh sàn trực tiếp (`order_send`).
- Không chứa chiến lược bot khi chạy.

### Runner Windows

Runner Windows đóng vai trò **mặt phẳng thực thi**:

- Đăng ký runner và gửi nhịp tim về Linux.
- Đọc **lệnh / việc xác minh** từ **Redis** (danh sách hoặc luồng).
- Quản lý slot khi chạy.
- Khởi chạy / gắn MT5 trong **phiên làm việc tương tác**.
- Chạy gói bot.
- Gửi lệnh giao dịch qua giao tiếp nội bộ Python–MT5 trong phạm vi thử.
- **Đẩy** sự kiện / ảnh chụp trạng thái / kết quả về Linux.
- Chỉ dừng đúng `terminal64.exe` theo đường dẫn slot chính xác, không dừng hàng loạt toàn máy.

### Chuẩn product đang dùng

Mô hình sản phẩm chuẩn cho nút Windows này là **khởi động theo nhu cầu**:

- Một tài khoản đang bật bot dùng một slot MT5 riêng.
- Một slot tương ứng một thư mục MT5 di động (*portable*) riêng dưới `engineer/slots`.
- Mẫu MT5 chỉ dùng làm bản mẫu sạch về bố cục / máy chủ sàn / giao diện, không dùng làm terminal giao dịch của người dùng.
- Runner Windows luôn chạy giao diện MT5 trong **phiên tương tác 1**, không chạy MT5 trong **phiên 0**.
- Không sao chép `accounts.dat` từ mẫu sang slot khi đồng bộ mẫu, tránh lẫn tài khoản.
- Thông tin đăng nhập MT5 là **nguồn chuẩn** phía Linux (cơ sở dữ liệu / điểm cuối gói); Windows không giữ bản sao đăng nhập riêng.
- **Móc nối TradingView** (*webhook*) đi vào máy chủ Linux trước; Windows chỉ nhận `START_BOT`, `PLACE_ORDER`, `CLOSE_ORDER`, `SYNC_STATE`.

Theo tài liệu MQL5 Python, khi kết nối MT5 có thể chỉ định đường dẫn `terminal64.exe`, đăng nhập, mật khẩu, máy chủ sàn và chế độ di động. Diễn đàn MQL5 cũng nhấn mạnh nếu muốn chạy nhiều tài khoản cùng lúc thì nên dùng nhiều bản sao terminal / thư mục di động, vì một terminal chỉ có một tài khoản hoạt động tại một thời điểm. Với nút này, 10 slot là giới hạn vận hành chủ động để tránh đụng giới hạn thực tế theo phiên Windows và tài nguyên terminal.

Theo TradingView, móc nối chỉ gửi **POST** qua cổng 80/443, thân tin nhắn JSON hợp lệ dùng kiểu `application/json`, yêu cầu bị hủy nếu xử lý quá 3 giây, và **thử lại** có thể xảy ra với lỗi mã 5xx. Vì vậy máy chủ điều khiển phải **xác nhận nhanh**, **gộp trùng** theo `alert_id` / `order_intent_id` / `trace_id`, rồi **gửi lệnh** xuống runner sau.

`ipc_ready_slots_below_expected` **không chặn tiến độ** khi nút đang chế độ khởi động theo nhu cầu và chưa có người dùng bật bot. Trạng thái đúng trước khi có bot:

```text
runner online
slots ready/available > 0
active = 0
ipc_ready = 0 có thể chấp nhận
safe_to_accept_users = true
```

Sau khi `START_BOT` thành công mới cần thấy slot chuyển sang trạng thái thực thi / lắng nghe / hoạt động tương ứng và nhận được `PLACE_ORDER` / `CLOSE_ORDER`.

Nguồn kiểm chứng vận hành:

- MQL5 Python `initialize`: có `path`, `login`, `password`, `server`, `portable`.
- Diễn đàn MQL5: nhiều tài khoản cùng lúc nên dùng nhiều bản sao terminal / thư mục di động; một terminal chỉ có một tài khoản hoạt động.
- Diễn đàn MQL5: giới hạn thực tế nhiều terminal phụ thuộc phiên Windows / tài nguyên, nên không ép mở quá nhiều MT5 24/24.
- Móc nối TradingView: chỉ cổng 80/443, hết thời gian 3 giây, JSON hợp lệ dùng `application/json`, có thử lại với lỗi 5xx.

## 2. Các giá trị thử nghiệm cần có

### Bên máy chủ Linux cung cấp

Cần lấy từ máy chủ thử đang dùng, không lấy từ ví dụ trong repo:

Máy chủ Linux cần cung cấp địa chỉ Redis **ghi** (*writer*) và **khóa hàng đợi** khớp `NODE_ID` (xem `AGENTS.md`). Ví dụ chỗ giữ chỗ:

```env
BACKEND_URL=https://cntxlabs.vercel.app
RUNNER_CONTROL_PLANE_URL=https://cntxlabs.vercel.app
BACKEND_API_KEY=<test-linux-backend-api-key>

RUNNER_TRANSPORT=redis_queue
RUNNER_COMMAND_TRANSPORT=redis_queue
RUNNER_QUEUE_CONSUMERS=2

REDIS_URL=redis://runner_win:<password>@<tailscale-or-writer-host>:6379/0
BOT_COMMAND_QUEUE_REDIS_URL=redis://runner_win:<password>@<tailscale-or-writer-host>:6379/0

MT5_RUNNER_COMMAND_QUEUE=mt5:runner:<NODE_ID>:commands
MT5_RUNNER_VERIFICATION_QUEUE=mt5:runner:<NODE_ID>:verification
```

Lưu ý cấu hình thử:

- Máy chủ Linux thử dùng `https://cntxlabs.vercel.app`.
- Runner Windows phải đặt cùng URL cho `BACKEND_URL` và `RUNNER_CONTROL_PLANE_URL`.
- Không dùng IP / máy chủ cũ khi cấu hình runner thử này.

### Bên runner Windows cần tạo

File:

```text
C:\hatang\hethongwindownsmt5\.env
```

Nội dung tối thiểu:

```env
NODE_ID=runner-win-01
RUNNER_ID=runner-win-01
RUNNER_LABEL=runner-win-01
RUNNER_HOST=runner-win-01

BACKEND_URL=https://cntxlabs.vercel.app
RUNNER_CONTROL_PLANE_URL=https://cntxlabs.vercel.app
PUBLIC_BASE_URL=https://cntxlabs.vercel.app
BACKEND_RUNNER_API_PREFIX=/api/v2
BACKEND_API_KEY=<same-as-linux-backend-api-key>
BACKEND_API_HEADER_NAME=X-Backend-Api-Key
BACKEND_AUTH_BEARER_ENABLED=0

RUNNER_TRANSPORT=redis_queue
RUNNER_COMMAND_TRANSPORT=redis_queue
RUNNER_QUEUE_CONSUMERS=2

REDIS_URL=redis://runner_win:<password>@<tailscale-or-writer-host>:6379/0
BOT_COMMAND_QUEUE_REDIS_URL=redis://runner_win:<password>@<tailscale-or-writer-host>:6379/0

MT5_RUNNER_COMMAND_QUEUE=mt5:runner:runner-win-01:commands
MT5_RUNNER_VERIFICATION_QUEUE=mt5:runner:runner-win-01:verification
MT5_EXECUTION_COMMAND_STREAM=mt5:execution:commands
MT5_EXECUTION_EVENT_STREAM=mt5:execution:events

RUNNER_MAX_SLOTS=15
RUNNER_SCALE_REDIRECT_AT=13
RUNNER_SCALE_HARD_LIMIT=15
COLD_START_CONCURRENCY=1
LOGIN_CONCURRENCY_PER_SERVER=1
MT5_SPAWN_INTERVAL_SEC=5

WARM_POOL_SIZE=0
RUNNER_ALWAYS_ON_SLOTS_ENABLED=0
RUNNER_ALWAYS_ON_SLOT_COUNT=0
RUNNER_KILL_SLOT_TERMINAL_ON_STOP=1
RUNNER_KILL_SLOT_TERMINAL_BEFORE_START=0

RUNNER_REQUIRE_BACKEND_CONNECTION=1
RUNNER_REGISTRATION_ENABLED=1
RUNNER_REQUIRE_IPC_READY_FOR_START=0
RUNNER_REQUIRE_RESIDENT_WORKER_FOR_START=0
RUNNER_STRICT_DB_CREDENTIAL_SOURCE=1
ALLOW_LEGACY_SLOT_CREDENTIAL_FALLBACK=0
RUNNER_GSALGO_ALLOW_DIRECT_POSTGRES_STATE=0

RUNNER_INTERACTIVE_SESSION_REQUIRED=1
INTERACTIVE_MT5_HANDOFF_ENABLED=1
RUNNER_INTERACTIVE_VERIFICATION_HANDOFF_ENABLED=1
RUNNER_VERIFICATION_USE_TEMPLATE=0
RUNNER_TEMPLATE_VERIFICATION_PREOPEN=1
```

## 3. Cách chuyển secret từ Linux sang Windows

### Trên Linux

Tạo file env an toàn:

```bash
cd /root/spider-ai

{
  echo "BACKEND_URL=https://cntxlabs.vercel.app"
  echo "RUNNER_CONTROL_PLANE_URL=https://cntxlabs.vercel.app"
  echo "PUBLIC_BASE_URL=https://cntxlabs.vercel.app"
  awk -F= '/^BACKEND_API_KEY=/{print $0}' backend_ai/backend/.env
  echo "BACKEND_API_HEADER_NAME=X-Backend-Api-Key"
  echo "BACKEND_AUTH_BEARER_ENABLED=0"
  echo "RUNNER_TRANSPORT=redis_queue"
  echo "RUNNER_COMMAND_TRANSPORT=redis_queue"
  echo "RUNNER_QUEUE_CONSUMERS=2"
  echo "REDIS_URL=redis://runner_win:<password>@<host>:6379/0"
  echo "BOT_COMMAND_QUEUE_REDIS_URL=redis://runner_win:<password>@<host>:6379/0"
} > /tmp/windows-runner.env

chmod 600 /tmp/windows-runner.env
```

SSH máy chủ thử dùng cổng:

```text
24700
```

Nếu dùng khóa SSH, cấp quyền khóa công khai của Windows vào:

```bash
mkdir -p /root/.ssh
chmod 700 /root/.ssh
echo '<windows-public-key>' >> /root/.ssh/authorized_keys
chmod 600 /root/.ssh/authorized_keys
```

### Trên Windows

Copy file bằng `scp`:

```powershell
cd C:\hatang\hethongwindownsmt5

scp -P 24700 -i C:\Users\Administrator\.ssh\hethongwindownsmt5_windows_runner_v2 `
  -o IdentitiesOnly=yes `
  root@103.56.161.178:/tmp/windows-runner.env `
  .\.env.incoming
```

Xác minh đủ khóa trước khi đổi tên:

```powershell
Get-Content .\.env.incoming | ForEach-Object {
  if ($_ -match '^(BACKEND_API_KEY)=') {
    ($_ -replace '=(.*)$','=***')
  } else {
    $_
  }
}
```

Nếu đúng, đổi thành `.env`:

```powershell
Move-Item -Force .\.env.incoming .\.env
```

Nếu `scp` lỗi:

- `Connection timed out`: sai port hoặc firewall SSH chưa mở.
- `Permission denied`: key Windows chưa được authorize trên Linux.
- Port đúng là `24700`, không phải `22`.

## 4. Kiểm tra kết nối máy chủ điều khiển

Chạy trên Windows:

```powershell
cd C:\hatang\hethongwindownsmt5

.\.venv\Scripts\python.exe -m runner.app.check_connectivity
```

Kết quả cần đạt:

```text
Máy chủ Linux: cntxlabs.vercel.app:443 kết nối được
Redis: TCP + PING ổn (và các dòng kiểm khóa hàng đợi / luồng từ check_connectivity)
GET đường dẫn khởi tạo runner: HTTP 200
GET đường dẫn lệnh: HTTP 404 (command_not_found)
GET đường dẫn gói triển khai: HTTP 422
GET đường dẫn gói tài khoản: HTTP 422
```

`404 command_not_found` và `422 int_parsing` ở bước thử dò là bình thường vì thử dò dùng mã giả.

Sau đó thử ghi sự kiện:

```powershell
.\.venv\Scripts\python.exe -m runner.app.check_connectivity --write-probe
```

Kết quả cần đạt:

```text
POST thử dò nhịp tim: HTTP 200
POST thử dò sự kiện: HTTP 200
```

Nếu đường dẫn trả:

- `401 invalid_backend_api_key`: sai `BACKEND_API_KEY` hoặc tên header.
- Hết thời gian chờ máy chủ: kiểm tra tường lửa / đường hầm; nhớ Windows dùng `https://cntxlabs.vercel.app`.
- Redis: nếu lỗi TCP/PING hoặc sai khóa hàng đợi → runner **không** nhận lệnh; sửa `REDIS_URL` / `BOT_COMMAND_QUEUE_REDIS_URL`, tường lửa, Tailscale, và `MT5_RUNNER_*` khớp `NODE_ID`.

## 5. Chạy máy chủ runner Windows

Runner / MT5 phải chạy trong **phiên tương tác**, không phiên 0.

Kiểm tra phiên:

```powershell
cd C:\hatang\hethongwindownsmt5

@'
from runner.app.runner_live_status import _current_process_session_id
print(_current_process_session_id())
'@ | .\.venv\Scripts\python.exe -
```

Kết quả phải là:

```text
1
```

Khởi động runner bằng tay:

```powershell
.\.venv\Scripts\python.exe -m runner.services.node_control --runner-profile normal
```

Hoặc chạy nền có nhật ký:

```powershell
$repo = "C:\hatang\hethongwindownsmt5"
$logs = Join-Path $repo "logs"
New-Item -ItemType Directory -Force -Path $logs | Out-Null

Start-Process `
  -FilePath "$repo\.venv\Scripts\python.exe" `
  -ArgumentList @("-m","runner.services.node_control","--runner-profile","normal") `
  -WorkingDirectory $repo `
  -RedirectStandardOutput "$logs\node_control.out.log" `
  -RedirectStandardError "$logs\node_control.err.log" `
  -WindowStyle Hidden
```

Kiểm tra runner cục bộ:

```powershell
.\.venv\Scripts\python.exe -m runner.app.runner_live_status
```

Cần thấy:

```text
runner_id: runner-win-01
ports.api.listening: true
ports.bridge.listening: true
active_job_count: 0 hoặc số job đang chạy
target_session_id: 1
```

Kiểm tra tiến trình:

```powershell
Get-CimInstance Win32_Process -Filter "name='python.exe'" |
  Where-Object { $_.CommandLine -like '*runner.services.node_control*' } |
  Select-Object ProcessId,ParentProcessId,ExecutablePath,CommandLine |
  Format-List
```

## 6. Điều kiện máy chủ Linux phải quan sát được

Sau khi runner Windows chạy, máy chủ Linux cần thấy:

- `runner-win-01` đã đăng ký.
- Nhịp tim mới liên tục.
- Bảng kê slot có `slots_registered=15`.
- Với chế độ slot sạch, cần có:

```text
slots_start_eligible=15
eligible_start_slots=15
accepting_new_accounts=true
supported_runtime_adapters có chứa python_mt5_clean_start
```

Các đường dẫn API máy chủ đã xác nhận tồn tại:

```text
GET  /api/v2/runner/bootstrap
POST /api/v2/runner/register
POST /api/v2/runner/heartbeat
POST /api/v2/runner/events
GET  /api/v2/runner/commands/{command_id}
POST /api/v2/runner/commands/{command_id}/delivery
GET  /api/v2/runner/accounts/{account_id}/bundle
GET  /api/v2/runner/deployments/{deployment_id}/package
POST /api/v2/runner/account-verifications/result
```

Khóa Redis cần quan sát / gỡ lỗi (khớp `NODE_ID`):

```text
mt5:runner:runner-win-01:commands
mt5:runner:runner-win-01:commands:processing
mt5:runner:runner-win-01:verification
mt5:runner:runner-win-01:verification:processing
mt5:execution:commands
mt5:execution:events
```

## 7. Mẫu MT5 và slot khi chạy

Hiện có thể dùng tạm:

```text
C:\Program Files\MetaTrader 5
```

Nhưng môi trường thử nên chuẩn hóa mẫu MT5 di động (*portable*):

```text
engineer/templates/templates/terminal64.exe
```

File `.env` Windows cho thử nên trỏ:

```env
RUNNER_TEMPLATES_ROOT=engineer/templates/templates
TEMPLATES_ROOT=engineer/templates/templates
RUNNER_SLOTS_ROOT=engineer/slots
```

Nếu template chưa tồn tại, `check_connectivity` sẽ fail:

```text
TEMPLATES_ROOT missing on disk
```

Danh sách kiểm tra MT5:

- `terminal64.exe` tồn tại.
- MT5 mở được trong phiên 1.
- Không có cửa sổ bật lên / giao diện chặn khi chạy lần đầu.
- Thư mục gốc slot tách biệt với mẫu.
- Không dùng bộ nhớ đệm tài khoản cũ.
- `STOP_BOT` chỉ dừng đúng đường dẫn terminal của slot, không dừng toàn máy.

## 8. Thử nghiệm khói START_BOT

Sau khi kết nối máy chủ ổn và runner trực tuyến:

1. Máy chủ tạo bản triển khai mới.
2. Máy chủ đẩy lệnh `START_BOT` cho `runner-win-01`.
3. Windows nhận lệnh từ:

```text
mt5:runner:runner-win-01:commands
```

4. Windows tải gói triển khai:

```text
GET /api/v2/runner/deployments/{deployment_id}/package
```

5. Windows dọn slot:

```text
SLOT_PRE_START_CLEAN_BEGIN
SLOT_TERMINAL_KILL_BEGIN
SLOT_TERMINAL_KILL_DONE
SLOT_ARTIFACT_CLEANUP_DONE
SLOT_PRE_START_CLEAN_DONE
```

6. Windows khởi chạy bot / MT5.
7. Windows phát sự kiện:

```text
SLOT_IPC_READY
BOT_WORKER_STARTED
BOT_STARTED
```

8. Máy chủ Linux cập nhật trạng thái bản triển khai đang chạy.

Nếu `START_BOT` cũ thất bại trước khi runner được vá, máy chủ cần gửi `START_BOT` mới. Không tái sử dụng lệnh cũ đã đánh dấu thất bại.

## 9. Thử nghiệm khói STOP_BOT

Máy chủ gửi `STOP_BOT`:

```text
STOP_BOT -> SlotManager.stop_bot()
```

Windows phải:

- Gửi tín hiệu dừng cho worker.
- Chờ chiến lược dừng êm.
- Buộc dừng worker nếu hết thời gian chờ.
- Gọi `mt5.shutdown()`.
- Dừng đúng `terminal64.exe` theo đường dẫn slot chính xác.
- Xóa trạng thái job đang chạy / yêu cầu thực thi / phản hồi / ảnh chụp / đăng ký ấm.
- Phát sự kiện:

```text
BOT_STOP_REQUESTED
BOT_WORKER_STOPPED
SLOT_TERMINAL_KILL_BEGIN
SLOT_TERMINAL_KILL_DONE
SLOT_ARTIFACT_CLEANUP_DONE
BOT_STOPPED
```

Không được:

```text
taskkill /F /IM terminal64.exe
```

Chỉ được dừng tiến trình có:

```text
tên == terminal64.exe
đường_dẫn_thực_thi == đường_dẫn_terminal_của_slot
```

## 10. Firewall và bảo mật

### Máy chủ Linux

HTTP máy chủ:

- Windows dùng `https://cntxlabs.vercel.app` để gọi máy chủ thử Linux.
- Cổng `8001` là cổng máy chủ thử cần mở / đường hầm đúng từ Windows.

SSH:

- Port SSH đúng: `24700`.
- Cổng 22 không lắng nghe.

Redis:

- Runner Windows **phải** có `REDIS_URL` / `BOT_COMMAND_QUEUE_REDIS_URL` trỏ máy **ghi** và khóa hàng đợi đúng `NODE_ID`.
- Không dùng lại đường hầm / mật khẩu Redis cũ nếu đã luân chuyển; tránh trỏ nhầm bản sao **chỉ đọc** thay vì máy ghi.
- Kiểm tra Tailscale / tường lửa giữa Windows và máy chủ Redis.

### Runner Windows

- `.env` phải nằm trong `.gitignore`.
- Không in bí mật lên chat / nhật ký.
- `check_connectivity` phải che mật khẩu Redis.
- Không chạy MT5 trong phiên 0.
- Không mở API cục bộ `8811` ra internet nếu không cần.
- Cầu nối cục bộ `18811` chỉ lắng nghe `127.0.0.1`.

## 11. Thử NSSM / watchdog

NSSM dùng để giữ runner / watchdog sống, không dùng để ép MT5 chạy phiên 0.

Nguyên tắc:

- `node_control` có thể được giám sát bởi dịch vụ.
- Khởi chạy / gắn MT5 phải qua phiên tương tác.
- Nếu dịch vụ chạy ở phiên 0 thì phải có bàn giao sang phiên 1.
- Trước khi chạy thử, kiểm tra:

```powershell
.\.venv\Scripts\python.exe -m runner.app.runner_live_status
```

Nếu `target_session_id` không phải `1`, không thử bật bot.

## 12. Lệnh kiểm nhanh hàng ngày

### Windows

```powershell
cd C:\hatang\hethongwindownsmt5

.\.venv\Scripts\python.exe -m runner.app.check_connectivity
.\.venv\Scripts\python.exe -m runner.app.runner_live_status
Get-CimInstance Win32_Process -Filter "name='python.exe'" |
  Where-Object { $_.CommandLine -like '*runner.services.node_control*' } |
  Select-Object ProcessId,ParentProcessId,ExecutablePath,CommandLine |
  Format-List
```

Kiểm tra hàng đợi Redis:

```powershell
@'
from runner.app.shared.config import load_env, RunnerEnv
import redis
load_env()
env = RunnerEnv()
r = redis.from_url(env.redis_url, decode_responses=True)
for k in [
    env.runner_command_queue_key,
    env.runner_command_queue_key + ":processing",
    env.runner_verification_queue_key,
    env.runner_verification_queue_key + ":processing",
    env.execution_command_stream_key,
    env.execution_event_stream_key,
]:
    t = r.type(k)
    if t == "list":
        print(k, "list", r.llen(k))
    elif t == "stream":
        print(k, "stream", r.xlen(k))
    else:
        print(k, t)
r.close()
'@ | .\.venv\Scripts\python.exe -
```

### Máy chủ Linux

Kiểm tra xác thực khởi tạo runner:

```bash
curl -sS \
  -H "X-Backend-Api-Key: $BACKEND_API_KEY" \
  https://cntxlabs.vercel.app/api/v2/runner/bootstrap
```

Lưu ý: tên miền công khai có thể không mở `/health` hoặc `/ready`; runner dùng các đường dẫn `/api/v2/runner/...`.

Kiểm tra khóa Redis:

```bash
# Cần REDIS_URL trỏ writer đúng ACL; NODE_ID khớp key runner-win-01
redis-cli -u "$REDIS_URL" TYPE mt5:runner:runner-win-01:commands
redis-cli -u "$REDIS_URL" LLEN mt5:runner:runner-win-01:commands
redis-cli -u "$REDIS_URL" XLEN mt5:execution:events
```

## 13. Xử lý sự cố nhanh

### `backend_url_not_configured`

Windows thiếu:

```env
BACKEND_URL=
RUNNER_CONTROL_PLANE_URL=
```

### `invalid_backend_api_key`

Sai:

```env
BACKEND_API_KEY=
BACKEND_API_HEADER_NAME=
BACKEND_AUTH_BEARER_ENABLED=
```

Máy chủ nhận header `X-Backend-Api-Key`. Kiểu Bearer không bắt buộc.

### Hết thời gian chờ máy chủ

Windows phải dùng đúng máy chủ thử:

```env
BACKEND_URL=https://cntxlabs.vercel.app
RUNNER_CONTROL_PLANE_URL=https://cntxlabs.vercel.app
PUBLIC_BASE_URL=https://cntxlabs.vercel.app
```

Nếu vẫn hết thời gian chờ, kiểm tra tường lửa, dịch vụ máy chủ trên Linux, hoặc đường hầm / mạng giữa Windows và Linux.

### Redis TCP OK nhưng PING fail

Kiểm tra mật khẩu / người dùng ACL, chỉ mục cơ sở dữ liệu, TLS (`rediss://`) nếu dùng, và biến `REDIS_URL` có ký tự thừa (xuống dòng, khoảng trắng). `check_connectivity` in lý do lỗi giao thức — đọc nguyên văn.

### Redis TCP fail

Kiểm tra tường lửa, tuyến Tailscale, giao diện lắng nghe Redis, và máy chủ / cổng trong URL. Runner sẽ không khởi động tiến trình tiêu thụ lệnh nếu không tạo được kết nối Redis.

### SSH copy env fail

Port đúng:

```text
24700
```

`scp` dùng:

```powershell
scp -P 24700 ...
```

`ssh` dùng:

```powershell
ssh -p 24700 ...
```

Nếu `Permission denied`, cấp đúng khóa công khai trên Linux.

### `TEMPLATES_ROOT missing on disk`

Windows thiếu mẫu MT5. Cần đặt:

```env
RUNNER_TEMPLATES_ROOT=<folder-co-terminal64.exe>
TEMPLATES_ROOT=<folder-co-terminal64.exe>
```

### `slot_not_ipc_ready`

Trong chế độ sản phẩm, người dùng đăng nhập / xác minh chạy trên slot máy chủ giao rồi `START_BOT` dùng lại slot đó. Không dừng terminal trước `START_BOT` và không chặn bằng cổng IPC ấm / worker cư trú:

```env
RUNNER_KILL_SLOT_TERMINAL_BEFORE_START=0
RUNNER_KILL_SLOT_TERMINAL_ON_STOP=1
RUNNER_REQUIRE_IPC_READY_FOR_START=0
RUNNER_REQUIRE_RESIDENT_WORKER_FOR_START=0
```

Mẫu chỉ giữ bố cục / máy chủ sàn sạch, không dùng để đăng nhập / xác minh người dùng:

```env
RUNNER_VERIFICATION_USE_TEMPLATE=0
```

### `slot_resident_worker_missing`

Chỉ xảy ra nếu vẫn bật cổng worker cư trú chặt theo mô hình ấm / cư trú. Với thử khởi động lạnh slot sạch, không phụ thuộc worker cư trú ấm.

## 14. Danh sách kiểm tra cuối

### Máy chủ Linux

- Khởi tạo runner / xác thực ổn qua `cntxlabs.vercel.app:443`.
- `BACKEND_API_KEY` thử không phải chỗ giữ chỗ.
- Máy chủ đẩy lệnh vào Redis đúng khóa `mt5:runner:<NODE_ID>:commands` (và luồng xác minh tương ứng).
- Các đường dẫn `/api/v2/runner/...` hoạt động.
- Máy chủ thấy `runner-win-01` đã đăng ký.
- Máy chủ thấy nhịp tim / sự kiện từ Windows.
- Bộ lập lịch không gửi lệnh cũ đã thất bại.

### Runner Windows

- `.env` có bí mật môi trường thử.
- `check_connectivity` ổn.
- `check_connectivity --write-probe` ổn.
- Phiên hiện tại là `1`.
- `node_control` đang chạy.
- Cổng cục bộ `8811` và `18811` đang lắng nghe.
- `runner_live_status` ổn.
- `slots_start_eligible=15`.
- Mẫu MT5 có `terminal64.exe`.
- Không có `terminal64.exe` cũ ngoài chính sách.
- `RUNNER_QUEUE_CONSUMERS` > 0 (ví dụ `2`) và nhật ký khởi động có `command transport=redis_queue`.

### Thử giao dịch

- Tạo tài khoản đã xác minh.
- Tạo bản triển khai mới.
- Gửi `START_BOT` mới.
- Quan sát `BOT_STARTED`.
- Gửi `STOP_BOT`.
- Quan sát dừng đúng terminal và `BOT_STOPPED`.
- Kiểm tra trạng thái bản triển khai trên Linux dừng / chạy đúng.

## 15. Trạng thái đã xác nhận ổn hiện tại

Trong lần đưa vào vận hành này đã xác nhận:

```text
BACKEND_URL=https://cntxlabs.vercel.app
BACKEND_RUNNER_API_PREFIX=/api/v2 -> Windows chuẩn hóa thành /api/v2/runner
BACKEND_API_HEADER_NAME=X-Backend-Api-Key
BACKEND_AUTH_BEARER_ENABLED=0
SSH port=24700
Redis: URL máy ghi + hàng đợi đã cấu hình; phần Redis của check_connectivity ổn
Cổng máy chủ 8001 kết nối được từ Windows
check_connectivity OK
thử ghi (write-probe) ổn
node_control đang chạy
session_id=1
slots_start_eligible=15
```

Điểm còn cần nâng cấp trước khi đưa sang môi trường vận hành thật:

- Tạo mẫu MT5 di động riêng thay vì dùng tạm `C:\Program Files\MetaTrader 5`.
- Chạy runner bằng dịch vụ NSSM / watchdog nhưng vẫn giữ MT5 ở phiên 1.
- Danh sách cho phép Redis (tường lửa).
- Hoàn thiện thử khói `START_BOT` / `STOP_BOT` trên tài khoản thử đã xác minh.
