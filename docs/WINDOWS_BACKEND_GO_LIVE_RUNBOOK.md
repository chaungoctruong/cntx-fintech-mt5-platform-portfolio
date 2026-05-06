# Windows Runner + Linux Backend Go-Live Runbook

Tài liệu này ghi lại checklist vận hành để đưa Windows MT5 runner kết nối production với Linux backend. Mục tiêu là tránh lặp lại các lỗi đã gặp khi bring-up: sai port backend, thiếu `.env`, thiếu queue keys, Redis public, MT5 chạy nhầm session, và slot sạch bị chặn bởi trạng thái warm/IPC cũ.

Không commit secret thật vào git. File `.env` production phải được truyền qua kênh an toàn.

## 1. Kiến trúc trách nhiệm

### Linux Backend

Linux backend là control-plane:

- Quản lý user/account/deployment.
- Lưu source of truth trong PostgreSQL.
- Publish command qua Redis.
- Nhận runner registration, heartbeat, event, delivery result.
- Cấp account bundle và deployment package cho Windows runner.
- Không gọi MetaTrader5 API.
- Không `order_send`.
- Không chứa runtime bot strategy.

### Windows Runner

Windows runner là execution-plane:

- Đăng ký runner và gửi heartbeat về Linux.
- Đọc command/verification job từ Redis hoặc backend API.
- Quản lý slot runtime.
- Spawn/attach MT5 trong interactive session.
- Chạy bot package.
- Gửi lệnh thật qua MT5 Python IPC.
- Publish event/snapshot/result về Linux.
- Chỉ kill đúng `terminal64.exe` theo exact slot path, không taskkill global.

## 2. Các giá trị production cần có

### Bên Linux Backend cung cấp

Cần lấy từ server deploy thật, không lấy từ repo example:

```env
BACKEND_URL=http://103.72.96.241
BACKEND_API_KEY=<real-linux-backend-api-key>
REDIS_URL=redis://cntx_backend:<redis-password>@103.72.96.241:6379/0
```

Nếu Linux có `REDIS_WRITE_URL`, Windows phải dùng Redis writer đó cho cả:

```env
REDIS_URL=<REDIS_WRITE_URL>
BOT_COMMAND_QUEUE_REDIS_URL=<REDIS_WRITE_URL>
```

Lưu ý thực tế đã kiểm:

- `http://103.72.96.241:8001` timeout từ Windows.
- `http://103.72.96.241/health` OK qua Nginx port 80.
- Vì vậy Windows dùng `BACKEND_URL=http://103.72.96.241`, không dùng `:8001`.

### Bên Windows Runner cần tạo

File:

```text
C:\Users\Administrator\Desktop\hatang\hethongwindownsmt5\.env
```

Nội dung tối thiểu:

```env
NODE_ID=runner-win-01
RUNNER_ID=runner-win-01
RUNNER_LABEL=runner-win-01
RUNNER_HOST=runner-win-01

BACKEND_URL=http://103.72.96.241
RUNNER_CONTROL_PLANE_URL=http://103.72.96.241
BACKEND_RUNNER_API_PREFIX=/api/v2
BACKEND_API_KEY=<same-as-linux-backend-api-key>
BACKEND_API_HEADER_NAME=X-Backend-Api-Key
BACKEND_AUTH_BEARER_ENABLED=0

REDIS_URL=redis://cntx_backend:<redis-password>@103.72.96.241:6379/0
BOT_COMMAND_QUEUE_REDIS_URL=redis://cntx_backend:<redis-password>@103.72.96.241:6379/0

MT5_RUNNER_COMMAND_QUEUE=mt5:runner:runner-win-01:commands
MT5_RUNNER_VERIFICATION_QUEUE=mt5:runner:runner-win-01:verification
MT5_EXECUTION_COMMAND_STREAM=mt5:execution:commands
MT5_EXECUTION_EVENT_STREAM=mt5:execution:events

RUNNER_MAX_SLOTS=15
RUNNER_SCALE_REDIRECT_AT=13
RUNNER_SCALE_HARD_LIMIT=15
RUNNER_QUEUE_CONSUMERS=2
COLD_START_CONCURRENCY=1
LOGIN_CONCURRENCY_PER_SERVER=1
MT5_SPAWN_INTERVAL_SEC=5

WARM_POOL_SIZE=0
RUNNER_ALWAYS_ON_SLOTS_ENABLED=0
RUNNER_ALWAYS_ON_SLOT_COUNT=0
RUNNER_KILL_SLOT_TERMINAL_ON_STOP=1
RUNNER_KILL_SLOT_TERMINAL_BEFORE_START=1

RUNNER_REQUIRE_BACKEND_CONNECTION=1
RUNNER_REGISTRATION_ENABLED=1
RUNNER_REQUIRE_IPC_READY_FOR_START=1
RUNNER_REQUIRE_RESIDENT_WORKER_FOR_START=1
RUNNER_STRICT_DB_CREDENTIAL_SOURCE=1
ALLOW_LEGACY_SLOT_CREDENTIAL_FALLBACK=0
RUNNER_GSALGO_ALLOW_DIRECT_POSTGRES_STATE=0

RUNNER_INTERACTIVE_SESSION_REQUIRED=1
INTERACTIVE_MT5_HANDOFF_ENABLED=1
RUNNER_INTERACTIVE_VERIFICATION_HANDOFF_ENABLED=1
```

## 3. Cách chuyển secret từ Linux sang Windows

### Trên Linux

Tạo file env an toàn:

```bash
cd /root/spider-ai

{
  echo "BACKEND_URL=http://103.72.96.241"
  echo "RUNNER_CONTROL_PLANE_URL=http://103.72.96.241"
  awk -F= '/^BACKEND_API_KEY=/{print $0}' backend_ai/backend/.env
  awk '/^REDIS_URL=/{v=$0; sub("@127.0.0.1:", "@103.72.96.241:", v); print v; sub("^REDIS_URL=", "BOT_COMMAND_QUEUE_REDIS_URL=", v); print v}' backend_ai/backend/.env
  echo "BACKEND_API_HEADER_NAME=X-Backend-Api-Key"
  echo "BACKEND_AUTH_BEARER_ENABLED=0"
} > /tmp/windows-runner.env

chmod 600 /tmp/windows-runner.env
```

SSH production server dùng port:

```text
24700
```

Nếu dùng SSH key, authorize public key Windows vào:

```bash
mkdir -p /root/.ssh
chmod 700 /root/.ssh
echo '<windows-public-key>' >> /root/.ssh/authorized_keys
chmod 600 /root/.ssh/authorized_keys
```

### Trên Windows

Copy file bằng `scp`:

```powershell
cd C:\Users\Administrator\Desktop\hatang\hethongwindownsmt5

scp -P 24700 -i C:\Users\Administrator\.ssh\hethongwindownsmt5_windows_runner_v2 `
  -o IdentitiesOnly=yes `
  root@103.72.96.241:/tmp/windows-runner.env `
  .\.env.incoming
```

Validate đủ key trước khi đổi tên:

```powershell
Get-Content .\.env.incoming | ForEach-Object {
  if ($_ -match '^(BACKEND_API_KEY|REDIS_URL|BOT_COMMAND_QUEUE_REDIS_URL)=') {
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

Nếu `scp` fail:

- `Connection timed out`: sai port hoặc firewall SSH chưa mở.
- `Permission denied`: key Windows chưa được authorize trên Linux.
- Port đúng là `24700`, không phải `22`.

## 4. Kiểm tra kết nối backend

Chạy trên Windows:

```powershell
cd C:\Users\Administrator\Desktop\hatang\hethongwindownsmt5

.\.venv\Scripts\python.exe -m runner.app.check_connectivity
```

Kết quả cần đạt:

```text
Linux backend: 103.72.96.241:80 reachable
Redis: 103.72.96.241:6379 reachable
Redis PING=True
GET runner bootstrap route: HTTP 200
GET command route: HTTP 404 (command_not_found)
GET package route: HTTP 422
GET account bundle route: HTTP 422
```

`404 command_not_found` và `422 int_parsing` ở probe là bình thường vì probe dùng id giả.

Sau đó test ghi event:

```powershell
.\.venv\Scripts\python.exe -m runner.app.check_connectivity --write-probe
```

Kết quả cần đạt:

```text
POST heartbeat probe: HTTP 200
POST event probe: HTTP 200
```

Nếu route trả:

- `401 invalid_backend_api_key`: sai `BACKEND_API_KEY` hoặc header.
- Timeout backend: kiểm Nginx/firewall, nhớ Windows dùng port 80.
- Redis auth fail: sai Redis password.
- Redis TCP fail: firewall/allowlist Redis.

## 5. Chạy Windows runner server

Runner/MT5 phải chạy trong interactive session, không session 0.

Kiểm session:

```powershell
cd C:\Users\Administrator\Desktop\hatang\hethongwindownsmt5

@'
from runner.app.runner_live_status import _current_process_session_id
print(_current_process_session_id())
'@ | .\.venv\Scripts\python.exe -
```

Kết quả phải là:

```text
1
```

Start runner thủ công:

```powershell
.\.venv\Scripts\python.exe -m runner.services.node_control --runner-profile normal
```

Hoặc chạy background có log:

```powershell
$repo = "C:\Users\Administrator\Desktop\hatang\hethongwindownsmt5"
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

Kiểm runner local:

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

Kiểm process:

```powershell
Get-CimInstance Win32_Process -Filter "name='python.exe'" |
  Where-Object { $_.CommandLine -like '*runner.services.node_control*' } |
  Select-Object ProcessId,ParentProcessId,ExecutablePath,CommandLine |
  Format-List
```

## 6. Điều kiện Linux backend phải quan sát được

Sau khi Windows runner chạy, Linux cần thấy:

- `runner-win-01` registered.
- Heartbeat mới liên tục.
- Slot inventory có `slots_registered=15`.
- Với clean-slot mode, cần có:

```text
slots_start_eligible=15
eligible_start_slots=15
accepting_new_accounts=true
supported_runtime_adapters includes python_mt5_clean_start
```

Các route backend đã xác nhận tồn tại:

```text
GET  /api/v2/runner/bootstrap
POST /api/v2/runner/register
POST /api/v2/runner/heartbeat
POST /api/v2/runner/events
GET  /api/v2/runner/commands/{command_id}
POST /api/v2/runner/commands/{command_id}/delivery
POST /api/v2/runner/commands/claim
GET  /api/v2/runner/accounts/{account_id}/bundle
GET  /api/v2/runner/deployments/{deployment_id}/package
POST /api/v2/runner/account-verifications/result
```

Redis keys cần quan sát:

```text
mt5:runner:runner-win-01:commands
mt5:runner:runner-win-01:commands:processing
mt5:runner:runner-win-01:verification
mt5:runner:runner-win-01:verification:processing
mt5:execution:commands
mt5:execution:events
```

## 7. MT5 template và slot runtime

Hiện có thể dùng tạm:

```text
C:\Program Files\MetaTrader 5
```

Nhưng production nên chuẩn hóa portable template:

```text
engineer/templates/templates/terminal64.exe
```

Windows `.env` production nên trỏ:

```env
RUNNER_TEMPLATES_ROOT=engineer/templates/templates
TEMPLATES_ROOT=engineer/templates/templates
RUNNER_SLOTS_ROOT=engineer/slots
```

Nếu template chưa tồn tại, `check_connectivity` sẽ fail:

```text
TEMPLATES_ROOT missing on disk
```

Checklist MT5:

- `terminal64.exe` tồn tại.
- MT5 mở được trong session 1.
- Không có popup/blocking UI trên first-run.
- Slot root tách biệt với template.
- Không dùng account cache cũ.
- STOP_BOT kill exact path của slot, không kill global.

## 8. START_BOT smoke test

Sau khi backend connection OK và runner online:

1. Backend tạo deployment mới.
2. Backend publish `START_BOT` cho `runner-win-01`.
3. Windows nhận command từ:

```text
mt5:runner:runner-win-01:commands
```

4. Windows fetch package:

```text
GET /api/v2/runner/deployments/{deployment_id}/package
```

5. Windows clean slot:

```text
SLOT_PRE_START_CLEAN_BEGIN
SLOT_TERMINAL_KILL_BEGIN
SLOT_TERMINAL_KILL_DONE
SLOT_ARTIFACT_CLEANUP_DONE
SLOT_PRE_START_CLEAN_DONE
```

6. Windows launch bot/MT5.
7. Windows emit:

```text
SLOT_IPC_READY
BOT_WORKER_STARTED
BOT_STARTED
```

8. Linux cập nhật deployment running.

Nếu START_BOT cũ fail trước khi runner được patch, backend cần gửi START_BOT mới. Không reuse command cũ đã marked failed.

## 9. STOP_BOT smoke test

Backend gửi STOP_BOT:

```text
STOP_BOT -> SlotManager.stop_bot()
```

Windows phải:

- Gửi stop signal cho worker.
- Chờ strategy dừng mềm.
- Terminate worker nếu timeout.
- Gọi `mt5.shutdown()`.
- Kill đúng `terminal64.exe` theo exact slot path.
- Clear active job / execution request / response / snapshot / warm registry.
- Emit:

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

Chỉ được kill process có:

```text
name == terminal64.exe
exe path == slot terminal_path
```

## 10. Firewall và bảo mật

### Linux Backend

Backend HTTP:

- Windows dùng `http://103.72.96.241` qua port 80.
- Port `8001` có thể chỉ bind nội bộ hoặc bị firewall chặn.

SSH:

- Port SSH đúng: `24700`.
- Port 22 không listen.

Redis:

- Redis hiện reachable qua `103.72.96.241:6379`.
- Không để Redis public rộng lâu dài.
- Whitelist IP Windows runner.
- Dùng password mạnh.
- Nếu có điều kiện, chuyển Redis sang private network hoặc TLS.

### Windows Runner

- `.env` phải nằm trong `.gitignore`.
- Không in secret lên chat/log.
- `check_connectivity` phải mask Redis password.
- Không chạy MT5 trong session 0.
- Không mở local API `8811` ra internet nếu không cần.
- Local bridge `18811` chỉ listen `127.0.0.1`.

## 11. NSSM/watchdog production

NSSM dùng để giữ runner/watchdog sống, không dùng để ép MT5 chạy session 0.

Nguyên tắc:

- `node_control` có thể được supervised.
- MT5 spawn/attach phải qua interactive session.
- Nếu service chạy ở session 0 thì phải có handoff sang session 1.
- Trước go-live, kiểm:

```powershell
.\.venv\Scripts\python.exe -m runner.app.runner_live_status
```

Nếu `target_session_id` không phải `1`, không start bot thật.

## 12. Lệnh kiểm nhanh hàng ngày

### Windows

```powershell
cd C:\Users\Administrator\Desktop\hatang\hethongwindownsmt5

.\.venv\Scripts\python.exe -m runner.app.check_connectivity
.\.venv\Scripts\python.exe -m runner.app.runner_live_status
Get-CimInstance Win32_Process -Filter "name='python.exe'" |
  Where-Object { $_.CommandLine -like '*runner.services.node_control*' } |
  Select-Object ProcessId,ParentProcessId,ExecutablePath,CommandLine |
  Format-List
```

Check Redis queues:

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

### Linux Backend

Kiểm health:

```bash
curl -sS http://103.72.96.241/health
curl -sS http://103.72.96.241/ready
```

Kiểm runner bootstrap auth:

```bash
curl -sS \
  -H "X-Backend-Api-Key: $BACKEND_API_KEY" \
  http://103.72.96.241/api/v2/runner/bootstrap
```

Kiểm Redis key:

```bash
redis-cli -u "$REDIS_URL" TYPE mt5:runner:runner-win-01:commands
redis-cli -u "$REDIS_URL" LLEN mt5:runner:runner-win-01:commands
redis-cli -u "$REDIS_URL" XLEN mt5:execution:events
```

## 13. Troubleshooting nhanh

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

Backend nhận `X-Backend-Api-Key`. Bearer không bắt buộc.

### Backend timeout

Nếu dùng:

```env
BACKEND_URL=http://103.72.96.241:8001
```

thì Windows có thể timeout. Dùng:

```env
BACKEND_URL=http://103.72.96.241
```

### Redis TCP OK nhưng PING fail

Sai Redis password hoặc user.

### Redis TCP fail

Firewall/allowlist chưa mở từ Windows tới Linux port `6379`.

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

Nếu `Permission denied`, authorize đúng public key trên Linux.

### `TEMPLATES_ROOT missing on disk`

Windows thiếu MT5 template. Cần set:

```env
RUNNER_TEMPLATES_ROOT=<folder-co-terminal64.exe>
TEMPLATES_ROOT=<folder-co-terminal64.exe>
```

### `slot_not_ipc_ready`

Trong Clean Slot Runtime, START_BOT không nên bị chặn chỉ vì slot chưa warm IPC. Cần đảm bảo:

```env
RUNNER_KILL_SLOT_TERMINAL_BEFORE_START=1
RUNNER_KILL_SLOT_TERMINAL_ON_STOP=1
```

và runner code phải advertise clean-slot adapter:

```text
python_mt5_clean_start
```

### `slot_resident_worker_missing`

Chỉ xảy ra nếu vẫn bật strict resident worker gate theo mô hình warm/resident. Với clean-slot cold start production, không phụ thuộc warm resident worker.

## 14. Go-live checklist cuối

### Linux Backend

- Backend health/ready OK qua port 80.
- `BACKEND_API_KEY` production không phải placeholder.
- Redis writer URL đúng.
- Redis không public rộng, đã whitelist Windows.
- Runner routes `/api/v2/runner/...` hoạt động.
- Backend thấy `runner-win-01` registered.
- Backend thấy heartbeat/event từ Windows.
- Scheduler không gửi command cũ đã failed.

### Windows Runner

- `.env` có secret thật.
- `check_connectivity` OK.
- `check_connectivity --write-probe` OK.
- Session hiện tại là `1`.
- `node_control` đang chạy.
- Local ports `8811` và `18811` listen.
- `runner_live_status` OK.
- `slots_start_eligible=15`.
- MT5 template có `terminal64.exe`.
- Không có terminal64.exe cũ ngoài policy.
- Redis queues không kẹt processing.

### Test Trade

- Tạo account verified.
- Tạo deployment mới.
- Gửi START_BOT mới.
- Quan sát `BOT_STARTED`.
- Gửi STOP_BOT.
- Quan sát exact terminal kill và `BOT_STOPPED`.
- Kiểm Linux deployment state stopped/running đúng.

## 15. Trạng thái known-good hiện tại

Trong lần bring-up này đã xác nhận:

```text
BACKEND_URL=http://103.72.96.241
BACKEND_RUNNER_API_PREFIX=/api/v2 -> Windows normalize thành /api/v2/runner
BACKEND_API_HEADER_NAME=X-Backend-Api-Key
BACKEND_AUTH_BEARER_ENABLED=0
SSH port=24700
Redis port=6379 reachable
Backend port 80 reachable
Backend port 8001 timeout từ Windows
check_connectivity OK
write-probe OK
node_control running
session_id=1
slots_start_eligible=15
```

Điểm còn cần nâng cấp trước production lâu dài:

- Tạo MT5 portable template riêng thay vì dùng tạm `C:\Program Files\MetaTrader 5`.
- Service hóa runner bằng NSSM/watchdog nhưng vẫn bảo toàn MT5 session 1.
- Whitelist Redis.
- Hoàn thiện smoke test START_BOT/STOP_BOT thật với account verified.
