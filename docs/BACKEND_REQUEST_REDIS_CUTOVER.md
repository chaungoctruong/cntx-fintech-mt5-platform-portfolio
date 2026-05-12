# Yêu cầu gửi nhóm máy chủ — Chuyển đổi Redis

**Đối tượng:** quản trị máy chủ Linux / nhóm vận hành. **Từ:** vận hành runner Windows. **Ngày:** 2026-05-10.

Người vận hành runner Windows chuyển toàn bộ tài liệu này cho nhóm máy chủ. Đây là **nguồn thống nhất** — không cần đọc thêm tài liệu khác để hiểu phạm vi.

---

## Tóm tắt một dòng

Runner Windows cần máy chủ **đẩy lệnh** vào luồng / danh sách Redis. Cần cài Tailscale + ACL Redis để runner Windows đọc đúng **hàng đợi** theo `NODE_ID`.

---

## Làm rõ kiến trúc (máy chủ trả lời **trước** khi cấu hình)

Chưa đủ thông tin về luồng tín hiệu TradingView → runner. Ba câu cần xác nhận:

### 1. Tín hiệu TradingView đi đường nào tới worker?

```
Móc nối TradingView → máy chủ → ??? → runner Windows → worker → MT5
```

Phần `???` là gì?

- **(A)** Khác — mô tả nếu máy chủ còn kênh nội bộ không qua Redis (runner Windows trong repo này **không** dùng kênh đó cho hàng đợi lệnh).
- **(B)** Luồng / danh sách Redis — máy chủ `XADD` / `LPUSH` vào `mt5:runner:{runner_id}:commands`, runner **tiêu thụ** đọc (**chuẩn**).
- **(C)** Máy chủ có thể có nhiều kênh; runner Windows chỉ tiêu thụ **(B)**.
- **(D)** Khác — vui lòng mô tả.

### 2. Mô hình phân phối (*fan-out*)

Một tín hiệu → bao nhiêu worker?

- **(A)** Theo người dùng / tài khoản — máy chủ định tuyến theo đăng ký, mỗi worker chỉ nhận lệnh của tài khoản mình.
- **(B)** Phát rộng — tín hiệu chiến lược → mọi người đăng ký (100+ worker cùng lúc).
- **(C)** Lai — máy chủ phát rộng + lọc theo từng runner.

### 3. Yêu cầu độ trễ tín hiệu → `PLACE_ORDER` trên MT5

- **(A)** dưới 500 ms (chiến lược M5/M15 thông thường).
- **(B)** dưới 100 ms (scalp M1, tần suất cao).
- **(C)** 1–2 giây chấp nhận được (swing H1/H4/D1).

→ **Ba câu trả lời quyết định kiến trúc:**

- Độ trễ thấp hoặc phát rộng → bắt buộc luồng Redis + Tailscale (runner Windows chỉ đọc Redis cho hàng đợi lệnh).
- Nếu máy chủ vẫn có đường giao lệnh chỉ qua HTTP cho hệ khác, đường đó **không** thay thế Redis cho runner Windows trong repo này.

---

## Việc cần làm phía Linux (sau khi xác nhận kiến trúc)

### 0. An ninh — luân chuyển bí mật **đã lộ** trong chat AI (chặn tiến độ)

File `.env` vận hành thật bị dán vào chat ngày 2026-05-10. Các bí mật dưới đây coi là **đã lộ**:

| Bí mật | Việc cần làm |
|--------|----------------|
| `APP_SECRET_KEY` | Luân chuyển (sẽ vô hiệu phiên đăng nhập) |
| `BACKEND_API_KEY` | Luân chuyển, hỗ trợ cửa sổ chuyển đổi cả khóa cũ và mới |
| `POSTGRES_PASSWORD` | `ALTER USER ...` |
| Mật khẩu Redis | Luân chuyển ACL + tạo lại người dùng `runner_win` với mật khẩu mới |
| `TELEGRAM_BOT_TOKEN` + `SYSTEM_BOT_TOKEN` | BotFather `/revoke` + `/token` |
| `GEMINI_API_KEY` | Google AI Studio thu hồi + tạo lại |
| `BROKER_API_CTRADER_SHARED_KEY` | Phối hợp chủ dịch vụ cầu nối cTrader |

Chi tiết: `docs/SECRET_ROTATION_CHECKLIST.md`. Phải làm **trước** khi triển khai bất kỳ thay đổi nào khác.

### 1. Cài Tailscale trên máy chủ Linux (VPS)

```bash
curl -fsSL https://tailscale.com/install.sh | sh
sudo tailscale up --auth-key=<TS_AUTH_KEY> --hostname=cntx-backend-prod
tailscale ip -4
# Ghi lại IP, ví dụ 100.64.0.10
```

### 2. Gắn Redis vào giao diện Tailscale (**không** lộ công khai)

Nếu Redis chạy Docker Compose:

```yaml
services:
  redis:
    ports:
      - "127.0.0.1:6379:6379"
      - "100.64.0.10:6379:6379"   # IP Tailscale
    command: redis-server --requirepass "${REDIS_PASSWORD}" --bind 0.0.0.0
```

Hoặc máy vật lý `/etc/redis/redis.conf`:

```
bind 127.0.0.1 100.64.0.10
protected-mode yes
requirepass <MẬT_KHẨU_MỚI_SAU_LUÂN_CHUYỂN>
```

Khởi động lại Redis. **Xác minh:**

```bash
redis-cli -h 100.64.0.10 -a <pass> ping
# Kỳ vọng: PONG
```

### 3. Tạo người dùng ACL riêng cho runner Windows

```redis
ACL SETUSER runner_win on ><RUNNER_WIN_PASSWORD> \
  ~mt5:runner:runner-win-test-01:* \
  ~mt5:event:* \
  ~mt5:lock:* \
  +ping +xread +xreadgroup +xack +xclaim +xpending +xlen +xinfo \
  +xadd +set +get +del +expire +exists \
  -@dangerous

ACL SAVE
```

**Xác minh:**

```bash
redis-cli -h 100.64.0.10 --user runner_win -a <pass> ping
# Kỳ vọng: PONG
```

### 4. Xác minh luồng gửi lệnh từ máy chủ

Đây là điểm then chốt — runner đăng ký luồng `mt5:runner:runner-win-test-01:commands`. Máy chủ phải `XADD` vào đúng khóa này khi nhận tín hiệu TradingView.

Câu hỏi cho lập trình viên máy chủ:

- Tệp mã nào xử lý móc nối TradingView?
- Hiện đã đẩy gói tin vào luồng / danh sách Redis đúng khóa chưa? Có kênh phụ nào không dùng Redis không?
- Mẫu khóa luồng khớp cấu hình runner: `mt5:runner:{NODE_ID}:commands` và `mt5:runner:{NODE_ID}:verification`?
- Nhóm tiêu thụ + `XREADGROUP` / danh sách chờ (*PEL*) đã nối dây chưa?

Nếu chưa nối đẩy Redis → cần lập trình viên máy chủ làm trước, sau đó runner Windows mới nhận được lệnh.

### 5. (Tuỳ chọn) Tên miền phụ trỏ thẳng máy chủ

Runner Windows vẫn gọi HTTP cho khởi tạo, gói, nhịp tim, sự kiện. Nếu Vercel hết thời gian chờ trên các đường dẫn dài, có thể thêm **tên miền phụ trỏ thẳng VPS** cho `BACKEND_URL` / `RUNNER_CONTROL_PLANE_URL` (TLS, thời gian chờ hợp lý). **Không** thay Redis cho hàng đợi lệnh — nhận lệnh vẫn **chỉ** Redis.

Nếu từng có ý tưởng nhiều “kênh vận chuyển” cho hàng đợi: **chỉ** `redis_queue` có ý nghĩa; giá trị khác không đổi hành vi (xem `AGENTS.md`).

```bash
# Bản ghi DNS kiểu A:
runner-api.cntxlabs.com → 103.56.161.178

# Cài Caddy (tự TLS Let's Encrypt, cấu hình gọn hơn nginx):
apt install caddy

# /etc/caddy/Caddyfile:
runner-api.cntxlabs.com {
    reverse_proxy localhost:8001 {
        transport http {
            read_timeout 5m
            write_timeout 5m
        }
    }
}

systemctl restart caddy
```

**Xác minh:**

```bash
curl https://runner-api.cntxlabs.com/api/v2/health
# Kỳ vọng: 200 OK
```

Đánh đổi: nếu bỏ qua mục này, vẫn có thể dùng Vercel cho các yêu cầu HTTP ngắn; nếu hết thời gian chờ, dùng tên miền phụ như trên. Hàng đợi lệnh vẫn **chỉ** Redis.

### 6. Bàn giao cho vận hành runner Windows

Khi các bước phía Linux xong, gửi:

```yaml
delivery:
  tailscale:
    auth_key_for_windows: tskey-XXX  # dùng một lần
    backend_tailscale_ip: 100.64.0.10
  redis:
    user: runner_win
    password: <MẬT_KHẨU_RUNNER_WIN_MỚI>
    url: redis://runner_win:<password>@100.64.0.10:6379/0
    streams:
      command: mt5:runner:runner-win-test-01:commands
      verification: mt5:runner:runner-win-test-01:verification
  backend_api_key: <KHÓA_MỚI_SAU_LUÂN_CHUYỂN>
  backend_url_for_event_publish: https://runner-api.cntxlabs.com  # hoặc vẫn Vercel nếu bỏ qua mục 5
  confirm:
    - backend_publishes_commands_to_redis: yes/no
    - optional_direct_http_base_url_configured: yes/no
    - tested_dispatch_test_signal: yes/no
```

Định dạng trên chỉ là gợi ý — gửi thư / tin nhắn cũng được, miễn đủ thông tin.

---

## Lộ trình đề xuất

| Ngày | Việc | Phụ trách |
|------|------|------------|
| 1 | Trả lời 3 câu kiến trúc | Lập trình viên máy chủ |
| 1 | Luân chuyển bí mật mục 0 | Quản trị máy chủ |
| 2 | Tailscale + gắn Redis mục 1–2 | Quản trị máy chủ |
| 2 | ACL `runner_win` mục 3 | Quản trị máy chủ |
| 2–3 | Xác minh gửi lệnh Redis mục 4 | Lập trình viên máy chủ |
| 3 | (Tuỳ chọn) HTTP trực tiếp cho API ngắn mục 5 | Quản trị máy chủ |
| 3 | Bàn giao mục 6 | Quản trị máy chủ |
| 4 | Chuyển đổi runner Windows (~10 phút) | Vận hành Windows |
| 4–10 | Giám sát 7 ngày | Cả hai bên |

---

## Không đụng vào

- Triển khai Vercel cho Mini App người dùng — giữ nguyên.
- Mã nguồn máy chủ ngoài bí mật + phần nối đẩy Redis nếu cần.
- Mã runner Windows: nhận lệnh **chỉ Redis** (xem `AGENTS.md`); HTTP vẫn dùng cho API ngắn.

---

## Câu hỏi và hoàn tác

**Hỏi: Nếu Tailscale trục trặc hoặc Redis tắt?**  
**Đáp:** Bot ngừng nhận lệnh cho đến khi Redis ổn. Runner **không** có kênh dự phòng khác cho hàng đợi lệnh. Giữ HTTPS máy chủ ổn cho nhịp tim / sự kiện nếu cần.

**Hỏi: Nếu chuyển đổi thất bại?**  
**Đáp:** Khôi phục bản sao `.env` + khởi động lại NSSM — chỉ hoàn tác tệp cấu hình; hàng đợi lệnh vẫn chỉ Redis theo `AGENTS.md`.

**Hỏi: Bao nhiêu máy ảo Windows sẽ mở rộng?**  
**Đáp:** Người dùng xác nhận hướng hàng trăm máy lâu dài. Giai đoạn này chỉ một máy Windows + một máy chủ Linux. Khi mở rộng trên 50 máy có thể chuyển Tailscale → Headscale (tự host mã mở) để vượt hạn mức miễn phí 100 thiết bị.

**Hỏi: Tại sao không dùng nginx mà chọn Caddy?**  
**Đáp:** Caddy tự chứng chỉ Let's Encrypt + vài dòng cấu hình thay vì nhiều dòng nginx + lịch gia hạn chứng chỉ. Cùng kết quả, đơn giản hơn.

---

**Tài liệu tham chiếu (trong repo runner Windows):**

- `docs/REDIS_CUTOVER_RUNBOOK.md` — thực hiện phía Windows sau khi máy chủ bàn giao.
- `docs/SECRET_ROTATION_CHECKLIST.md` — chi tiết mục 0.
- `docs/BACKEND_LEASE_SPEC.md` — cho thuê đăng nhập phân tán (trong backend có thể đã có, mặc định tắt).
- `docs/LOGGING_CONVENTION.md` + `docs/DIAGNOSTIC_RECIPES.md` — quy ước nhật ký vận hành thật.

**Liên hệ:** nhóm vận hành runner Windows. Khi xong bàn giao mục 6, báo để chuyển đổi trong ~10 phút.
