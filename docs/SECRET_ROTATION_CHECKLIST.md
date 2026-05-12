# Danh sách kiểm tra luân chuyển bí mật

**Điều kiện kích hoạt:** ngày 2026-05-10, file `.env` vận hành thật của máy chủ Linux bị dán nguyên văn vào cuộc trò chuyện với trợ lý AI. Mọi bí mật bên dưới phải coi là **đã lộ** và phải **luân chuyển** trước khi triển khai bất kỳ thay đổi nào khác.

**Phụ trách:** quản trị máy chủ Linux + vận hành runner Windows.

**Thời gian dự kiến:** 2–3 giờ tổng (chia theo phụ thuộc chặn tiến độ).

---

## 0. Quy tắc luân chuyển

1. **KHÔNG xóa khóa cũ ngay lập tức**. Tạo khóa mới song song, triển khai mọi dịch vụ dùng khóa mới, xác minh, rồi mới thu hồi khóa cũ.
2. **KHÔNG dán khóa mới vào chat AI** (kể cả chat riêng). Dùng trình quản lý mật khẩu (1Password, Bitwarden, Doppler) hoặc tệp cục bộ.
3. **Thứ tự luân chuyển rất quan trọng** vì có phụ thuộc. Làm tuần tự theo mục 1–7 dưới đây.
4. **Thử lại sau mỗi lần luân chuyển** trước khi sang khóa tiếp theo. Nếu hỏng → hoàn tác ngay khóa đó.

---

## 1. Mã thông báo bot Telegram (làm trước, độc lập, nhanh)

**Đã lộ**:
- `TELEGRAM_BOT_TOKEN=8768154090:AAH...` (bot giao dịch Spider AI)
- `SYSTEM_BOT_TOKEN=8766910738:AAH...`

**Các bước**:

1. Mở Telegram, trò chuyện với `@BotFather`
2. `/mybots` → chọn `Spider_AI_trading_bot`
3. `API Token` → `Revoke current token` → xác nhận → BotFather trả mã mới
4. Lưu mã mới vào trình quản lý mật khẩu
5. Lặp lại với SYSTEM_BOT_TOKEN
6. Cập nhật biến môi trường máy chủ Linux, triển khai
7. **Xác minh:** gửi tin nhắn từ người dùng vào bot → máy chủ nhận sự kiện đúng

**Hậu quả nếu luân chuyển sai**: bot Telegram không trả lời tin nhắn. Dễ hoàn tác.

---

## 2. Khóa API Gemini (độc lập, nhanh)

**Đã lộ**: `GEMINI_API_KEY=AIzaSyC0MAdom1dq3CItsNhUPozRvelFz-KQUkY`

**Các bước**:

1. Đăng nhập https://aistudio.google.com/app/apikey
2. Tìm khóa đang dùng → **Delete** (thu hồi ngay, bên tấn công không dùng được nữa)
3. **Create API Key** → chọn dự án → sao chép khóa mới
4. Cập nhật `GEMINI_API_KEY=...` ở biến môi trường máy chủ Linux, triển khai
5. **Xác minh:** kích hoạt một lần gọi qua chiến dịch AI care → phản hồi thành công

**Hậu quả nếu chậm**: chiến dịch AI care + gợi ý chat ngừng hoạt động khoảng 5 phút. Chấp nhận được.

**Cảnh báo:** hạn mức Google Gemini mặc định cho bậc miễn phí là 60 RPM. Nếu bên tấn công đã lạm dụng khóa cũ trước khi thu hồi, có thể đã hết hạn mức tháng — kiểm tra thanh toán.

---

## 3. Khóa dùng chung cầu nối cTrader (cần phối hợp)

**Đã lộ**: `BROKER_API_CTRADER_SHARED_KEY=t4n...`

**Các bước**:

1. Liên hệ chủ dịch vụ cầu nối cTrader tại `127.0.0.1:8081`
2. Tạo khóa dùng chung mới (`openssl rand -base64 32`)
3. Cập nhật **đồng thời** cả hai phía:
   - Cầu nối cTrader: thay khóa trong tệp cấu hình cầu nối
   - Biến môi trường máy chủ Linux `.env`: `BROKER_API_CTRADER_SHARED_KEY=<new>`
4. Khởi động lại cả hai dịch vụ
5. **Xác minh:** một giao dịch thử cTrader thành công

**Hậu quả**: luồng môi giới cTrader dừng trong cửa sổ chuyển đổi (vài giây).

---

## 4. Mật khẩu Redis (phụ thuộc chặn — chuyển runner sang Redis)

**Đã lộ**: `bycOuF-2Uf-M329peoWwWsgW8VjV9tIrBV4O8WqDxfItpfzyEJZkEQVx9xxNvFVz`

**Các bước**:

### 4a. Tạo mật khẩu mới
```bash
openssl rand -base64 48 | tr -d '/+=' | head -c 48
```

### 4b. Cập nhật cấu hình Redis

Nếu Redis chạy trong Docker compose:
```yaml
# docker-compose.yml
services:
  redis:
    command: redis-server --requirepass "${REDIS_PASSWORD}"
    environment:
      - REDIS_PASSWORD=<NEW_PASSWORD>
```

Hoặc nếu Redis bare metal:
```bash
redis-cli
> CONFIG SET requirepass "NEW_PASSWORD"
> CONFIG REWRITE
```

### 4c. Cập nhật biến môi trường máy chủ

Sửa file `.env` máy chủ Linux:
```ini
REDIS_URL=redis://:<NEW_PASSWORD>@redis:6379/0
REDIS_WRITE_URL=redis://:<NEW_PASSWORD>@redis:6379/0
BOT_COMMAND_QUEUE_REDIS_URL=redis://:<NEW_PASSWORD>@redis:6379/0
```

### 4d. Khởi động lại cụm máy chủ
```bash
docker-compose restart backend
```

### 4e. Tạo người dùng ACL riêng cho runner (**không** tái sử dụng người dùng mặc định)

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

### 4f. Xác minh

```bash
# Nội bộ máy chủ:
docker exec -it backend redis-cli -h redis -a "<new_password>" ping
# Kỳ vọng: PONG

# ACL runner:
docker exec -it backend redis-cli -h redis --user runner_win -a "<runner_win_password>" ping
# Kỳ vọng: PONG
```

**Hậu quả**: máy chủ tải lại ~30 giây.

**Phụ thuộc:** phải xong trước khi runner Windows chuyển sang vận chuyển Redis (vì runner cần `RUNNER_WIN_PASSWORD`).

---

## 5. PostgreSQL Password

**Đã lộ**: `POSTGRES_PASSWORD=xLP6bpMKCyGpDpHQYlSl5txdFmmxyo1W`

**Các bước**:

```sql
-- Trong psql với quyền quản trị:
ALTER USER spider_ai_app_test WITH PASSWORD '<new_password>';
```

Cập nhật biến môi trường máy chủ Linux:
```ini
POSTGRES_PASSWORD=<new_password>
```

Khởi động lại máy chủ:
```bash
docker-compose restart backend
```

**Hậu quả**: hồ kết nối máy chủ tải lại ~30 giây.

**Xác minh**: `docker logs backend | tail -50` → không có `password authentication failed`.

---

## 6. `BACKEND_API_KEY` (chặn tiến độ đối với runner)

**Đã lộ**: `cG1WSZsytfbzQK19V7rDJ0CYC6MQxF2EhxRnH5rqX0fULnmcajidmdUKbyx4HRZG`

Đây là khóa xác thực header giữa runner và máy chủ.

**Các bước**:

### 6a. Tạo khóa
```bash
openssl rand -base64 48 | tr -d '/+=' | head -c 48
```

### 6b. Máy chủ chấp nhận đồng thời khóa cũ và mới (cửa sổ chuyển đổi)

Khuyến nghị: mã máy chủ tạm chấp nhận cả hai khóa để runner có thời gian chuyển:
```python
# Lớp trung gian xác thực máy chủ:
VALID_KEYS = {OLD_KEY, NEW_KEY}  # giữ cả hai trong giai đoạn chuyển
```

Triển khai máy chủ với cả hai khóa hợp lệ.

### 6c. Cập nhật runner Windows

Sửa `c:\hatang\hethongwindownsmt5\.env`:
```ini
BACKEND_API_KEY=<new_key>
```

Khởi động lại NSSM:
```powershell
Restart-Service -Name "CntxRunnerCluster" -Force
```

### 6d. Xác minh runner xác thực ổn

```powershell
.venv\Scripts\python.exe tools\log_query.py --since 60s --level WARNING --message "auth|401|403"
# Kỳ vọng: 0 dòng khớp
```

### 6e. Máy chủ thu hồi khóa cũ

Sau khi mọi runner đã chuyển (xác minh qua nhịp tim), máy chủ gỡ `OLD_KEY`:
```python
VALID_KEYS = {NEW_KEY}  # chỉ khóa mới
```

Triển khai máy chủ lần cuối.

---

## 7. `APP_SECRET_KEY` (làm cuối — ảnh hưởng rộng nhất)

**Đã lộ**: `XW8R_vEYq7FgxCTGmvmiI7foyrJiE0ciO5y9qbn5dGIvgFKf8j6Y6sXtN7JtRc67`

Đây là khóa ký phiên / JWT. Luân chuyển sẽ **vô hiệu mọi phiên đang hoạt động** — người dùng phải đăng nhập lại.

**Các bước**:

### 7a. Chọn khung giờ ít tải (đêm muộn)

### 7b. Tạo khóa
```bash
openssl rand -base64 64 | tr -d '/+=' | head -c 64
```

### 7c. Cập nhật biến môi trường máy chủ Linux
```ini
APP_SECRET_KEY=<new_key>
```

### 7d. Triển khai máy chủ
```bash
docker-compose restart backend
```

### 7e. Xác minh

- Người dùng đang hoạt động phải đăng nhập lại — đúng kỳ vọng
- Mini App: tải lại trang, đăng nhập lại → mã mới tạo được ổn
- Bot Telegram: không ảnh hưởng (không dùng `APP_SECRET_KEY`)

**Hậu quả**: tất cả người dùng phải đăng nhập lại một lần. Thông báo trước qua kênh Telegram hoặc biểu ngữ Mini App.

---

## 8. Xác minh sau luân chuyển

Sau khi luân chuyển xong mục 1–7:

```bash
# Máy chủ Linux
grep -E "APP_SECRET_KEY|BACKEND_API_KEY|POSTGRES_PASSWORD|REDIS_PASSWORD|TELEGRAM_BOT_TOKEN|SYSTEM_BOT_TOKEN|GEMINI_API_KEY|BROKER_API_CTRADER_SHARED_KEY" .env
# Xác minh: tất cả khác giá trị cũ trong lịch sử git / nhật ký chat
```

Thử khói tổng thể:
- [ ] Đăng nhập Mini App mới ổn
- [ ] Người dùng gửi tin → bot AI trả lời ổn (Telegram + Gemini)
- [ ] Nhịp tim máy chủ → runner ổn (`BACKEND_API_KEY`)
- [ ] Máy chủ → truy vấn Postgres ổn (`POSTGRES_PASSWORD`)
- [ ] Máy chủ → Redis đẩy / đăng ký ổn (`REDIS_PASSWORD`)
- [ ] Giao dịch cầu nối cTrader ổn (`BROKER_API_CTRADER_SHARED_KEY`)

---

## 9. Dọn dẹp sau luân chuyển

```bash
# Máy chủ Linux
# Sau 24h ổn định:
git rm --cached .env  # nếu lỡ commit, xóa khỏi git index
echo ".env" >> .gitignore  # đảm bảo gitignore

# Xóa file backup nếu có:
rm -f .env.bak .env.before_rotation_*
```

Rà soát kho GitHub:
- [ ] `git log --all -p | grep -E "<old_key_pattern>"` → đảm bảo không còn khóa cũ trong lịch sử
- [ ] Nếu có → dùng `git filter-repo` hoặc tạo kho mới

---

## 10. Dài hạn: trình quản lý bí mật

Sau khi luân chuyển xong, lên kế hoạch chuyển sang trình quản lý bí mật để tránh lặp lại kịch bản dán `.env` vào chat:

- **Doppler** (miễn phí 5 người) — luân chuyển một cú nhấp trên giao diện
- **HashiCorp Vault** (tự host, mã mở) — kiểm soát đầy đủ
- **AWS Secrets Manager** — nếu chạy trên AWS

Mỗi dịch vụ nạp bí mật khi chạy qua API thay vì chỉ tệp `.env`. Luân chuyển một cú → các dịch vụ tự nhận bản mới.

---

**Cập nhật lần cuối**: 2026-05-10. **Trạng thái**: chưa thực hiện, chờ quản trị máy chủ kích hoạt.
