# Runner Operations

## Muc tieu
Tai lieu nay dung de van hanh runner an toan tren may Windows cho he thong bot live.

## Kien truc chay
- `SpiderGateway`: chay bang NSSM, nhiem vu la lang nghe Redis 24/24.
- `SpiderOrchestrator`: chay bang Scheduled Task + `watchdog.py --mode orchestrator` trong user session.
- Worker/MT5: chi duoc mo khi co `start_bot` hoac `prepare_account`.
- Khong duoc chay MT5 bang NSSM.

## File can dung
- [01_BAT_CHINH_BAM_FILE_NAY.bat](C:/he_thong_spider/spider/spider/runner/01_BAT_CHINH_BAM_FILE_NAY.bat)
  Dung de bat toan he thong.
- [02_CHI_DUNG_KHI_FIX_GATEWAY.bat](C:/he_thong_spider/spider/spider/runner/02_CHI_DUNG_KHI_FIX_GATEWAY.bat)
  Dung de quan ly service `SpiderGateway`.
- [03_CHI_DUNG_KHI_FIX_ORCHESTRATOR.bat](C:/he_thong_spider/spider/spider/runner/03_CHI_DUNG_KHI_FIX_ORCHESTRATOR.bat)
  Dung de cai/cap nhat/chay Scheduled Task `SpiderOrchestrator`.
- [04_CAP_NHAT_CODE_KHONG_RESTART.bat](C:/he_thong_spider/spider/spider/runner/04_CAP_NHAT_CODE_KHONG_RESTART.bat)
  Dung de cap nhat code ma khong restart he thong ngay.

## Cach bat he thong
1. Dang nhap Windows bang tai khoan van hanh dung session MT5.
2. Chay [01_BAT_CHINH_BAM_FILE_NAY.bat](C:/he_thong_spider/spider/spider/runner/01_BAT_CHINH_BAM_FILE_NAY.bat).
3. Kiem tra `SpiderGateway` dang `Running`.
4. Kiem tra `SpiderOrchestrator` dang `Running`.
5. Khong mo MT5 san. MT5 se tu mo khi user bat bot.

## Kiem tra nhanh
### Gateway
- Lenh:
```bat
sc query SpiderGateway
```
- Ky vong: `STATE = RUNNING`

### Orchestrator
- Lenh:
```bat
schtasks /Query /TN SpiderOrchestrator /V /FO LIST
```
- Ky vong: `Status: Running`

### Log chinh
- [logs/gateway.log](C:/he_thong_spider/spider/spider/runner/logs/gateway.log)
- [logs/orchestrator.log](C:/he_thong_spider/spider/spider/runner/logs/orchestrator.log)
- [logs/accounts](C:/he_thong_spider/spider/spider/runner/logs/accounts)
- [logs/errors/central_errors.log](C:/he_thong_spider/spider/spider/runner/logs/errors/central_errors.log)

## Cap nhat code an toan
1. Chay [04_CAP_NHAT_CODE_KHONG_RESTART.bat](C:/he_thong_spider/spider/spider/runner/04_CAP_NHAT_CODE_KHONG_RESTART.bat).
2. Neu dang co user live, khong restart ngay neu khong that su can.
3. Khi can ap code moi:
   - restart gateway neu sua gateway
   - restart orchestrator neu sua orchestrator
   - worker moi spawn se an code moi

## Restart tung phan
### Gateway
```bat
02_CHI_DUNG_KHI_FIX_GATEWAY.bat restart
```

### Orchestrator
```bat
03_CHI_DUNG_KHI_FIX_ORCHESTRATOR.bat restart
```

## Quy tac nghiem ngat
- Khong chay MT5 bang NSSM.
- Khong mo MT5 san truoc khi co bot.
- Khong kill bot live neu chua xac dinh ro profile.
- Khong xoa tay file trong `active_jobs` va `pending_jobs` neu khong biet ro tac dong.
- Khong restart bua khi dang co nhieu user live.

## Hanh vi dung cua he thong
- User bat bot: orchestrator spawn worker, worker mo MT5, bot vao lenh.
- User tat bot: worker dung, MT5 cua profile do bi kill, bot khong tu bat lai.
- MT5/worker chet dot ngot: orchestrator tu phat hien va tu khoi phuc lai.
- Khoi phuc duoc gian cach, khong mo ao at cung luc.

## Checklist su co nhanh
### Redis khong nghe
- Kiem tra `SpiderGateway` co `Running` khong.
- Xem [logs/gateway.log](C:/he_thong_spider/spider/spider/runner/logs/gateway.log).
- Neu can, chay `02_CHI_DUNG_KHI_FIX_GATEWAY.bat restart`.

### Backend gui lenh nhung bot khong len
- Xem [logs/gateway.log](C:/he_thong_spider/spider/spider/runner/logs/gateway.log) co nhan command khong.
- Xem [logs/orchestrator.log](C:/he_thong_spider/spider/spider/runner/logs/orchestrator.log) co `Spawned worker` khong.

### MT5 bi tat dot ngot
- Xem [logs/orchestrator.log](C:/he_thong_spider/spider/spider/runner/logs/orchestrator.log) co `[AUTO_RECOVERY]` khong.
- He thong dung se tu spawn lai worker va MT5.

### User tat bot ma bot tu bat lai
- Day la loi nghiem trong.
- Kiem tra [logs/orchestrator.log](C:/he_thong_spider/spider/spider/runner/logs/orchestrator.log) xem co `STOP_BOT` roi sau do `AUTO_RECOVERY` khong.
- Trong phien ban hien tai, case nay da duoc sua.

### Can xem loi cua 1 user cu the
- Mo file log theo account trong [logs/accounts](C:/he_thong_spider/spider/spider/runner/logs/accounts).
- Loi tong hop he thong xem o [logs/errors/central_errors.log](C:/he_thong_spider/spider/spider/runner/logs/errors/central_errors.log).

## Lenh hay dung
```bat
01_BAT_CHINH_BAM_FILE_NAY.bat
02_CHI_DUNG_KHI_FIX_GATEWAY.bat restart
03_CHI_DUNG_KHI_FIX_ORCHESTRATOR.bat restart
04_CAP_NHAT_CODE_KHONG_RESTART.bat
sc query SpiderGateway
schtasks /Query /TN SpiderOrchestrator /V /FO LIST
```

## Ghi chu van hanh 24/24
- May can duy tri user session Windows cua tai khoan van hanh de orchestrator co the mo MT5 dung cach.
- Sau khi reboot, can dam bao tai khoan van hanh dang nhap lai, hoac cau hinh auto-login cho tai khoan van hanh.
- `SpiderGateway` tu len theo NSSM.
- `SpiderOrchestrator` tu len theo Scheduled Task khi co session phu hop.
