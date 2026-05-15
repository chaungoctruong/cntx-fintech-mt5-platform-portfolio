# Triển khai Monitoring Stack (Ubuntu giám sát + Windows runner + Linux backend)

> Tài liệu nội bộ — ghi lại quá trình triển khai stack Prometheus + Loki + Grafana + Alertmanager trên 1 máy Ubuntu để giám sát các Windows VPS chạy MT5 và Linux backend FastAPI.
>
> File config nằm trong [ops/monitoring/](../ops/monitoring/).

---

## 0. Topology

```
                ┌──────────────────────────────────────────┐
                │   Ubuntu giám sát  (cài Docker stack)    │
                │   - Prometheus (9090, local only)        │
                │   - Loki        (3100, open to runners)  │
                │   - Grafana     (3000, restrict ADMIN_IP)│
                │   - Alertmanager(9093, local only)       │
                └─────────┬──────────────────┬─────────────┘
                  scrape  │                  │ scrape
                  metrics │                  │ metrics
            push log ⇣    │                  │      ⇣ push log
   ┌──────────────────┐   │                  │   ┌──────────────────┐
   │ Windows VPS      │◀──┘                  └──▶│ Linux backend    │
   │ (runner-win-XX)  │                          │ 103.56.161.178   │
   │ - windows_exp 9182│                         │ - node_exp 9100  │
   │ - runner_app 9101 │                         │ - redis_exp 9121 │
   │ - promtail (push) │                         │ - pg_exp 9187    │
   │ - MT5 terminals   │                         │ - FastAPI 8000   │
   └──────────────────┘                          └──────────────────┘
```

---

## 1. Đã hoàn thành

| # | Hạng mục | Trạng thái |
|---|---|---|
| 1 | SSH vào Ubuntu (`hoan-mdrc`, Ubuntu 24.04 LTS), tạo user `ops` + `hoandoy`, SSH key | ✅ |
| 2 | Tắt password login + root login | ✅ |
| 3 | UFW firewall: mở 22 + 3000 + 3100 + 3389 từ ADMIN_IP | ✅ |
| 4 | Cài Docker + Compose plugin | ✅ |
| 5 | Gỡ desktop GUI (Ubuntu Server thuần) — RAM dùng ~512MB | ✅ |
| 6 | SCP `ops/monitoring/` lên Ubuntu → `/opt/monitoring/` | ✅ |
| 7 | Sinh Grafana admin password | ✅ |
| 8 | `docker compose up -d` → 4 service Up (prometheus, loki, grafana, alertmanager) | ✅ |
| 9 | Health check 4 endpoint pass | ✅ |
| 10 | **Phase 3**: Cài node_exporter + redis_exporter + postgres_exporter trên backend Rocky Linux (103.90.225.53) | ✅ |
| 11 | Backend iptables: allow monitor IP, DROP others cho 9100/9121/9187 | ✅ |
| 12 | Cập nhật prometheus.yml — backend IP `103.90.225.53`, spider-app port `8001` | ✅ |
| 13 | Verify: **5/5 target UP** trong Prometheus | ✅ |

**Grafana**: http://103.90.225.19:3000 — user `admin`, password lưu KeePass (file `/opt/monitoring/secrets/grafana_admin_password.txt` trên Ubuntu).

**Backend đang giám sát**:

| Target | URL | Status |
|---|---|---|
| Prometheus self | `localhost:9090` | ✅ up |
| linux-backend-node | `103.90.225.53:9100` | ✅ up |
| linux-backend-app (spider-app) | `103.90.225.53:8001/metrics` | ✅ up |
| redis_exporter | `103.90.225.53:9121` | ✅ up |
| postgres_exporter | `103.90.225.53:9187` | ✅ up |

→ Còn lại: onboard Windows runner (Phase 4) khi có VPS mới.

---

## 2. Cần làm tiếp — Phase 2: Deploy stack

### 2.1. Thông tin chuẩn bị

Điền các giá trị thật vào bảng dưới trước khi bắt đầu (KeePass / Notepad):

| Biến | Giá trị | Ghi chú |
|---|---|---|
| `UBUNTU_IP` | `103.90.225.19` | IP public Ubuntu giám sát (hoan-mdrc, Ubuntu 24.04) |
| `ADMIN_IP` | `171.225.184.88` | IP máy ngồi SSH (theo last login) |
| `BACKEND_IP` | `103.56.161.178` | Linux backend FastAPI (đã có) |
| `WIN_VPS_01_IP` | `___.___.___.___` | Để trống nếu chưa thuê |
| `REDIS_PASSWORD` | `(secret)` | Đọc trên backend: `cat /root/runner-win-01-redis.env` |
| `TELEGRAM_TOKEN` | (optional) | Lấy từ `@BotFather` |
| `TELEGRAM_CHATID` | (optional) | Từ `@userinfobot` |

### 2.2. Bước 6 — Đưa thư mục `ops/monitoring/` lên Ubuntu

Trên máy Windows (PowerShell tại thư mục gốc repo):

```powershell
scp -r ops\monitoring ops@<UBUNTU_IP>:/home/ops/monitoring
```

Nếu repo nằm trong subfolder `hethongwindownsmt5`:

```powershell
cd C:\cntxlab-windows-runner-v1\hethongwindownsmt5
scp -r ops\monitoring ops@<UBUNTU_IP>:/home/ops/monitoring
```

Trên Ubuntu (user `ops`):

```bash
sudo mv /home/ops/monitoring /opt/monitoring
sudo chown -R ops:ops /opt/monitoring
cd /opt/monitoring
ls -la
```

Phải thấy: `docker-compose.yml`, `prometheus/`, `loki/`, `grafana/`, `alertmanager/`, `promtail-windows/`.

### 2.3. Bước 7 — Sinh password Grafana admin

```bash
cd /opt/monitoring
mkdir -p secrets
openssl rand -base64 32 > secrets/grafana_admin_password.txt
chmod 600 secrets/grafana_admin_password.txt
cat secrets/grafana_admin_password.txt    # LƯU lại để login
```

> Copy password ra Notepad/KeePass — sau dùng login UI tại http://UBUNTU_IP:3000.

### 2.4. Bước 8 — Sửa IP trong config

#### 8.1 `prometheus/prometheus.yml`

```bash
nano /opt/monitoring/prometheus/prometheus.yml
```

- Job `linux-backend-node`, `linux-backend-app`, `redis`, `postgres` đã trỏ sẵn `103.56.161.178`. Comment lại bằng `#` đầu dòng nếu chưa cài exporter trên backend (Bước 13).
- Job `windows-runners`, `runner-app` đang COMMENT. Khi có Windows VPS → uncomment và thay `<WINDOWS_VPS_01_IP>`.

Save (Ctrl+O, Enter, Ctrl+X).

#### 8.2 `alertmanager/alertmanager.yml`

- Nếu chưa có Telegram bot: comment cả block `telegram_configs` (Alertmanager vẫn chạy bình thường, alert hiển thị trên UI).
- Có rồi: thay `PASTE_TELEGRAM_BOT_TOKEN_HERE` + `chat_id`.

#### 8.3 `promtail-windows/promtail-config.yaml`

Để dành — Bước 14 (khi cài promtail trên Windows VPS) mới sửa `<MAY_GIAM_SAT_IP>`.

### 2.5. Bước 9 — Khởi động stack

```bash
cd /opt/monitoring
docker compose pull          # 5-10 phút pull image
docker compose up -d
docker compose ps
```

4 service phải `Up`:

```
NAME           STATUS
prometheus     Up
loki           Up
grafana        Up
alertmanager   Up
```

Nếu service `Exit (1)`:

```bash
docker compose logs --tail=200 grafana       # đổi tên service tương ứng
```

### 2.6. Bước 10 — Verify healthcheck

```bash
curl -sf http://127.0.0.1:9090/-/ready && echo OK Prometheus
curl -sf http://127.0.0.1:3100/ready  && echo OK Loki
curl -sf http://127.0.0.1:9093/-/ready && echo OK Alertmanager
curl -sf http://127.0.0.1:3000/api/health | head -5
```

Tất cả phải trả OK / healthy.

### 2.7. Bước 11 — Login Grafana

Browser: `http://<UBUNTU_IP>:3000`

- User: `admin`
- Password: nội dung file `/opt/monitoring/secrets/grafana_admin_password.txt`

Verify: **Connections → Data sources** — phải thấy 3 datasource (Prometheus, Loki, Alertmanager) đã auto-provision. Bấm `Save & test` từng cái → phải xanh.

### 2.8. Bước 12 — Import dashboard

**Dashboards → New → Import**, paste từng ID:

| ID | Tên | Datasource |
|---|---|---|
| 1860 | Node Exporter Full | Prometheus |
| 14694 | Windows Exporter | Prometheus |
| 13639 | Logs / App | Loki |
| 763 | Redis Dashboard | Prometheus |
| 9628 | PostgreSQL Database | Prometheus |

---

## 3. Phase 3: Cài exporter trên Linux backend (103.90.225.53)

> **Đặc thù backend hiện tại**:
> - OS: **Rocky Linux 9.7** (RHEL-based, dùng `dnf`/`systemctl`, KHÔNG dùng apt/ufw)
> - Toàn bộ stack chạy Docker Compose tại `/root/CNTxlab-linux-root-backend-hubot-v1`
> - Container chính:
>   - `cntxlab-linux-root-backend-hubot-v1-redis-1` (alias `redis`, port 6379 trong network)
>   - `cntxlab-linux-root-backend-hubot-v1-db-1` (alias `db`, Postgres 16-alpine, port 5432)
>   - `cntxlab-linux-root-backend-hubot-v1-spider-app-1` (FastAPI, listen `0.0.0.0:8001`, có `/metrics` sẵn)
> - Docker network: `cntxlab-linux-root-backend-hubot-v1_default`
> - Backend KHÔNG có ufw/firewalld active — chỉ iptables INPUT policy ACCEPT
>
> Cài 3 exporter mới (`node_exporter` binary + 2 container Docker join vào network compose). KHÔNG sửa code, KHÔNG restart container đang chạy.

SSH:

```bash
ssh root@103.90.225.53      # port 22 mặc định (NOT 24700 — IP cũ đã rotated)
```

### 3.1 node_exporter (binary + systemd, không có trong dnf default)

```bash
VER="1.8.2"
cd /tmp
curl -fsSL -o node_exporter.tar.gz "https://github.com/prometheus/node_exporter/releases/download/v${VER}/node_exporter-${VER}.linux-amd64.tar.gz"
tar xzf node_exporter.tar.gz
install -m 755 "node_exporter-${VER}.linux-amd64/node_exporter" /usr/local/bin/node_exporter
rm -rf node_exporter.tar.gz "node_exporter-${VER}.linux-amd64"

id -u node_exporter >/dev/null 2>&1 || useradd -r -s /sbin/nologin -M node_exporter

cat > /etc/systemd/system/node_exporter.service <<'UNIT'
[Unit]
Description=Prometheus Node Exporter
After=network.target

[Service]
User=node_exporter
Group=node_exporter
ExecStart=/usr/local/bin/node_exporter --collector.systemd --collector.processes --web.listen-address=0.0.0.0:9100
Restart=on-failure
RestartSec=5

[Install]
WantedBy=multi-user.target
UNIT

systemctl daemon-reload
systemctl enable --now node_exporter
curl -sf http://127.0.0.1:9100/metrics | head -3
```

### 3.2 redis_exporter (Docker, join compose network)

Đọc password từ env hiện có:

```bash
REDIS_PW=$(docker exec cntxlab-linux-root-backend-hubot-v1-redis-1 env | awk -F= '/^REDIS_PASSWORD=/{print $2}')

docker run -d --name redis_exporter --restart unless-stopped \
  --network cntxlab-linux-root-backend-hubot-v1_default \
  -p 0.0.0.0:9121:9121 \
  -e REDIS_ADDR="redis://redis:6379" \
  -e REDIS_PASSWORD="$REDIS_PW" \
  oliver006/redis_exporter:latest

curl -s http://127.0.0.1:9121/metrics | grep "^redis_up "
# Mong đợi: redis_up 1
```

Lý do dùng host alias `redis` (không phải `127.0.0.1`): exporter join chung network với postgres/redis container, dùng DNS alias internal.

### 3.3 postgres_exporter (Docker, join compose network)

```bash
PG_USER=$(docker exec cntxlab-linux-root-backend-hubot-v1-db-1 env | awk -F= '/^POSTGRES_USER=/{print $2}')
PG_PASS=$(docker exec cntxlab-linux-root-backend-hubot-v1-db-1 env | awk -F= '/^POSTGRES_PASSWORD=/{print $2}')
PG_DB=$(docker exec cntxlab-linux-root-backend-hubot-v1-db-1 env | awk -F= '/^POSTGRES_DB=/{print $2}')

# Cấp quyền pg_monitor cho app user (chỉ đọc stats, không thay đổi data)
docker exec cntxlab-linux-root-backend-hubot-v1-db-1 \
  psql -U "$PG_USER" -d "$PG_DB" -c "GRANT pg_monitor TO $PG_USER;"

docker run -d --name postgres_exporter --restart unless-stopped \
  --network cntxlab-linux-root-backend-hubot-v1_default \
  -p 0.0.0.0:9187:9187 \
  -e DATA_SOURCE_NAME="postgresql://${PG_USER}:${PG_PASS}@db:5432/${PG_DB}?sslmode=disable" \
  prometheuscommunity/postgres-exporter:latest

curl -s http://127.0.0.1:9187/metrics | grep "^pg_up "
# Mong đợi: pg_up 1
```

### 3.4 iptables — chỉ cho monitor IP scrape

Backend không có ufw/firewalld → dùng iptables thẳng:

```bash
MONITOR_IP="103.90.225.19"

# Đảm bảo loopback + established được ACCEPT (không thì localhost cũng chặn)
iptables -C INPUT -i lo -j ACCEPT 2>/dev/null || iptables -I INPUT 1 -i lo -j ACCEPT
iptables -C INPUT -m state --state ESTABLISHED,RELATED -j ACCEPT 2>/dev/null \
  || iptables -I INPUT 2 -m state --state ESTABLISHED,RELATED -j ACCEPT

# Cho monitor IP vào 3 port exporter, DROP everyone else
for PORT in 9100 9121 9187; do
  # Cleanup rule cũ (idempotent)
  while iptables -D INPUT -p tcp --dport $PORT -j DROP 2>/dev/null; do :; done
  while iptables -D INPUT -p tcp -s "$MONITOR_IP" --dport $PORT -j ACCEPT 2>/dev/null; do :; done
  iptables -I INPUT -p tcp -s "$MONITOR_IP" --dport $PORT -j ACCEPT
  iptables -A INPUT -p tcp --dport $PORT -j DROP
done

# Persist
mkdir -p /etc/iptables
iptables-save > /etc/iptables/rules.v4

iptables -L INPUT -n --line-numbers | head -15
```

Lưu ý: port `8001` (spider-app `/metrics`) đã public (do app cần public) → không cần thêm rule cho nó.

### 3.5 Trên Ubuntu giám sát — update Prometheus targets

```bash
ssh ops@103.90.225.19
sudo nano /opt/monitoring/prometheus/prometheus.yml
# Set:
#   linux-backend-node  → 103.90.225.53:9100
#   linux-backend-app   → 103.90.225.53:8001  (NOT 8000)
#   redis               → 103.90.225.53:9121
#   postgres            → 103.90.225.53:9187

cd /opt/monitoring
docker compose restart prometheus     # reload qua HTTP POST có khi không pickup, restart chắc chắn
```

### 3.6 Verify trên Grafana

`http://103.90.225.19:3000` → **Explore → Prometheus** query `up`:

| Job | Expected |
|---|---|
| `prometheus` | 1 |
| `linux-backend-node` | 1 |
| `linux-backend-app` | 1 |
| `redis` | 1 |
| `postgres` | 1 |

---

## 4. Phase 4: Kết nối Windows VPS runner vào monitoring

> **NGUYÊN TẮC QUAN TRỌNG**: Phase này KHÔNG sửa code runner, KHÔNG đổi config của bot/MT5, KHÔNG khởi động lại runner service. Chỉ thêm 2 process độc lập:
> - `windows_exporter` (Windows service riêng, expose port 9182 — đọc metric của OS, không động vào ứng dụng)
> - `promtail` (Windows service riêng — chỉ ĐỌC file log có sẵn trong `C:\hatang\hethongwindownsmt5\logs\`, push lên Loki)
>
> Cả 2 đều là agent chỉ đọc. Runner chạy bình thường, không cần restart, không cần down time.

### 4.1 Trên runner: Cài `windows_exporter` (Windows metrics)

PowerShell **Run as Administrator** trên runner:

```powershell
# Tải MSI từ GitHub Releases
$ver = "0.30.5"
$url = "https://github.com/prometheus-community/windows_exporter/releases/download/v$ver/windows_exporter-$ver-amd64.msi"
$msi = "$env:TEMP\windows_exporter.msi"
Invoke-WebRequest -Uri $url -OutFile $msi

# Cài silent với collectors hữu ích cho MT5 runner
$args = @(
  "/i", $msi,
  'ENABLED_COLLECTORS="cpu,cs,logical_disk,net,os,system,memory,process,service,terminal_services,tcp"',
  "LISTEN_PORT=9182",
  "/quiet"
)
Start-Process msiexec.exe -ArgumentList $args -Wait

# Verify đang chạy + listen 9182
Start-Sleep 5
Get-Service windows_exporter
Test-NetConnection -ComputerName 127.0.0.1 -Port 9182

# Firewall: CHỈ allow IP Ubuntu giám sát vào port 9182 (không expose public)
New-NetFirewallRule -DisplayName "windows_exporter from monitor" `
  -Direction Inbound -Protocol TCP -LocalPort 9182 `
  -RemoteAddress 103.90.225.19 -Action Allow
```

Bước này KHÔNG ảnh hưởng MT5, bot-runner, hay bất kỳ Python service nào đang chạy.

### 4.2 Trên runner: Cài Promtail (log shipper)

```powershell
# Tạo thư mục độc lập với code runner
$promtailDir = "C:\hatang\promtail"
New-Item -ItemType Directory -Force -Path $promtailDir | Out-Null

# Tải promtail
$ver = "3.2.1"
$url = "https://github.com/grafana/loki/releases/download/v$ver/promtail-windows-amd64.exe.zip"
Invoke-WebRequest -Uri $url -OutFile "$promtailDir\promtail.zip"
Expand-Archive "$promtailDir\promtail.zip" -DestinationPath $promtailDir -Force
Move-Item "$promtailDir\promtail-windows-amd64.exe" "$promtailDir\promtail.exe" -Force
Remove-Item "$promtailDir\promtail.zip"
```

#### 4.2.1 Copy file config từ repo

File `promtail-config.yaml` nằm sẵn trong [ops/monitoring/promtail-windows/promtail-config.yaml](../ops/monitoring/promtail-windows/promtail-config.yaml). Trên runner copy về `C:\hatang\promtail\config.yaml`, sửa duy nhất 1 dòng:

```yaml
clients:
  - url: http://103.90.225.19:3100/loki/api/v1/push       # <-- Ubuntu giám sát
```

Promtail config CHỈ ĐỌC các thư mục log có sẵn:
- `C:\hatang\hethongwindownsmt5\logs\**\*.log` (runner-app)
- `C:\hatang\hethongwindownsmt5\logs\node-control\*.log` (node-control)
- `C:\hatang\mt5-users\*\MQL5\Logs\*.log` (MT5 terminals)

Không sửa, không xoá, không đổi tên log nào.

#### 4.2.2 Register Windows service bằng NSSM

```powershell
$nssm = "C:\hatang\hethongwindownsmt5\nssm-2.24\win64\nssm.exe"
& $nssm install promtail "C:\hatang\promtail\promtail.exe" "-config.file=C:\hatang\promtail\config.yaml"
& $nssm set promtail AppDirectory "C:\hatang\promtail"
& $nssm set promtail Start SERVICE_AUTO_START
& $nssm set promtail AppStdout "C:\hatang\promtail\promtail.out.log"
& $nssm set promtail AppStderr "C:\hatang\promtail\promtail.err.log"
& $nssm set promtail AppRotateFiles 1
& $nssm set promtail AppRotateBytes 10485760
& $nssm start promtail
Get-Service promtail
```

Service mới này hoàn toàn độc lập với `runner-app` / `mt5-user-*` / `node-control` đang chạy.

### 4.3 Trên Ubuntu: Mở firewall + thêm Prometheus target

SSH vào Ubuntu giám sát (`ssh ops@103.90.225.19`):

```bash
# IP của Windows VPS vừa cài exporter
NEW_RUNNER_IP=<WIN_VPS_NEW_IP>
NEW_RUNNER_NAME=runner-win-XX        # vd: runner-win-02

# Mở UFW cho VPS này đẩy log vào Loki (port 3100)
sudo ufw allow from $NEW_RUNNER_IP to any port 3100 proto tcp comment "Loki ingest $NEW_RUNNER_NAME"
sudo ufw status numbered | grep 3100

# Thêm target vào prometheus.yml
sudo tee -a /opt/monitoring/prometheus/prometheus.yml > /dev/null <<EOF

  - job_name: windows-${NEW_RUNNER_NAME}
    static_configs:
      - targets:
          - ${NEW_RUNNER_IP}:9182
        labels:
          host: ${NEW_RUNNER_NAME}
          role: runner
EOF

# Reload Prometheus (không cần restart container)
curl -X POST http://127.0.0.1:9090/-/reload
```

### 4.4 Verify

```bash
# Từ Ubuntu, test scrape thử
curl -s http://${NEW_RUNNER_IP}:9182/metrics | head -5
```

Phải thấy `# HELP windows_cpu_...`. Nếu timeout → check firewall Windows runner cho IP `103.90.225.19`.

Trên Grafana web (`http://103.90.225.19:3000`):
- **Explore → Prometheus** query: `up{host="runner-win-XX"}` → phải =1
- **Explore → Loki** query: `{host="<HOSTNAME_WINDOWS>"}` → thấy log streaming

---

## 5. Verify end-to-end

### 5.1 Trên Ubuntu

```bash
curl -s http://127.0.0.1:9090/api/v1/targets \
  | python3 -c "import sys,json; d=json.load(sys.stdin); [print(t['labels'].get('job',''), t['scrapeUrl'], t['health']) for t in d['data']['activeTargets']]"
```

Mong đợi tất cả `up`.

### 5.2 Grafana

- **Explore → Prometheus** query `up` → tất cả =1.
- **Explore → Loki** query `{job="runner-app"}` → thấy log streaming.

---

## 6. Vận hành thường ngày

```bash
cd /opt/monitoring

docker compose ps                              # status
docker compose logs -f grafana                 # tail log
curl -X POST http://127.0.0.1:9090/-/reload    # reload Prometheus sau sửa config
docker compose restart grafana                 # restart 1 service
docker compose pull && docker compose up -d    # update version
docker compose down                            # stop tất cả (giữ data)
```

### Reset password Grafana

```bash
docker compose exec grafana grafana-cli admin reset-admin-password '<new_pw>'
```

---

## 7. Backup hàng ngày

```bash
sudo tee /usr/local/bin/backup-monitoring.sh > /dev/null <<'EOF'
#!/bin/bash
set -e
TS=$(date +%F)
DEST=/var/backups/monitoring
mkdir -p "$DEST"
docker run --rm -v monitoring_grafana-data:/data -v "$DEST":/backup alpine \
  tar czf /backup/grafana-$TS.tar.gz /data
docker run --rm -v monitoring_prometheus-data:/data -v "$DEST":/backup alpine \
  tar czf /backup/prometheus-$TS.tar.gz /data
find "$DEST" -mtime +7 -name "*.tar.gz" -delete
EOF

sudo chmod +x /usr/local/bin/backup-monitoring.sh
(crontab -l 2>/dev/null; echo "0 2 * * * /usr/local/bin/backup-monitoring.sh >> /var/log/backup-monitoring.log 2>&1") | crontab -
```

---

## 8. Troubleshooting

| Triệu chứng | Check | Fix |
|---|---|---|
| Container Exit (1) | `docker compose logs --tail=200 <service>` | Đọc log — thường sai YAML |
| Grafana không vào | `curl http://127.0.0.1:3000/api/health` | OK → firewall; not OK → check log |
| Target DOWN trong Prometheus | Grafana → Status → Targets, cột Error | Firewall target chưa allow UBUNTU_IP |
| Loki không nhận log | Trên Windows: `Get-Content C:\hatang\promtail\promtail.err.log -Tail 30` | Sai URL Loki trong config, hoặc UFW Ubuntu chưa allow VPS IP port 3100 |
| Đầy disk | `df -h && du -sh /var/lib/docker/volumes/*` | Giảm `retention_period` trong loki-config.yaml |
| Volume permission denied | `docker compose logs grafana` thấy `permission denied` | `sudo chown -R 472:472 /var/lib/docker/volumes/monitoring_grafana-data/_data` |

---

## 9. Checklist hoàn thành

- [ ] `docker compose ps` → 4 service Up
- [ ] Browser `http://<UBUNTU_IP>:3000` login OK
- [ ] 3 datasource Save & test = green
- [ ] `up` query trả tất cả =1
- [ ] Loki Explore thấy log từ Windows VPS
- [ ] Dashboard 1860 + 14694 hiển thị metric
- [ ] Cron backup đã add (`crontab -l`)
- [ ] Password Grafana lưu KeePass
- [ ] (Tuỳ chọn) Telegram bot nhận test alert

---

## 10. RUNBOOK: Onboard runner Windows mới (5-10 phút)

> Khi scale: dựng thêm 1 Windows VPS chạy MT5 runner và muốn nó được giám sát.
>
> **KHÔNG sửa code runner, KHÔNG động vào MT5/bot, KHÔNG cần downtime.** Chỉ cài thêm 2 service agent độc lập + mở firewall + add target Prometheus.

### Bước 1 — Chuẩn bị thông tin

| Field | Giá trị |
|---|---|
| `NEW_RUNNER_IP` | _____ (IP public của Windows VPS mới) |
| `NEW_RUNNER_NAME` | _____ (vd: `runner-win-02`) |
| `UBUNTU_IP` | `103.90.225.19` (cố định) |

### Bước 2 — Trên Windows VPS mới: cài 2 agent (PowerShell admin)

Copy nguyên block dưới, **thay `NEW_RUNNER_NAME`**, paste vào PowerShell:

```powershell
# === Block onboard runner — paste 1 lần ===
$NEW_RUNNER_NAME = "runner-win-XX"      # <-- THAY TÊN
$UBUNTU_IP       = "103.90.225.19"

# A. windows_exporter
$ver = "0.30.5"
$url = "https://github.com/prometheus-community/windows_exporter/releases/download/v$ver/windows_exporter-$ver-amd64.msi"
$msi = "$env:TEMP\windows_exporter.msi"
Invoke-WebRequest -Uri $url -OutFile $msi
$args = @("/i", $msi, 'ENABLED_COLLECTORS="cpu,cs,logical_disk,net,os,system,memory,process,service,terminal_services,tcp"', "LISTEN_PORT=9182", "/quiet")
Start-Process msiexec.exe -ArgumentList $args -Wait

# B. Firewall windows_exporter
New-NetFirewallRule -DisplayName "windows_exporter from monitor" -Direction Inbound -Protocol TCP -LocalPort 9182 -RemoteAddress $UBUNTU_IP -Action Allow | Out-Null

# C. Promtail
$dir = "C:\hatang\promtail"
New-Item -ItemType Directory -Force -Path $dir | Out-Null
$pver = "3.2.1"
Invoke-WebRequest -Uri "https://github.com/grafana/loki/releases/download/v$pver/promtail-windows-amd64.exe.zip" -OutFile "$dir\promtail.zip"
Expand-Archive "$dir\promtail.zip" -DestinationPath $dir -Force
Move-Item "$dir\promtail-windows-amd64.exe" "$dir\promtail.exe" -Force
Remove-Item "$dir\promtail.zip"

# D. Generate Promtail config (đẩy log lên Loki của Ubuntu)
@"
server:
  http_listen_port: 9080
  grpc_listen_port: 0

positions:
  filename: C:/hatang/promtail/positions.yaml

clients:
  - url: http://$UBUNTU_IP:3100/loki/api/v1/push
    tenant_id: cntxlab
    batchwait: 2s
    batchsize: 1048576

scrape_configs:
  - job_name: runner-app
    static_configs:
      - targets: [localhost]
        labels:
          job: runner-app
          host: $NEW_RUNNER_NAME
          __path__: C:/hatang/hethongwindownsmt5/logs/**/*.log

  - job_name: node-control
    static_configs:
      - targets: [localhost]
        labels:
          job: node-control
          host: $NEW_RUNNER_NAME
          __path__: C:/hatang/hethongwindownsmt5/logs/node-control/*.log

  - job_name: mt5-terminal
    static_configs:
      - targets: [localhost]
        labels:
          job: mt5-terminal
          host: $NEW_RUNNER_NAME
          __path__: C:/hatang/mt5-users/*/MQL5/Logs/*.log
"@ | Out-File -FilePath "$dir\config.yaml" -Encoding utf8

# E. NSSM register service
$nssm = "C:\hatang\hethongwindownsmt5\nssm-2.24\win64\nssm.exe"
& $nssm install promtail "$dir\promtail.exe" "-config.file=$dir\config.yaml"
& $nssm set promtail AppDirectory $dir
& $nssm set promtail Start SERVICE_AUTO_START
& $nssm set promtail AppStdout "$dir\promtail.out.log"
& $nssm set promtail AppStderr "$dir\promtail.err.log"
& $nssm set promtail AppRotateFiles 1
& $nssm set promtail AppRotateBytes 10485760
& $nssm start promtail

# F. Verify
Get-Service windows_exporter, promtail | Format-Table -AutoSize
Test-NetConnection -ComputerName 127.0.0.1 -Port 9182 | Select ComputerName,RemotePort,TcpTestSucceeded
```

Block này chỉ cài thêm 2 Windows service (`windows_exporter`, `promtail`) — KHÔNG sửa registry runner-app, KHÔNG đụng vào `mt5-user-*` service, KHÔNG restart node-control. Runner làm việc bình thường.

### Bước 3 — Trên Ubuntu giám sát: 3 lệnh

```bash
ssh ops@103.90.225.19
```

```bash
# Set 2 biến rồi paste cả block
NEW_RUNNER_IP=___.___.___.___        # IP VPS mới
NEW_RUNNER_NAME=runner-win-XX        # phải KHỚP với tên trên Windows

sudo ufw allow from $NEW_RUNNER_IP to any port 3100 proto tcp comment "Loki ingest $NEW_RUNNER_NAME"

sudo tee -a /opt/monitoring/prometheus/prometheus.yml > /dev/null <<EOF

  - job_name: windows-${NEW_RUNNER_NAME}
    static_configs:
      - targets:
          - ${NEW_RUNNER_IP}:9182
        labels:
          host: ${NEW_RUNNER_NAME}
          role: runner
EOF

curl -X POST http://127.0.0.1:9090/-/reload
echo "DONE - target added + Prometheus reloaded"
```

### Bước 4 — Verify (2 phút)

```bash
# Test scrape metrics
curl -sf http://${NEW_RUNNER_IP}:9182/metrics | head -3 && echo "MetricsOK"

# Check target trong Prometheus
curl -s "http://127.0.0.1:9090/api/v1/targets" | grep -E "(${NEW_RUNNER_NAME}|${NEW_RUNNER_IP})" | head -5
```

Trên Grafana (http://103.90.225.19:3000):
- **Explore → Prometheus** query: `up{host="<NEW_RUNNER_NAME>"}` → =1
- **Explore → Loki** query: `{host="<NEW_RUNNER_NAME>"}` → có log streaming sau 1-2 phút

### Bước 5 — Lưu vào bảng tracking

Ghi vào sheet quản lý runner (KeePass note hoặc spreadsheet):

| Runner name | IP | Onboard date | UFW rule # |
|---|---|---|---|
| runner-win-01 | (chưa có) | | |
| runner-win-02 | ___ | 2026-__-__ | |
| ... | | | |

---

## 11. RUNBOOK: Gỡ runner khỏi monitoring

Khi 1 Windows VPS bị thanh lý:

### Trên Ubuntu

```bash
OLD_RUNNER_NAME=runner-win-XX
OLD_RUNNER_IP=___.___.___.___

# 1. Xóa job khỏi prometheus.yml
sudo nano /opt/monitoring/prometheus/prometheus.yml
# Tìm và xóa block: - job_name: windows-${OLD_RUNNER_NAME} ...

# 2. Reload
curl -X POST http://127.0.0.1:9090/-/reload

# 3. Xóa UFW rule
sudo ufw status numbered | grep "$OLD_RUNNER_IP"
# Lấy số thứ tự rồi:
sudo ufw delete <số>

# 4. (Optional) Xoá log cũ trong Loki sau retention period 14d tự dọn
```

### Trên Windows VPS (nếu máy còn sống và muốn ngừng push)

```powershell
Stop-Service promtail, windows_exporter
nssm remove promtail confirm
msiexec /x "windows_exporter" /quiet
Remove-NetFirewallRule -DisplayName "windows_exporter from monitor"
```

---

## 12. Pattern triết lý — vì sao monitoring không động vào runner

1. **Pull mô hình metrics** (Prometheus pull từ exporter) — exporter là agent HTTP server passive, không gọi vào ứng dụng.
2. **Push log mô hình một chiều** (promtail → Loki) — promtail chỉ ĐỌC file log đã ghi sẵn, không inject vào logging pipeline.
3. **Cả 2 agent chạy như Windows service riêng** — crash hay update agent không kill runner.
4. **Mọi config trên Ubuntu, không phải runner** — đổi alert rule, đổi retention, đổi target list... chỉ touch `/opt/monitoring/` trên Ubuntu.
5. **Cài/gỡ agent không cần restart MT5 hay bot-runner** — windows_exporter MSI installer dạng silent, promtail là exe portable.

Nguyên tắc: **monitoring layer phải observe được mọi thứ mà không trở thành phần phụ thuộc của thứ nó observe**.
