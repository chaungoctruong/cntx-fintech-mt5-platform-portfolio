# Runbook — Redis Transport Cutover (Windows runner)

**Tiếng Việt:** runbook chuyển transport lệnh sang **Redis** (runner Windows).

**Khi nào dùng**: backend team đã deliver Tailscale + Redis + confirm publish stream. Playbook này mô tả **cấu hình và kiểm tra** Windows runner khi command intake là **Redis only** (xem [AGENTS.md](../AGENTS.md) ở gốc repo).

**Thời gian**: 10-15 phút từ lúc bắt đầu đến verify bot nhận command qua Redis.

**Rollback**: 30 giây (revert .env + restart NSSM).

---

## 0. Kiểm tra trước khi bắt đầu (pre-flight, bắt buộc)

Backend team đã deliver:

- [ ] Tailscale **auth key** (1-time, dùng để Windows VPS join Tailnet)
- [ ] Tailscale endpoint Linux backend (ví dụ `100.64.0.10`)
- [ ] Redis URL cho runner: `redis://runner_win:<password>@<tailscale-ip>:6379/0`
- [ ] Confirm: backend đã publish command vào `mt5:runner:{runner_id}:commands` stream
- [ ] Confirm: backend đã publish verification vào `mt5:runner:{runner_id}:verification` stream
- [ ] (Optional nhưng khuyến nghị) New `BACKEND_API_KEY` sau rotation

Nếu thiếu bất kỳ mục nào → DỪNG. Quay lại backend team. Cutover khi thiếu prereq sẽ vỡ bot.

---

## 1. Cài Tailscale trên Windows VPS (5 phút)

### 1a. Tải trình cài đặt
```powershell
# Tải từ tailscale.com (URL stable):
$url = "https://pkgs.tailscale.com/stable/tailscale-setup-latest.exe"
Invoke-WebRequest -Uri $url -OutFile "$env:TEMP\tailscale-setup.exe"

# Cài đặt im lặng (silent install):
Start-Process -FilePath "$env:TEMP\tailscale-setup.exe" -ArgumentList "/S" -Wait
```

### 1b. Xác minh đã cài
```powershell
Get-Service -Name Tailscale | Format-Table Name, Status
# Expect: Status = Running

tailscale version
# Expect: 1.x.x output
```

### 1c. Tham gia Tailnet
```powershell
# Auth key từ backend team:
$authKey = "tskey-XXX..."

tailscale up --auth-key=$authKey --hostname="cntx-runner-vps01" --accept-dns=false
```

`--accept-dns=false` để Tailscale không override DNS Windows (tránh conflict với MT5 DNS resolution).

### 1d. Xác minh kết nối mesh
```powershell
tailscale status
# Expect: 100.64.0.10 (linux backend) hiển thị, status "active"

tailscale ping <linux-tailscale-ip>
# Expect: pong nhận được trong < 50ms
```

---

## 2. Kiểm tra Redis từ Windows trước khi đổi cấu hình (3 phút)

```powershell
cd c:\hatang\hethongwindownsmt5

# Dùng venv runner (đã có redis-py installed):
.venv\Scripts\python.exe -c "
import redis
url = 'redis://runner_win:<password>@<tailscale-ip>:6379/0'
r = redis.from_url(url, socket_connect_timeout=3, socket_timeout=3)
print('PING:', r.ping())
print('INFO server:', r.info('server')['redis_version'])
print('XLEN command stream:', r.xlen('mt5:runner:runner-win-test-01:commands'))
"
```

**Expected**:
```
PING: True
INFO server: 7.x.x
XLEN command stream: 0  (hoặc số > 0 nếu backend đã có message)
```

Nếu fail bất kỳ:
- `ConnectionRefusedError` → Tailscale chưa kết nối, hoặc Redis chưa bind Tailscale IP, hoặc port firewall
- `AuthenticationError` → password sai
- `NOPERM` → ACL user chưa grant access đúng key prefix

→ DỪNG, fix với backend trước khi tiếp tục.

---

## 3. Backup .env hiện tại (1 phút)

```powershell
cd c:\hatang\hethongwindownsmt5
Copy-Item .env .env.before_redis_cutover_$(Get-Date -Format "yyyyMMdd_HHmmss")
ls .env*
```

Nếu cutover fail → restore: `Copy-Item .env.before_redis_cutover_<timestamp> .env` + restart NSSM.

---

## 4. Update .env (3 phút)

Mở `c:\hatang\hethongwindownsmt5\.env` trong editor. Thay đổi 8 dòng (giữ tất cả các dòng khác):

### Trước (Redis sai / thiếu — ví dụ):
```ini
RUNNER_TRANSPORT=redis_queue
RUNNER_COMMAND_TRANSPORT=redis_queue

REDIS_URL=
BOT_COMMAND_QUEUE_REDIS_URL=
```

### Sau (Redis qua Tailscale, đúng writer URL):
```ini
RUNNER_TRANSPORT=redis_queue
RUNNER_COMMAND_TRANSPORT=redis_queue

REDIS_HOST=100.64.0.10
REDIS_PORT=6379
REDIS_DB=0
REDIS_PASSWORD=<RUNNER_REDIS_PASSWORD_FROM_BACKEND>
REDIS_URL=redis://runner_win:<password>@100.64.0.10:6379/0
BOT_COMMAND_QUEUE_REDIS_URL=redis://runner_win:<password>@100.64.0.10:6379/0

# Update BACKEND_API_KEY nếu vừa rotate:
BACKEND_API_KEY=<NEW_KEY_FROM_BACKEND>
```

**Lưu file. KHÔNG restart NSSM ngay** — kiểm tra lại bằng mắt một lần nữa, đặc biệt:
- Password đúng (không có khoảng trắng đầu/cuối)
- IP Tailscale đúng (không nhầm 100.64.0.X)
- Không có dòng nào duplicate (Notepad đôi khi paste 2 lần)

---

## 5. Restart NSSM service (2 phút)

```powershell
Restart-Service -Name "CntxRunnerCluster" -Force
Get-Service -Name "CntxRunnerCluster" | Format-List Name, Status
```

Đợi `Status = Running`.

---

## 6. Verify Redis transport active (3 phút)

### 6a. Confirm transport switched
```powershell
cd c:\hatang\hethongwindownsmt5
.venv\Scripts\python.exe tools\log_query.py --since 60s --message "command transport"
```

**Expected** (redis_queue):
```
INFO runner.control_plane | command transport=redis_queue ... 
```

**Bad** (Redis client không khởi tạo được — consumer tắt):
```
WARNING control plane redis client init failed err=...
INFO control plane queue consumers disabled: redis unavailable
```

→ Redis URL sai, firewall/Tailscale, hoặc Redis down. Quay lại bước 2 verify. Runner **không** có kênh dự phòng ngoài Redis cho hàng đợi lệnh.

### 6b. Verify no errors in 60s healthy state
```powershell
.venv\Scripts\python.exe tools\log_query.py --since 60s --level ERROR
```

Expected: `# log_query: 0 matches across N file(s)`. Nếu có ERROR, đọc kỹ.

### 6c. Verify Redis stream connection
```powershell
.venv\Scripts\python.exe tools\log_query.py --since 60s --logger "runner.control_plane" --pretty
```

Expected có dòng tương đương:
```
INFO control plane command transport=redis_queue consumers=...
```

---

## 7. Kiểm thử smoke từ backend (5 phút)

Yêu cầu backend team dispatch test command:

```bash
# Backend side — gửi 1 START_BOT test cho runner-win-test-01
curl -X POST https://cntxlabs.vercel.app/api/v2/admin/dispatch \
  -H "Authorization: Bearer <admin_token>" \
  -d '{"runner_id":"runner-win-test-01","command_type":"START_BOT","profile_id":"<test-profile>","account_login":"<test-login>","dry_run":true}'
```

Hoặc nếu backend có UI test, dispatch qua đó.

### 7a. Windows side verify

```powershell
# Watch live log:
.venv\Scripts\python.exe tools\log_query.py --follow --pretty
```

Expected dòng xuất hiện trong vòng < 1s sau backend dispatch:
```
INFO runner.audit.commands | command received | source=redis_stream message_id=... cmd_type=START_BOT command_id=...
INFO runner.command_channel | command accepted | duration_ms=...
```

Ctrl+C dừng follow.

### 7b. Confirm stream consumer working
```powershell
.venv\Scripts\python.exe -c "
import redis
r = redis.from_url('redis://runner_win:<pass>@100.64.0.10:6379/0', decode_responses=True)
print('Consumer info:', r.xinfo_consumers('mt5:runner:runner-win-test-01:commands', 'cntx-runner'))
"
```

Expected có entry với `pending=0` và `idle` < 60000 (ms — runner đang active).

---

## 8. Quy trình hoàn tác (nếu cutover thất bại)

```powershell
# 1. Restore .env backup
cd c:\hatang\hethongwindownsmt5
$latest = (Get-ChildItem .env.before_redis_cutover_* | Sort-Object LastWriteTime -Descending)[0]
Copy-Item $latest.FullName .env

# 2. Restart NSSM
Restart-Service -Name "CntxRunnerCluster" -Force

# 3. Verify logs after restore
.venv\Scripts\python.exe tools\log_query.py --since 30s --message "control plane"
# Expect: either previous working Redis lines, or (if old .env was broken) same errors as before restore — rollback only restores files, not Redis reachability.
```

Note: restoring an older `.env` only brings back whatever that file contained. There is **no** alternate command transport on the runner; if Redis is wrong, fix Redis/Tailscale before expecting commands.

Tailscale có thể giữ lại (không gây hại):
```powershell
# Optional: nếu muốn rollback hoàn toàn:
tailscale logout
```

---

## 9. Post-cutover monitoring (24 giờ đầu)

### Metrics phải watch

```powershell
# Tail audit log (mọi command đến)
.venv\Scripts\python.exe tools\log_query.py --follow --component audit

# Tail error log
.venv\Scripts\python.exe tools\log_query.py --follow --level ERROR

# Tail Redis-related
.venv\Scripts\python.exe tools\log_query.py --follow --logger "redis|runner.control_plane"
```

### Điều kiện cảnh báo

- ERROR `redis_unavailable` hoặc log **control plane redis client init failed** → Tailscale glitch hoặc Redis down / URL sai → bot **không** nhận command cho đến khi Redis OK. Không có kênh dự phòng trên runner ngoài Redis cho hàng đợi lệnh.
- Sau khi sửa `.env`, nếu vẫn không thấy `command transport=redis_queue` trong log startup → NSSM/env path: đọc `runner/logs/node_control.log`.
- WARNING `consecutive_failures > 5` ở control_plane → backend Redis unstable.

### Dấu hiệu hệ thống ổn định

- `command transport=redis_queue` ở mỗi NSSM restart
- 0 ERROR trong idle period
- `runner.audit.commands` log có dòng mới khi backend dispatch
- Redis `XINFO CONSUMERS` hiển thị runner active, pending=0

---

## 10. Dọn dẹp (sau 7 ngày ổn định)

Sau 1 tuần Redis transport chạy ổn định, có thể xóa file backup:
```powershell
Remove-Item c:\hatang\hethongwindownsmt5\.env.before_redis_cutover_*
```

Cập nhật wiki / manifest nội bộ (và [DOCS_INDEX.md](DOCS_INDEX.md) nếu thêm runbook) để phản ánh transport Redis mới.

---

## Phụ lục — Các stream key & ACL pattern Redis cần cho runner

Backend team check Redis ACL của user `runner_win`:

```redis
# Tối thiểu cần các permissions sau:
ACL SETUSER runner_win on ><password> \
  ~mt5:runner:runner-win-test-01:* \
  ~mt5:event:* \
  ~mt5:lock:* \
  +ping +xread +xreadgroup +xack +xclaim +xpending +xlen +xinfo \
  +xadd +set +get +del +expire +exists \
  -@dangerous

ACL SAVE
```

Pattern cho phép:
- Đọc + ack stream `mt5:runner:runner-win-test-01:commands` và `:verification`
- Publish event lên `mt5:event:*`
- Locks `mt5:lock:*` (nếu runner cần distributed lock per-account)
- KHÔNG có `@dangerous` (FLUSHALL, CONFIG, SCRIPT...)

Multi-runner sau này: tạo 1 user per runner_id, mỗi user chỉ ACL key prefix runner mình.

---

**Owner**: Windows runner team. **Trigger**: backend team báo deliverable ở §0 done. **Last update**: 2026-05-10.
