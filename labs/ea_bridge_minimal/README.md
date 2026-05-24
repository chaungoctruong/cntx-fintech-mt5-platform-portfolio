# CNTX EA Bridge — lab tối giản

**Phân loại:** thử nghiệm độc lập trong `labs/ea_bridge_minimal/`. **Không** thay [AGENTS.md](../../AGENTS.md) (lệnh + verification vẫn chỉ qua Redis ở runner production). **Không** sửa Redis/backend thật; **không** đặt lệnh giao dịch thật từ lab. Nếu không cần, có thể xóa cả thư mục lab — không ảnh hưởng core runner nếu chưa gắn vào slot.

**Tài liệu sản phẩm:** [README.md](../../README.md) · [docs/DOCS_INDEX.md](../../docs/DOCS_INDEX.md) · adapter: [runner/mt5_adapter/README.md](../../runner/mt5_adapter/README.md).

## Mục tiêu

- EA chạy trong MT5 và ghi heartbeat.  
- Tool bên ngoài gửi file request vào `MQL5\Files\CNTXBridge\<bridge_id>`.  
- EA đọc request và ghi response.  
- Giai đoạn đầu: lệnh `PING` và `SYNC_STATE`.

## Vì sao phù hợp nhiều server

- Không hardcode account, password, server, IP.  
- Mỗi slot có thư mục bridge riêng theo `slot_path`.  
- Cài đặt chủ yếu là copy một EA vào template/slot.  
- Python client chỉ cần `slot_path` và `bridge_id`.

## Cấu trúc thư mục

```text
labs/ea_bridge_minimal/
  mql5/Experts/CNTX/CNTX_EABridge_Lab.mq5
  mql5/Experts/CNTX/CNTX_EABridge_Lab.ex5
  python/cntx_ea_bridge_client.py
  tools/Install-EABridgeToSlot.ps1
  tools/Start-EABridgeSlot.ps1
```

Production rule: keep `.mq5` source in `labs` only. Slots should receive
`CNTX_EABridge_Lab.ex5` only, so MT5 does not spawn MetaEditor on startup.

## Cài vào slot thử nghiệm

Nên dùng **slot rác** (ví dụ `slot_10`). Các lệnh dưới đây giả định PowerShell đang ở **thư mục gốc repo** `hethongwindownsmt5` (đường dẫn tương đối `.\engineer\slots\...`).

```powershell
Set-Location <đường-dẫn-gốc-repo-hethongwindownsmt5>
powershell -ExecutionPolicy Bypass -File .\labs\ea_bridge_minimal\tools\Install-EABridgeToSlot.ps1 `
  -SlotPath .\engineer\slots\slot_10 `
  -BridgeId runner-win-test-01_slot_10
```

Mở MT5 slot đó bằng startup config của lab:

```powershell
powershell -ExecutionPolicy Bypass -File .\labs\ea_bridge_minimal\tools\Start-EABridgeSlot.ps1 `
  -SlotPath .\engineer\slots\slot_10 `
  -BridgeId runner-win-test-01_slot_10 `
  -Symbol EURUSD.G `
  -Period H1
```

Không cần nhập password vào EA cho các bước lab trên.

## Kiểm tra heartbeat

```powershell
python .\labs\ea_bridge_minimal\python\cntx_ea_bridge_client.py `
  --slot-path .\engineer\slots\slot_10 `
  --bridge-id runner-win-test-01_slot_10 `
  heartbeat
```

## Kiểm tra PING

```powershell
python .\labs\ea_bridge_minimal\python\cntx_ea_bridge_client.py `
  --slot-path .\engineer\slots\slot_10 `
  --bridge-id runner-win-test-01_slot_10 `
  request --command PING
```

## Kiểm tra SYNC_STATE

```powershell
python .\labs\ea_bridge_minimal\python\cntx_ea_bridge_client.py `
  --slot-path .\engineer\slots\slot_10 `
  --bridge-id runner-win-test-01_slot_10 `
  request --command SYNC_STATE
```

## Gỡ lab khỏi slot

```powershell
Remove-Item .\engineer\slots\slot_10\MQL5\Experts\CNTX\CNTX_EABridge_Lab.ex5 -Force -ErrorAction SilentlyContinue
Remove-Item .\engineer\slots\slot_10\MQL5\Experts\CNTX\CNTX_EABridge_Lab.mq5 -Force -ErrorAction SilentlyContinue
Remove-Item .\engineer\slots\slot_10\MQL5\Files\CNTXBridge\runner-win-test-01_slot_10 -Recurse -Force -ErrorAction SilentlyContinue
```

## Ghi chú tích hợp sản phẩm

Khi heartbeat và `SYNC_STATE` ổn định, mới tích hợp sâu vào [runner/mt5_adapter](../../runner/mt5_adapter/README.md). Lệnh điều khiển production vẫn phải đi qua **Redis** và các lớp **risk guard / idempotency** — lab này cố ý **nhỏ** để debug nhanh, không thay runbook go-live.
