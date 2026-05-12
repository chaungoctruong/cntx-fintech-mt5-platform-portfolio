# Configuration manifest — Windows MT5 Runner (template)

**Tiếng Việt:** mẫu manifest cấu hình (không secret) để clone server / scale node.

> **Mục đích:** đóng băng “hình dạng” cấu hình production để clone server / scale node mới **không đoán mù**.  
> **Quy tắc:** chỉ điền placeholder hoặc giá trị phi bí mật; secret/API key/password **không** ghi vào file này — lưu vault/secret manager.

Sao chép bảng dưới thành bản riêng (ví dụ `CONFIG_MANIFEST.<hostname>.md` **ngoài git** hoặc trong wiki nội bộ).

---

## Identity & release

| Field | Value (fill) |
|-------|----------------|
| **Server role** | `windows-mt5-runner` |
| **Hostname** | `<WINDOWS_HOSTNAME>` |
| **Public IP** | `<PUBLIC_IP_OR_NONE>` |
| **Private / Tailscale IP** | `<TAILSCALE_OR_LAN_IP>` |
| **Repo path** | `<DRIVE>:\path\to\hethongwindownsmt5` |
| **Git remote** | `<GIT_REMOTE_URL>` |
| **Branch / tag (release freeze)** | `<branch-or-tag e.g. v0.1.0>` |
| **Commit SHA (optional)** | `<40-char-sha>` |
| **VERSION file (repo)** | `<read from VERSION at tag>` |

---

## Runtime stack

| Field | Value (fill) |
|-------|----------------|
| **Python (recommended)** | `3.12.x` (64-bit, khớp MT5) |
| **Venv path** | `<repo>\.venv` |
| **requirements.txt pin date** | `<YYYY-MM-DD>` |
| **Env file path (production)** | `<repo>\.env` **hoặc** `<repo>\runner\.env` (một nơi duy nhất) |
| **Env template trong repo** | `runner\config\live_backend.env.example`, `.env.redis_template` |
| **Service manager** | `<NSSM service name OR manual OR other>` |
| **Interactive desktop required** | `yes/no` (MT5: thường **yes**) |

---

## Control plane & data plane (placeholders only)

| Field | Value (fill) |
|-------|----------------|
| **RUNNER_ID / NODE_ID** | `<runner-win-NN>` |
| **RUNNER_LABEL / RUNNER_HOST** | `<same-as-policy>` |
| **Backend base URL** | `https://<control-plane-host>` |
| **Redis URL (writer)** | `redis://<user>@<host>:<port>/<db>` — **không** paste password vào manifest |
| **Command transport** | `redis_queue` only (see `AGENTS.md` at repo root) |
| **Runner API prefix** | `/api/v2` (hoặc theo backend) |
| **Health / smoke URL (optional)** | `https://<control-plane-host>/api/v2/...` hoặc path nội bộ do backend định nghĩa |

---

## MT5 layout (Windows runner)

| Field | Value (fill) |
|-------|----------------|
| **RUNNER_TEMPLATES_ROOT / TEMPLATES_ROOT** | `<repo>\engineer\templates\templates` (hoặc path tuyệt đối) |
| **terminal64.exe (template)** | phải tồn tại dưới templates root |
| **RUNNER_SLOTS_ROOT / MT5_INSTANCES_DIR** | `<repo>\engineer\slots` (hoặc path tuyệt đối) |
| **Số slot vật lý (thư mục slot_*)** | `<N>` |
| **Max safe slots (vận hành)** | `<<= policy ceiling; đối chiếu runner/app/shared/config.py>` |
| **Per-node slot ceiling (code policy)** | document tại thời điểm freeze: đọc `RunnerEnv.max_slots` / comment trong example |

---

## Observability

| Field | Value (fill) |
|-------|----------------|
| **RUNNER_LOGS_DIR** | `<repo>\logs` (hoặc path tuyệt đối) |
| **Log tail / query tool** | `tools\log_query.py` |
| **Preflight script** | `tools\preflight_windows_runner.ps1` |

---

## Rollback note

- **Chỉ cấu hình/docs:** `git checkout -- <file>` hoặc `git revert <commit>` trên nhánh doc.  
- **Không** rollback Redis/DB/slot runtime bằng tay từ manifest này — dùng runbook `docs/QUY_TRINH_DOI_SERVER_RUNNER.md` và backup nội bộ.

---

## Sign-off (optional)

| Role | Name | Date |
|------|------|------|
| Release engineer | | |
| Ops / Windows owner | | |
