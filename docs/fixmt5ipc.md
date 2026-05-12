# Sửa IPC MT5 / cửa sổ bật lên khi bật bot

Ghi chú này dùng để tránh lặp lại lỗi MT5 mở popup "Open an Account", worker tự tắt sau vài giây, IPC không ready khi user bật bot.

## Kinh nghiệm cốt lõi

MT5 slot không được phụ thuộc vào popup UI để đăng nhập. Khi user bật bot, runner phải dùng credential từ backend/db rồi gọi MT5 theo kiểu direct credential:

```text
mt5.initialize(path=terminal64.exe, login=..., password=..., server=..., timeout=..., portable=True)
```

Tài liệu MQL5 chính thức có hỗ trợ kiểu này: https://www.mql5.com/en/docs/python_metatrader5/mt5initialize_py

Nếu code rơi về path-only init thì MT5 rất dễ mở wizard/popup, làm IPC bị kẹt và không scale được.

## Dấu hiệu lỗi

Trong log slot/account thường thấy:

```text
[MT5_INIT] blocked path-only terminal spawn reason=mt5_dirty_credential_state
status=dirty_runtime_autologin_credentials
[MT5_INIT] Waiting ... direct_init=False
initialize_attempt_start ... mode=path_only has_login=False has_password=False server=
```

Hành vi bên Windows:

```text
worker bật lên vài giây
MT5 hiện popup Open an Account / màn trắng
IPC không ready
Mini App thấy bot đã bật nhưng MT5/bot không chạy thật
```

## Nguyên tắc sản phẩm

1. Mẫu chỉ là “hồ sơ vàng” cho giao diện, bộ nhớ đệm máy chủ sàn, biểu đồ, EA / hộp công cụ, quyền Algo Trading.
2. Template không phải nơi lưu tài khoản user thật để chạy bot.
3. Khi nhân bản slot từ template, không copy `accounts.dat`.
4. Mỗi slot là một MT5 portable riêng:

```text
engineer/slots/slot_01/terminal64.exe
engineer/slots/slot_02/terminal64.exe
...
```

5. Mỗi slot có worker riêng. Không cho nhiều worker cùng giữ một slot lock.
6. Credential user lấy từ backend/db, ghi vào runtime slot khi cần, rồi initialize bằng direct `login/password/server`.
7. Guard dirty credential chỉ được chặn path-only init. Nếu đã có direct credential đầy đủ thì được phép spawn.
8. Không click/đóng popup bằng automation như giải pháp chính. Popup là triệu chứng, không phải luồng vận hành chuẩn.

## Cấu hình Windows nên giữ

Các biến quan trọng trong `.env`:

```env
RUNNER_TRANSPORT=redis_queue
RUNNER_COMMAND_TRANSPORT=redis_queue
RUNNER_QUEUE_CONSUMERS=2

REDIS_URL=<writer-redis-url-from-backend>
BOT_COMMAND_QUEUE_REDIS_URL=<same-or-override-writer-url>

RUNNER_STRICT_DB_CREDENTIAL_SOURCE=1
ALLOW_LEGACY_SLOT_CREDENTIAL_FALLBACK=0
RUNNER_GSALGO_ALLOW_DIRECT_POSTGRES_STATE=0

INTERACTIVE_MT5_HANDOFF_ENABLED=1
RUNNER_MT5_FORCE_SESSION1=1
RUNNER_INTERACTIVE_VERIFICATION_HANDOFF_ENABLED=1

RUNNER_TEMPLATES_ROOT=C:\hatang\hethongwindownsmt5\engineer\templates\templates
RUNNER_TEMPLATE_TERMINAL_PATH=C:\hatang\hethongwindownsmt5\engineer\templates\templates\terminal64.exe
RUNNER_SLOTS_ROOT=C:\hatang\hethongwindownsmt5\engineer\slots
MT5_INSTANCES_DIR=C:\hatang\hethongwindownsmt5\engineer\slots
```

Command queue **bắt buộc** Redis (`redis_queue`); điền `REDIS_URL` / `BOT_COMMAND_QUEUE_REDIS_URL` và queue keys khớp `NODE_ID` (xem `AGENTS.md` ở gốc repo).

## Bộ version nên đóng băng

Bản đang chạy ổn trên Windows node này:

```text
Windows user/session: Administrator / Session 1
Python: 3.12.10
pip: 25.0.1
Runner app version: 0.1.0
MetaTrader5 Python package: 5.0.5640
```

File dependency chuẩn nằm ở:

```text
hethongwindownsmt5/requirements.txt
```

Khi dựng server Windows mới, cài đúng kiểu này:

```powershell
cd C:\hatang\hethongwindownsmt5
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip==25.0.1
.\.venv\Scripts\python.exe -m pip install -r .\requirements.txt
.\.venv\Scripts\python.exe -m pip freeze --local
```

Kết quả `pip freeze --local` phải khớp danh sách này:

```text
annotated-types==0.7.0
anyio==4.12.1
async-timeout==5.0.1
certifi==2026.2.25
cffi==2.0.0
charset-normalizer==3.4.6
colorama==0.4.6
cryptography==46.0.5
exceptiongroup==1.3.1
google-ai-generativelanguage==0.6.15
google-api-core==2.30.0
google-api-python-client==2.193.0
google-auth==2.49.1
google-auth-httplib2==0.3.0
google-generativeai==0.8.6
googleapis-common-protos==1.73.0
grpcio==1.78.0
grpcio-status==1.71.2
h11==0.16.0
httpcore==1.0.9
httplib2==0.31.2
httpx==0.28.1
idna==3.11
metatrader5==5.0.5640
numpy==2.2.6
pandas==2.3.3
pika==1.3.2
proto-plus==1.27.1
protobuf==5.29.6
psutil==7.2.2
psycopg2-binary==2.9.11
pyasn1==0.6.3
pyasn1_modules==0.4.2
pycparser==3.0
pydantic==2.12.5
pydantic_core==2.41.5
pyparsing==3.3.2
python-dateutil==2.9.0.post0
python-dotenv==1.2.2
pytz==2026.1.post1
redis==7.3.0
requests==2.32.5
six==1.17.0
tqdm==4.67.3
typing-inspection==0.4.2
typing_extensions==4.15.0
tzdata==2025.3
uritemplate==4.2.0
urllib3==2.6.3
```

Bot catalog `bot-runner/gsalgovip/requirements.txt` hiện là catalog-only stub, không có dependency runtime riêng trên Windows:

```text
# Chỉ catalog, không khai báo dependency runtime Windows.
```

## Phân biệt `.env`, `.venv`, `requirements.txt`

Ba thứ này khác nhau, không thay thế cho nhau:

```text
.env
```

Là cấu hình runtime theo từng Windows server. File này chứa backend URL, Redis writer URL, runner id, API key, đường dẫn template/slot, giới hạn slot. File này có secret nên không commit và không copy mù giữa nhiều server nếu `RUNNER_ID` hoặc path khác nhau.

Ví dụ mỗi server phải khác nhau:

```env
NODE_ID=runner-win-prod-01
RUNNER_ID=runner-win-prod-01
MT5_RUNNER_ID=runner-win-prod-01
RUNNER_HOST=runner-win-prod-01
RUNNER_LABEL=Windows MT5 Runner Prod 01
```

Server thứ hai phải đổi sang id riêng:

```env
NODE_ID=runner-win-prod-02
RUNNER_ID=runner-win-prod-02
MT5_RUNNER_ID=runner-win-prod-02
RUNNER_HOST=runner-win-prod-02
RUNNER_LABEL=Windows MT5 Runner Prod 02
```

Các path cũng phải đúng theo máy đó:

```env
RUNNER_TEMPLATES_ROOT=...
RUNNER_TEMPLATE_TERMINAL_PATH=...
RUNNER_SLOTS_ROOT=...
MT5_INSTANCES_DIR=...
BOT_TRADING_ROOT=...
```

```text
.venv
```

Là thư mục môi trường Python local của máy. Không chỉnh tay, không commit, không copy giữa server. Khi dựng server mới thì tạo lại `.venv` bằng Python đúng version rồi cài từ `requirements.txt`.

Lệnh dựng lại:

```powershell
cd C:\hatang\hethongwindownsmt5
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip==25.0.1
.\.venv\Scripts\python.exe -m pip install -r .\requirements.txt
```

```text
requirements.txt
```

Là danh sách thư viện Python đã pin version. File này dùng để tạo lại `.venv` giống bản đang chạy ổn. Khi scale server, dùng chung `requirements.txt`, nhưng mỗi server vẫn có `.env` riêng.

Quy tắc nhớ nhanh:

```text
requirements.txt = tải/cài thư viện
.venv = thư mục thư viện đã cài trên máy
.env = cấu hình vận hành riêng của server
```

## Luồng đúng khi user bật bot

1. Backend tạo `START_BOT`.
2. Windows runner nhận bản ghi lệnh từ Redis (bộ xử lý hàng đợi control plane).
3. Runner lấy credential từ backend package/bundle, không cần DB trực tiếp trên Windows.
4. Runner chọn slot trống.
5. Runner copy template sạch sang slot nếu cần.
6. Runner ghi credential runtime cho slot.
7. Worker gọi MT5 bằng direct credential.
8. IPC ready.
9. Verify đúng login/server.
10. Bot chuyển sang running/listening.

Log đúng nên có dạng:

```text
direct_init=True
initialize_attempt_start ... mode=direct_credentials has_login=True has_password=True server=DBGMarkets-Live
```

## Checklist trước khi go-live

Template:

```text
MT5 template mở được trong Session 1
Không còn popup Open an Account
Broker server đã có trong danh sách server
Algo Trading đã bật
Chart/layout/EA đã chuẩn
Không dùng template làm slot user thật
```

Slots:

```text
slot_01..slot_10 có terminal64.exe
slot_01..slot_10 có Config/servers.dat
slot_01..slot_10 không có accounts.dat sau sync template
không còn lock stale trong runner/app/storage/slot_terminal_locks
```

Runner:

```text
CntxRunnerCluster running
CntxInteractiveVerificationGuard running trong Session 1
runner online trên backend
available_bots có gsalgovip
commands queue không kẹt lệnh cũ
```

## Lệnh kiểm nhanh

Kiểm process MT5/runner:

```powershell
Get-CimInstance Win32_Process |
  Where-Object {
    $_.Name -in @('python.exe','pythonw.exe','terminal64.exe') -and
    ($_.CommandLine -match 'runner|hethongwindownsmt5|terminal64')
  } |
  Select-Object ProcessId,ParentProcessId,Name,SessionId,CommandLine |
  Format-List
```

Kiểm stale lock:

```powershell
Get-ChildItem .\runner\app\storage\slot_terminal_locks -File -ErrorAction SilentlyContinue |
  ForEach-Object {
    $raw = Get-Content -LiteralPath $_.FullName -Raw
    $j = $raw | ConvertFrom-Json
    [pscustomobject]@{
      Name = $_.Name
      OwnerPid = $j.pid
      OwnerAlive = [bool](Get-Process -Id $j.pid -ErrorAction SilentlyContinue)
    }
  }
```

Kiểm log slot mới nhất:

```powershell
Get-Content .\runner\logs\slots\slot_02.log -Tail 120
Get-Content .\runner\logs\accounts\5205028.log -Tail 120
```

Compile nhanh sau khi sửa runtime:

```powershell
.\.venv\Scripts\python.exe -m py_compile `
  runner\app\worker\bot_runner\mt5_core.py `
  runner\app\worker\bot_runner\run_main_flow\orchestrator.py
```

## Khi còn popup thì đọc theo thứ tự này

1. Nếu log là `direct_init=False`, lỗi nằm ở code path initialize. Không được để path-only cho user start bot.
2. Nếu `has_login=False` hoặc `has_password=False`, lỗi nằm ở credential flow từ backend/package/bundle sang worker.
3. Nếu `direct_init=True` nhưng vẫn popup, kiểm `server` có đúng broker server trong `servers.dat` không.
4. Nếu worker tắt nhanh mà MT5 chưa ready, kiểm timeout, slot lock stale, và process slot terminal còn sống không.
5. Nếu có nhiều command START/STOP liên tục, dọn lệnh cũ trên backend trước khi test lại.

## Những thứ không nên làm

```text
Không copy accounts.dat từ template sang slot.
Không lưu tài khoản user thật trong template.
Không sửa payload START_BOT để nhét password nếu contract backend đang dùng package/bundle.
Không để trống `REDIS_URL` nếu expect runner nhận command (xem `AGENTS.md`).
Không dùng automation click popup làm luồng chính.
Không để path-only init cho user start bot.
Không kill terminal64.exe toàn máy; chỉ kill đúng terminal của slot cần dọn.
```

## File code liên quan

```text
runner/app/worker/bot_runner/mt5_core.py
runner/app/worker/bot_runner/run_main_flow/orchestrator.py
runner/runtime_launcher/launcher.py
runner/slot_manager/manager.py
runner/mt5_adapter/worker_managed.py
tools/sync_mt5_template_to_slots.ps1
```

Ghi nhớ ngắn: template sạch, slot riêng, credential từ backend, direct initialize, không popup UI.

