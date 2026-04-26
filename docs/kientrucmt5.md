# Kien Truc MT5 Cho Windows Runner

Tai lieu nay ghi lai bai hoc thuc chien khi xay Windows MT5 runner cho Spider AI. Muc tieu la giup lan sau build lai ha tang khong bi ket o phan MT5, khong di lai cac huong sai da ton nhieu thoi gian debug.

Pham vi: Windows execution-plane trong `C:\hethongspider\spider-windows`.

## 1. Ket Luan Goc

MT5 khong nen duoc xem nhu mot API server on dinh. MT5 la mot ung dung desktop co UI, file lock, LiveUpdate, terminal log, session Windows, cache rieng, va co the treo IPC Python du terminal dang login thanh cong.

Thiet ke dung:

- Linux la control plane.
- Windows la execution plane.
- Moi account dung mot slot rieng.
- Moi slot co mot `terminal64.exe` rieng.
- MT5 chay trong interactive Windows session, khong chay truc tiep tu Session 0.
- Verify account bang terminal log mac dinh, khong dung Python `mt5.initialize()` lam hot path.
- Bot chi duoc START sau khi account da VERIFIED.

## 2. Ban Ve Tong Quan

```text
Mini App
  |
  v
Linux backend
  - nhan account/server/password
  - luu credential an toan
  - tao verification job
  - enqueue Redis
  |
  v
Redis queue
  mt5:runner:{runner_id}:verification
  mt5:runner:{runner_id}:commands
  |
  v
Windows node_control
  - consume verification/command
  - giu state slot
  - callback ket qua ve Linux
  |
  v
Warm guard / interactive worker trong Session 2
  |
  v
Slot MT5 rieng
  engineer/slots/slot_01/terminal64.exe
  engineer/slots/slot_02/terminal64.exe
  ...
```

## 3. Template Va Slot

### Template la gi

Template la ban MT5 Exness sach da cai dat san:

```text
engineer/templates/templates/
```

Template nen co:

- `terminal64.exe`
- config MT5 co san broker Exness
- symbol/chart can thiet
- khong co user account active bat buoc
- khong chua secret that trong repo

### Slot la gi

Slot la ban copy rieng tu template:

```text
engineer/slots/slot_01/
engineer/slots/slot_02/
...
engineer/slots/slot_10/
```

Moi slot phai doc lap vi MT5 lock file runtime. Khong duoc cho 2 account dung chung mot folder terminal.

### Nguyen tac quan trong

- Chi sync/copy template khi terminal cua slot da tat.
- Neu `terminal64.exe` dang mo thi copy template de gap loi `WinError 32 file in use`.
- Khi user dang chay bot, khong duoc overwrite slot.
- Khi rebuild, kill dung runner-owned MT5 trong `engineer/slots`, khong kill MT5 ngoai he thong.

## 4. Session Windows

MT5 phai chay trong interactive session, hien tai la Session 2.

Dung:

```powershell
cd C:\hethongspider\spider-windows
powershell -NoProfile -ExecutionPolicy Bypass -File .\runner\OPEN_15_SLOTS_INTERACTIVE.ps1 -Slots 10
python -m runner.app.warm_pool_report --slots 10
```

Khong dung:

```text
NSSM service / Session 0 truc tiep launch terminal64.exe
```

Ly do: MT5 la desktop app, Session 0 khong co interactive desktop day du. Python MT5 IPC va UI state rat de loi neu launch sai session.

## 5. Verification Account Dung Cach

### Huong sai da tung gay loi

Flow cu:

```text
Windows verify
  -> mt5.initialize(path=...)
  -> mt5.login(...)
  -> account_info()
```

Van de:

- `mt5.initialize()` co the treo IPC.
- Terminal UI dang login thanh cong nhung Python IPC van timeout.
- User thay "MT5 chua phan hoi xac minh" du account dung.
- Debug de nham la sai password/server.

### Huong dung hien tai

Flow moi:

```text
Windows verify
  -> prepare slot config/common
  -> launch terminal64.exe trong Session 2
  -> doc terminal log tu offset hien tai
  -> tim dong authorized/auth failed
  -> callback Linux
```

Code map:

```text
runner/control_plane/verification.py
runner/app/worker/mt5_surgeon.py
runner/app/interactive_verification_worker.py
runner/app/interactive_verification_handoff.py
```

Logic chinh:

```python
status, line, elapsed_ms = _wait_for_terminal_login_log(
    slot_dir=slot_dir,
    login=login,
    server=server,
    offset=log_offset,
    timeout_sec=log_timeout_value,
)

if status == "authorized":
    payload["verified"] = True
    payload["reason"] = "ok"
    payload["verification_method"] = "terminal_log"
    return payload

if status == "auth_failed":
    payload["reason"] = "login_returned_false"
    payload["verification_method"] = "terminal_log"
    return payload

payload["reason"] = "terminal_log_verification_timeout"
payload["verification_method"] = "terminal_log"
return payload
```

Quan trong: `_wait_for_terminal_login_log()` phai doc them mot lan tai deadline, vi MT5 co the flush log dung sat thoi diem timeout.

```python
final_text = _read_terminal_log_since(slot_dir, offset) or last_text
status, line = _classify_terminal_login_log(final_text, login=login, server=server)
return status, line, int((time.monotonic() - started) * 1000)
```

Quan trong hon: offset doc log phai chiu duoc truong hop MT5 recreate/truncate daily log sau cleanup/relaunch.

Bug da gap:

```text
job 95
terminal_log_offset=73818
MT5 cleanup/relaunch tao file log moi nho hon offset cu
MT5 ghi authorized luc 19:08:49
reader van seek(73818) nen bo lo dong authorized
ket qua sai: terminal_log_verification_timeout
```

Rule fix:

```python
size = path.stat().st_size
if offset > size:
    offset = 0
```

Day la fix an toan vi chi ap dung khi file log hien tai nho hon offset da ghi nhan. Khong fake ket qua, van can dong `authorized on <server>` hoac `authorization failed` dung login.

## 6. Phan Biet Loi Dung/Sai

| Evidence | Ket luan | UI nen bao |
|---|---|---|
| Log co `authorized on <server>` dung login | VERIFIED | Ket noi thanh cong |
| Log co `authorization failed` dung login | Sai credential/server | Kiem tra tai khoan, mat khau, server |
| Log khong co auth/auth-fail | MT5/slot/template cham hoac loi | MT5 phan hoi cham, thu lai sau |
| Auth xuat hien sau khi callback timeout | Timeout/parser policy issue | Khong duoc ket luan sai mat khau |

Nguyen tac: timeout khong phai bang chung sai password.

## 7. Timeout Muc Tieu

Muc tieu user experience:

- UI phan hoi pending nhanh tu Linux trong 1-2 giay.
- Neu slot khoe, Windows verify thuong 3-10 giay.
- Lan dau sau template rebuild/LiveUpdate co the gan 20 giay.
- Neu hon 20 giay, phai dieu tra slot/template/terminal, khong do loi user.

Default nen giu:

```text
RUNNER_VERIFICATION_TERMINAL_LOG_TIMEOUT_SEC=20
RUNNER_VERIFICATION_SUBPROCESS_TIMEOUT_SEC >= terminal_log_timeout + 6
```

Doc terminal log tren Windows phai dung shared-read (`FILE_SHARE_READ |
FILE_SHARE_WRITE | FILE_SHARE_DELETE`). Trong luc MT5 dang ghi log, cach doc
file thong thuong co the gap `WinError 32` va tra rong, dan toi bo sot dong
`authorized`. Khong fallback mac dinh sang Python MT5 API sau log timeout vi IPC
co the treo du terminal da dang nhap thanh cong.

## 8. START/STOP Bot

START bot khong duoc chay neu account chua verified.

Dung:

```text
account verification = VERIFIED
slot state = READY
Linux scheduler bind account -> runner/slot
Windows START_BOT hydrate package
Windows start worker trong slot do
Windows emit BOT_STARTED
```

STOP dung:

```text
Windows stop worker
clear active job
giữ MT5 warm neu policy cho phep
slot ve READY
emit BOT_STOPPED
```

Khong duoc:

- START khi verification dang pending.
- START tren slot dang DEGRADED/BROKEN.
- START neu sticky binding Linux va Windows lech nhau.

## 9. Warm Guard Va Recovery

Warm guard co nhiem vu giu 10 slot song:

```powershell
cd C:\hethongspider\spider-windows
powershell -NoProfile -ExecutionPolicy Bypass -File .\runner\LAUNCH_DEMO_WARM_GUARD_10_SLOTS.ps1
python -m runner.app.warm_pool_report --slots 10
```

Acceptance:

```json
{
  "running_slots": 10,
  "missing_slots": [],
  "out_of_policy_slots": [],
  "ready_slots": 10,
  "degraded_slots": 0,
  "broken_slots": 0
}
```

Neu slot sap:

1. Kiem tra slot nao mat process.
2. Chi recover slot do.
3. Khong restart toan bo node neu khong can.
4. Khong dong slot khac dang chay bot.

## 10. Checklist Build Lai Tu Dau

1. Cai MT5 Exness thu cong mot lan.
2. Mo MT5 thu cong va confirm broker/server Exness login nhanh.
3. Dong MT5.
4. Copy terminal sach thanh:

```text
engineer/templates/templates/
```

5. Tat tat ca runner-owned MT5 trong `engineer/slots`.
6. Sync template sang `slot_01..slot_10`.
7. Mo 10 slot trong interactive Session 2.
8. Chay:

```powershell
python -m runner.app.warm_pool_report --slots 10
python -m runner.tools.runner_metrics_report
```

9. Test 1 verification valid.
10. Test 1 verification invalid.
11. Chi khi verified OK moi test START/STOP canary.

## 11. Lenh Debug An Toan

Tim job verification moi nhat:

```powershell
Get-ChildItem runner\app\storage\control_plane\verifications -Filter *.json |
  Sort-Object {[int]$_.BaseName} -Descending |
  Select-Object -First 5
```

Kiem tra terminal log:

```powershell
Select-String -Path engineer\slots\slot_01\logs\$(Get-Date -Format yyyyMMdd).log `
  -Pattern "authorized on|authorization failed|Invalid account|LiveUpdate"
```

Kiem tra warm pool:

```powershell
python -m runner.app.warm_pool_report --slots 10
```

Kiem tra metrics:

```powershell
python -m runner.tools.runner_metrics_report
```

Compile/test nhanh:

```powershell
python -m compileall -q runner tests
python -m unittest tests.test_control_plane_integration.VerificationBootstrapTests tests.test_verification_surface tests.test_warm_slot_guard -v
```

Full test:

```powershell
python -m unittest discover -s tests -p "test_*.py" -v
```

## 12. Nhung Dieu Khong Duoc Lam

- Khong log password MT5.
- Khong in `.env`.
- Khong push logs/runtime storage len GitHub.
- Khong pass password qua command line cua `terminal64.exe`.
- Khong clear Redis/DB de sua loi MT5 timeout.
- Khong kill MT5 ngoai `C:\hethongspider`.
- Khong copy template len slot dang co terminal chay.
- Khong dung manual screenshot UI lam source of truth.
- Khong ket luan sai password neu chua thay auth failure trong terminal log.

## 13. Bai Hoc Thuc Te

Loi kho nhat khong nam o Linux hay Mini App. Loi nam o cho Windows runner dung Python MT5 IPC nhu mot API dong bo. Thuc te MT5 login tay rat nhanh, terminal log co dong authorized, nhung Python `mt5.initialize()` van co the treo. Vi vay:

- Doc terminal log la cach gan voi hanh vi MT5 that nhat.
- Warm slot phai nam trong interactive Session 2.
- Template phai sach va broker-ready.
- Timeout phai du cho LiveUpdate dau tien.
- UI phai two-phase: nhan yeu cau nhanh, verify nen, cap nhat ket qua sau.

Neu lam dung cac nguyen tac nay, user co cam giac dang nhap muot hon, trong khi bot van an toan vi chi START sau khi Windows callback VERIFIED.

## 14. Toi Uu Latency An Toan

Nhung toi uu nen lam truoc:

- Warm guard wake poll cho verification request: `0.1s`.
- Control-plane poll response file tu interactive worker: `0.05s`.
- Giu terminal-log verification lam default.
- Giu cleanup slot truoc verify neu chua co guard chac chan slot sach.

Nhung toi uu chua nen lam khi chua co benchmark va test soak:

- Persistent verification worker song san.
- Skip cleanup slot rong rai.
- Dua Python `mt5.initialize()` tro lai hot path.

Ly do: cac thay doi lon co the giam 1-2 giay nhung tang rui ro file lock, stale account config, worker stuck, credential nam trong RAM lau hon, hoac verify nham slot.
