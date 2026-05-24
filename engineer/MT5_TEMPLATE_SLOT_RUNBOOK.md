# MT5 Template & Slot Runbook

Runbook nay la quy trinh bat buoc cho agent/engineer khi chuan bi node Windows MT5 moi, sua template, hoac dong bo slot. Muc tieu: backend gui signal, Windows runner chi la MT5 executor qua EA bridge.

## 0. Nguyen tac bat buoc

- Template chi la nguon clone slot, khong chay user that trong template.
- Khong dang nhap tai khoan user that vao `engineer/templates/templates`.
- Khong bat bot trong template.
- Khong copy `accounts.dat` tu template sang slot.
- Khong in/log/commit password, `BACKEND_API_KEY`, `REDIS_PASSWORD`, account password.
- Khong sua/xoa/copy slot khi dang co `terminal64.exe` cua slot do chay, tru khi user xac nhan dung phien test.
- Khong dung automation click popup lam luong chinh. Popup la trieu chung template/broker chua san sang.
- Lenh runner phai di qua Redis theo AGENTS.md; HTTPS chi dung API/heartbeat/event.

## 1. Cau truc dung

```text
engineer/templates/templates        # MT5 golden template
engineer/slots/slot_01..slot_10     # MT5 runtime slots
runner/app/storage                  # local runtime state
```

Template bat buoc co:

```text
engineer/templates/templates/terminal64.exe
engineer/templates/templates/Config/servers.dat
```

Slot duoc clone/sync tu template khi cold start. User credential duoc runner inject runtime tu backend, khong nam co dinh trong template.

## 2. Khi mo server/node moi

1. Pull code ve node moi.
2. Tao/cap nhat `.env` tu `runner/config/live_backend.env.example`.
3. Kiem tra cac key quan trong:

```env
RUNNER_TRANSPORT=redis_queue
RUNNER_COMMAND_TRANSPORT=redis_queue
RUNNER_TEMPLATES_ROOT=engineer/templates/templates
TEMPLATES_ROOT=engineer/templates/templates
RUNNER_SLOTS_ROOT=engineer/slots
RUNNER_KILL_SLOT_TERMINAL_ON_STOP=1
RUNNER_KILL_SLOT_TERMINAL_BEFORE_START=0
MT5_ACTIVE_OBSERVATION_UI_ENABLED=0
MT5_WARM_OBSERVATION_UI_ENABLED=0
MT5_CHART_MAX_BARS=500
MT5_WARM_CHART_MAX_BARS=100
MT5_ALLOW_DLL_IMPORT=0
HOT_SWAP_ZERO_DISK=1
RUNNER_EA_BRIDGE_SNAPSHOT_SEC=5
RUNNER_EA_BRIDGE_HEARTBEAT_STALE_SEC=15
RUNNER_EA_BRIDGE_REQUEST_TIMEOUT_SEC=5
```

4. Chuan bi broker/server list trong template mot lan:

```powershell
.\engineer\prepare_template_first_run.ps1 -Server "Exness-MT5Trial17"
```

Hoac mo template thu cong bang portable mode, search/chon broker server, doi MT5 tai xong `servers.dat`, dong popup `Open an Account`, roi thoat MT5.

5. Bootstrap slot va service:

```powershell
.\scripts\bootstrap_new_node.ps1 -SlotCount 10
```

## 3. Template broker popup/Open Account

Neu slot/user vua bat ma MT5 hien popup `Open an Account`, nghi theo thu tu:

1. Template chua co server list dung.
2. `Config/servers.dat` thieu/sai broker.
3. `RUNNER_TEMPLATES_ROOT`/`TEMPLATES_ROOT` tro sai thu muc.
4. Slot dang dung runtime cu, chua cold start lai tu template sach.

Xu ly dung:

```powershell
Get-CimInstance Win32_Process -Filter "name='terminal64.exe'" |
  Select-Object ProcessId,ExecutablePath
```

- Neu co terminal slot dang chay: dung dung slot do truoc khi sync/reset.
- Neu khong co terminal: chuan bi lai template, sync/bootstrap lai slot.

Khong xu ly bang cach luu user credential trong template.

## 4. Executor-only MT5 profile

Voi kien truc TradingView webhook -> Backend SaaS -> Redis -> Windows runner -> EA bridge -> MT5, MT5 khong can chart/indicator nang.

Gia tri product mong doi:

```ini
MaxBars=500
ChartHistory=0
ChartData=0
PreloadCharts=0
NewsEnable=0
SoundEnable=0
NotificationsEnable=0
EnableOpenCL=0
Services=0
AllowDllImport=0
ExpertsEnable=1
AllowLiveTrading=1
```

Giu lai:

- `ExpertsEnable=1`
- `AllowLiveTrading=1`
- EA bridge `.ex5`
- preset `CNTX_EABridge_Lab.set`
- 1 chart toi thieu de attach EA bridge

Khong can:

- Nhieu chart mac dinh.
- Indicator/template `.tpl` mac dinh.
- News, sound, notification, OpenCL.
- DLL import, tru khi co EA tuong lai yeu cau va da review.
- Local Python bot logic thu tuyen neu backend da so huu signal.

## 5. Khi can dong bo template xuong slots

Chi sync khi khong co MT5 slot/template terminal dang chay:

```powershell
Get-CimInstance Win32_Process -Filter "name='terminal64.exe'" |
  Select-Object ProcessId,ExecutablePath
```

Neu output co duong dan duoi `engineer/slots`, dung lai va xac minh active job truoc.

Sync:

```powershell
.\tools\sync_mt5_template_to_slots.ps1 -RepoRoot C:\cntx-labs
```

Luu y:

- Script khong copy `accounts.dat` mac dinh.
- EA bridge source `.mq5` chi nam trong `labs`; slot production chi nhan `CNTX_EABridge_Lab.ex5`.
- Neu chi can deploy EA bridge moi, dung `.\tools\deploy_ea_bridge_to_slots.ps1 -RepoRoot C:\cntx-labs` thay vi sync ca template.
- Khong sync khi user/bot dang active.
- Backup se nam trong `runtime_backups`.

## 6. Kiem tra sau bootstrap/sync

Service:

```powershell
Get-Service CntxRunnerCluster
```

Terminal slot:

```powershell
Get-CimInstance Win32_Process -Filter "name='terminal64.exe'" |
  Select-Object ProcessId,ExecutablePath
```

Active jobs:

```powershell
Get-ChildItem runner\app\storage\active_jobs -ErrorAction SilentlyContinue
```

Slot registry:

```powershell
Get-Content runner\app\storage\slot_registry\slot_02.json -Raw | ConvertFrom-Json
```

Config spot-check:

```powershell
Select-String -Path engineer\templates\templates\Config\*.ini -Pattern "MaxBars|ChartHistory|ChartData|AllowDllImport|ExpertsEnable|AllowLiveTrading"
```

Ky vong:

```text
CntxRunnerCluster Running
No unexpected terminal64.exe
active_jobs empty when idle
slots READY when idle
MaxBars=500
ChartHistory=0
ChartData=0
AllowDllImport=0
ExpertsEnable=1
AllowLiveTrading=1
```

## 7. Khi user/test dang active

Truoc khi dung/don slot:

1. Kiem tra terminal path.
2. Kiem tra `active_jobs`.
3. Kiem tra EA bridge heartbeat/positions neu co.
4. Noi ro voi user: dung local runner/MT5 khong dong lenh broker thu cong.
5. Chi dung dung PID/path cua slot do, khong kill tat ca terminal.

Mau kiem tra heartbeat:

```powershell
Get-Content engineer\slots\slot_02\MQL5\Files\CNTXBridge\runner-win-01_slot_02\heartbeat.json -Raw |
  ConvertFrom-Json
```

Heartbeat phai duoc EA cap nhat lien tuc. Neu `heartbeat.json` cu hon `RUNNER_EA_BRIDGE_HEARTBEAT_STALE_SEC`, runner coi EA bridge khong san sang va recovery se dua slot ve luong khoi phuc MT5/EA.

Neu co positions mo, can thong bao ro: positions van nam tren broker neu khong co lenh close rieng.

## 8. File code lien quan

Template/sync/cau hinh MT5:

```text
runner/app/worker/mt5_surgeon.py
tools/sync_mt5_template_to_slots.ps1
engineer/prepare_template_first_run.ps1
scripts/bootstrap_new_node.ps1
```

Luon doc cac diem nay truoc khi sua:

```text
runner/app/worker/mt5_surgeon.py          # write_config_ini, patch_terminal_ini, template sync
runner/app/worker/bot_runner/run_main_flow/orchestrator.py
runner/app/shared/config.py               # TEMPLATES_ROOT, SLOTS_ROOT, executor env
runner/config/live_backend.env.example    # env chuan de scale node
```

Test lien quan:

```powershell
.\.venv\Scripts\python.exe -m unittest tests.test_mt5_executor_only_config tests.test_ea_bridge_ready
```

## 9. Checklist truoc khi ket luan "node san sang"

- [ ] `.env` dung runner id/node id, khong copy id node khac.
- [ ] Redis tunnel/Redis URL thong.
- [ ] `TEMPLATES_ROOT` ton tai va co `terminal64.exe`.
- [ ] `Config/servers.dat` ton tai trong template.
- [ ] Template khong co user credential co dinh.
- [ ] Slots khong co `accounts.dat` khi idle.
- [ ] Chart profile chi con toi thieu can cho EA bridge.
- [ ] `AllowDllImport=0`, `ExpertsEnable=1`, `AllowLiveTrading=1`.
- [ ] `CntxRunnerCluster` Running.
- [ ] Khong co active job/terminal mo coi.
- [ ] Backend thay node online va slot READY.
