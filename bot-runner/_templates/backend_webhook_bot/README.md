# Backend Webhook Bot Template

Template này dùng để tạo bot mới cho luồng:

```text
TradingView webhook -> Linux backend -> Windows runner -> MT5 slot
```

Windows không nhận webhook TradingView trực tiếp và không giữ logic trade chính. Windows chỉ báo bot catalog cho backend, mở MT5 slot khi user bật bot, rồi execute lệnh mà backend gửi xuống.

## 1. Tạo bot mới từ template

Copy thư mục này:

```powershell
C:\hatang\bot-runner\_templates\backend_webhook_bot
```

sang thư mục bot mới:

```powershell
C:\hatang\bot-runner\<bot_code>
```

Ví dụ:

```powershell
C:\hatang\bot-runner\mybotvip
```

Bot mới phải là thư mục con trực tiếp của `bot-runner`. Không đặt lồng thêm cấp thư mục khác.

## 2. File bắt buộc sửa

### `bot_manifest.template.json`

Đổi tên file này thành:

```text
bot_manifest.json
```

Sau đó sửa các field chính:

```json
{
  "bot_id": "mybotvip",
  "bot_code": "mybotvip",
  "bot_name": "My Bot VIP",
  "version": "0.1.0",
  "runtime_language": "python",
  "entrypoint": "app.runner_impl:run",
  "config_path": "config/default.json",
  "profile_class": "normal",
  "bot_type": "backend_webhook_signal",
  "execution_owner": "linux_backend",
  "windows_role": "mt5_executor_only",
  "tradingview_webhook_owner": "linux",
  "requires_executor_slot": true,
  "strategy_tags": ["tradingview", "backend-owned"],
  "resource_hints": {
    "windows_runtime": false,
    "mt5_launch_required_for_catalog": false,
    "webhook_server_on_windows": false,
    "bot_type": "backend_webhook_signal",
    "execution_owner": "linux_backend",
    "windows_role": "mt5_executor_only",
    "requires_executor_slot": true
  }
}
```

Quan trọng:

- `bot_id` và `bot_code` phải trùng với bot code bên Linux backend.
- Nếu backend dùng code `gsalgovip` thì Windows cũng phải là `gsalgovip`.
- `windows_role` nên là `mt5_executor_only` để Windows giữ vai trò executor MT5.
- `requires_executor_slot` phải là `true` nếu user bật bot cần mở slot MT5.
- Không đổi payload command/backend ở Windows. Backend gửi gì thì Windows nhận đúng contract đó.

### `VERSION`

Sửa version cho khớp bản bot đang publish bên backend.

Ví dụ:

```text
0.1.0
```

### `config/default.json`

Sửa metadata an toàn cho Windows catalog.

Ví dụ:

```json
{
  "bot_id": "mybotvip",
  "execution_owner": "linux_backend",
  "windows_role": "mt5_executor_only",
  "trading_enabled_on_windows": false
}
```

Không để account, password, API key, DB URL, Redis URL, MT5 path hoặc secret trong file này.

### `config/schema.json`

Sửa schema nếu `config/default.json` có field khác. Với bot backend-owned thông thường chỉ cần giữ schema đơn giản, không thêm state phức tạp.

Nếu đổi `windows_role` trong `default.json` sang `mt5_executor_only`, schema cũng nên cho phép đúng giá trị đó.

### `app/runner_impl.py`

Mặc định không sửa file này.

Với bot `backend_webhook_signal`, file này nên giữ vai trò defensive stub. Không đưa logic TradingView, logic đặt lệnh, secret hay kết nối DB vào đây. Logic trade nằm ở Linux backend; Windows nhận lệnh execution qua runner/control-plane.

Chỉ sửa `runner_impl.py` nếu sau này bot được chuyển rõ ràng sang Windows-owned runtime bot, và khi đó phải bật cấu hình riêng như `RUNNER_ENABLE_LOCAL_BOT_TRADING=1`.

## 3. Điều kiện bên Linux backend

Bên backend phải có bot cùng `bot_code`.

Ví dụ Windows khai báo:

```json
"bot_code": "mybotvip"
```

thì backend cũng phải tạo catalog/deployment bằng đúng code:

```text
mybotvip
```

Backend sẽ chịu trách nhiệm:

- nhận webhook TradingView;
- validate user/deployment/account;
- map symbol nếu broker có suffix như `EURUSD.G`;
- tính lot, SL, TP theo policy backend;
- gửi `START_BOT`, `PLACE_ORDER`, `CLOSE_ORDER` xuống Windows runner.

Windows chịu trách nhiệm:

- báo `available_bots`;
- mở MT5 slot khi user bật bot;
- giữ slot đúng account/deployment;
- execute lệnh MT5 mà backend gửi xuống.

## 4. Sau khi tạo bot mới

Restart Windows runner để chắc chắn catalog được load lại:

```powershell
Restart-Service CntxRunnerCluster
```

Sau đó đợi heartbeat/registration gửi lên backend.

Kiểm tra kỳ vọng bên backend:

```text
runner-win-test-01 online
available_bots có <bot_code>
bot_catalog có <bot_code>
```

Nếu không thấy bot:

- kiểm tra bot nằm đúng `C:\hatang\bot-runner\<bot_code>`;
- kiểm tra có file `bot_manifest.json`, không phải `bot_manifest.template.json`;
- kiểm tra JSON hợp lệ, không thừa dấu phẩy;
- kiểm tra `RUNNER_BOT_CATALOG_ENABLED=1`;
- restart lại `CntxRunnerCluster`.

## 5. Checklist nhanh

Trước khi go live bot mới:

- Bot nằm đúng thư mục con trực tiếp của `bot-runner`.
- `bot_manifest.json` tồn tại.
- `bot_id`/`bot_code` trùng backend.
- `bot_type=backend_webhook_signal`.
- `execution_owner=linux_backend`.
- `windows_role=mt5_executor_only`.
- `requires_executor_slot=true`.
- Không có secret trong `bot-runner`.
- Không có webhook server trên Windows.
- `app/runner_impl.py` vẫn là stub an toàn.
- Backend thấy bot trong `available_bots`.
- User bật bot thì backend gửi START_BOT, Windows mở MT5 slot.
- TradingView alert đi vào Linux backend, không đi vào Windows.
