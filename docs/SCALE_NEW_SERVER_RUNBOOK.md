# Scale / máy Windows runner mới — runbook

**Tiếng Việt:** runbook mở rộng / bring-up node Windows runner mới.

**Mục tiêu:** bring-up node mới **giống** production đã freeze (tag + manifest + preflight), tránh lệch `.env`, path, hoặc identity queue.

**Không** thay thế cho maintenance window khi cắt traffic — bước cuối vẫn cần backend đồng bộ `NODE_ID` / queue Redis.

---

## 0) Chuẩn bị

1. Đọc [CONFIG_MANIFEST_TEMPLATE.md](CONFIG_MANIFEST_TEMPLATE.md) — điền bản manifest **ngoài git** cho server đích.  
2. Đọc [RELEASE_FREEZE_CHECKLIST.md](RELEASE_FREEZE_CHECKLIST.md) — đảm bảo tag + doc freeze đã chốt.  
3. Backend: chuẩn bị `NODE_ID` mới, stream/queue keys (`MT5_RUNNER_COMMAND_QUEUE`, …) khớp manifest.

---

## 1) Clone đúng tag release

```powershell
cd <parent>
git clone <GIT_REMOTE_URL> hethongwindownsmt5
cd hethongwindownsmt5
git fetch --tags
git checkout <TAG_OR_RELEASE_BRANCH>
git status   # expect clean at tag; if patching, document SHA
```

Ghi lại `git rev-parse HEAD` vào manifest.

---

## 2) Python venv

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -r .\requirements.txt
.\.venv\Scripts\python.exe -m pip check
```

**Lưu ý:** `metatrader5` là wheel Windows — Python phải 64-bit khớp bản `terminal64.exe`.

---

## 3) Copy env template

1. Mở `runner\config\live_backend.env.example` và `.env.redis_template` (nếu dùng Redis transport).  
2. Tạo `.env` ở **gốc repo** (khuyến nghị) hoặc `runner\.env` — **một** nơi duy nhất, thống nhất với máy production khác.  
3. Điền biến bắt buộc (không commit `.env`):

| Biến | Ghi chú |
|------|---------|
| `NODE_ID` / `RUNNER_ID` | Trùng policy backend; **duy nhất** trên fleet. |
| `BACKEND_URL` / `RUNNER_CONTROL_PLANE_URL` | Base URL control plane. |
| `BACKEND_API_KEY` | Từ kênh bảo mật. |
| `REDIS_URL` / `BOT_COMMAND_QUEUE_REDIS_URL` | Writer endpoint — **bắt buộc**; runner chỉ nhận command qua Redis. |
| `MT5_RUNNER_COMMAND_QUEUE` / `MT5_RUNNER_VERIFICATION_QUEUE` | Khớp `NODE_ID`. |
| `RUNNER_TEMPLATES_ROOT`, `RUNNER_SLOTS_ROOT` | Path thật trên ổ mới nếu khác default. |

---

## 4) Preflight (read-only)

Từ gốc repo:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\tools\preflight_windows_runner.ps1 -RepoRoot .
```

- Kỳ vọng: **FAIL = 0** trước khi start service.  
- **WARN** (ví dụ backend tạm không mở firewall): ghi rõ lý do, có thể chặn go-live.

Script **không** in giá trị biến nhạy cảm; không cài package; không restart service.

---

## 5) Kiểm tra health (sau khi env đã điền)

Trong venv (vẫn không start long-running nếu chưa sẵn sàng):

```powershell
.\.venv\Scripts\python.exe -m runner.app.check_connectivity
.\.venv\Scripts\python.exe -m runner.app.runner_live_status
```

So khớp output với manifest (runner id, Redis, backend).

---

## 6) Onboard runner mới (control plane)

1. Đăng ký / cấp hình phía Linux: node id, queue/stream, capacity.  
2. Chỉ **sau** khi preflight + connectivity PASS: start `node_control` theo cách vận hành (NSSM hoặc console có interactive session).  
3. Xác nhận backend thấy heartbeat / registration theo tài liệu backend.

---

## 7) Test một account nhỏ trước production traffic

1. Chọn **một** account internal / staging.  
2. `VERIFY` / `START_BOT` / `STOP_BOT` theo quy trình backend — quan sát log slot (`logs\`, `log_query`).  
3. Chỉ khi không có FAIL và không có lỗi lặp (IPC, Redis, verification timeout): mở cho user thật theo kế hoạch capacity.

---

## 8) Lỗi thường gặp khi cấu hình sai

| Triệu chứng | Nguyên nhân hay gặp |
|-------------|---------------------|
| Runner không nhận command | Sai `NODE_ID` vs queue `MT5_RUNNER_*`; sai `REDIS_URL`; Redis down/firewall; backend không `XADD`/push vào đúng queue. |
| 401 / invalid API key | `BACKEND_API_KEY` lệch với backend; header name sai. |
| Redis timeout | Firewall/Tailscale; trỏ nhầm replica read-only thay vì writer. |
| `[FATAL] TEMPLATES_ROOT` | Path template không có `terminal64.exe`; ổ chữ khác sau clone. |
| Slot không chạy / IPC | Session 0 / không interactive; path quá dài; thiếu quyền ghi `engineer\slots`. |
| Hai file `.env` | Cả root và `runner\.env` — loader ưu tiên một thứ tự; dễ **đọc nhầm** file đang dùng. |

Chi tiết sâu: [DIAGNOSTIC_RECIPES.md](DIAGNOSTIC_RECIPES.md), [QUY_TRINH_DOI_SERVER_RUNNER.md](QUY_TRINH_DOI_SERVER_RUNNER.md).

---

## Liên quan

- [RELEASE_FREEZE_CHECKLIST.md](RELEASE_FREEZE_CHECKLIST.md)  
- [CONFIG_MANIFEST_TEMPLATE.md](CONFIG_MANIFEST_TEMPLATE.md)  
- `tools\preflight_windows_runner.ps1`
