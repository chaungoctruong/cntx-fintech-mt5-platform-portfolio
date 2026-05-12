# Đặc tả — Cho thuê đăng nhập phân tán (phía máy chủ điều khiển)

**Mục đích:** ngăn cùng một lần đăng nhập MT5 chạy đồng thời trên hai nút runner. Đây là vấn đề kiến trúc của hệ thống dịch vụ đám mây phân tán; runner **không thể** tự siết chặt chỉ bằng khóa tệp vì các runner nằm trên các máy ảo khác nhau.

**Người đọc:** nhóm phát triển máy chủ điều khiển Linux.

**Trạng thái:** chưa triển khai. Rà soát `docs/DIAGNOSTIC_RECIPES.md` xếp đây là rủi ro số 1 khi mở rộng vận hành thật.

---

## 1. Vấn đề

Môi giới MT5 có thể từ chối hoặc ngắt kết nối bất thường khi một phiên đăng nhập đăng nhập từ hai địa chỉ IP cùng lúc:

- Vị thế bị tách giữa hai terminal — số dư tài khoản hiển thị khác nhau, lệnh bị thực thi trùng hoặc đóng “ảo”.
- Môi giới tự gắn cờ cả hai IP → có thể cấm dải IP trung tâm dữ liệu (xem [diễn đàn MQL5 464652](https://www.mql5.com/en/forum/464652)).
- Một số môi giới (XM, Exness) thu hồi mã phiên → cả hai terminal bị đăng xuất → cần đăng nhập lại bằng tay.

Hiện tại hệ thống có:

- ✅ **Trong một runner:** `runtime_owner_token` lưu trong `active_jobs/<account>.json` → trong cùng một nút, chỉ một tiến trình worker sở hữu slot.
- ❌ **Giữa các nút:** nếu máy chủ gửi `START_BOT` cho cùng `account_login` tới nút A và nút B (do lỗi định tuyến, thử lại, hoặc ép tay) → **cả hai** cùng đăng nhập → vỡ vị thế.

## 2. Yêu cầu

Máy chủ điều khiển phải đảm bảo **tại mọi thời điểm**, mỗi `account_login` chỉ được đăng nhập trên đúng một nút runner. Cụ thể:

### 2.1 Nơi lưu cho thuê (*lease store*)

Dùng Redis (đã có trong stack) hoặc khóa tư vấn Postgres. Ưu tiên Redis vì độ trễ thấp và có TTL gốc.

- Khóa: `mt5:login_lease:{login}`
- Giá trị: JSON `{"runner_id": "win-vps-01", "command_id": "cmd_xxx", "leased_at": <epoch>, "broker": "XM", "server": "XM-Real-23"}`
- TTL: 60 giây (gia hạn khoảng mỗi 20 giây qua nhịp tim)

### 2.2 Luồng chiếm (*acquire*) — trước khi gửi `START_BOT`

```python
def acquire_login_lease(login: str, runner_id: str, command_id: str) -> bool:
    key = f"mt5:login_lease:{login}"
    payload = json.dumps({"runner_id": runner_id, "command_id": command_id, "leased_at": time.time()})
    # SET NX EX — nguyên tử; True chỉ khi khóa còn trống
    return bool(redis.set(key, payload, nx=True, ex=60))
```

Nếu trả về `False` → đã có chủ sở hữu → không gửi `START_BOT` mới. Trả `409 LOGIN_BUSY` cho phía gọi (giao diện), kèm thông tin chủ hiện tại từ Redis.

### 2.3 Luồng gia hạn (*renew*) — định kỳ khi runner còn sống

Máy chủ nhận sự kiện `HEARTBEAT` từ runner (mỗi 5–10 giây). Khi sự kiện có `payload.event_type == "HEARTBEAT"` và `account_id == login`:

```python
def renew_login_lease(login: str, runner_id: str) -> bool:
    key = f"mt5:login_lease:{login}"
    raw = redis.get(key)
    if not raw:
        return False  # hết hạn cho thuê; runner mồ côi, phải STOP
    current = json.loads(raw)
    if current["runner_id"] != runner_id:
        return False  # người khác giữ; runner mồ côi, phải STOP
    redis.expire(key, 60)
    return True
```

Nếu trả về `False` → máy chủ gửi `STOP_BOT` cho runner đó (dọn mồ côi). Runner phải tuân `STOP_BOT` và tắt slot.

### 2.4 Luồng giải phóng (*release*)

Khi máy chủ nhận sự kiện `BOT_STOPPED` hoặc `SLOT_RELEASED` cho `login`:

```python
def release_login_lease(login: str, runner_id: str) -> None:
    key = f"mt5:login_lease:{login}"
    raw = redis.get(key)
    if raw and json.loads(raw)["runner_id"] == runner_id:
        redis.delete(key)
```

Cũng cần giải phóng khi runner bị gỡ đăng ký (mất nhịp tim 90 giây).

### 2.5 Trường hợp biên bắt buộc xử lý

| Trường hợp | Hành vi đúng |
|------------|---------------|
| Runner sập giữa lúc đang giữ cho thuê | TTL 60 giây hết hạn → máy chủ được phép cấp cho runner khác. Runner sập rồi sống lại phải thấy cho thuê không còn của mình → **không** đăng nhập lại. |
| Máy chủ khởi động lại mất trạng thái bộ nhớ | Redis là nguồn chuẩn, không lưu trạng thái cho thuê chỉ trong RAM máy chủ. |
| Mạng chia cắt giữa máy chủ và Redis | Chặn mọi `START_BOT` cho đến khi Redis hoạt động lại (đóng an toàn — *fail-closed*, **không** mở rộng rủi ro — *fail-open*). |
| Người dùng đổi mật khẩu sàn → cùng login từ hai nguồn | Cho thuê vẫn theo `login`, không theo mật khẩu. Logic đúng — đảm bảo một phiên đăng nhập. |
| Chuyển có kế hoạch giữa hai runner | Máy chủ chủ động: gửi `STOP_BOT` cho A → đợi sự kiện `BOT_STOPPED` → giải phóng cho thuê → chiếm cho B → gửi `START_BOT` cho B. |
| Chuyển dự phòng khi runner A im lặng | TTL hết hạn → máy chủ tự gửi lại cho runner B. Runner A nếu sống lại phải thấy cho thuê không phải của mình → dừng cục bộ. |

## 3. Phía runner — đã sẵn sàng hỗ trợ

Runner hiện có:

- `runtime_owner_token` trong `active_jobs` (sở hữu theo tiến trình).
- Sự kiện nhịp tim gửi lên máy chủ mỗi 5 giây (`runner/app/worker/bot_runner/heartbeat.py`).
- Xử lý `STOP_BOT` tắt êm qua `runner/services/runner_manager.py`.

Chỉ cần máy chủ triển khai đúng các luồng trên — **không** cần đổi mã runner.

**Tuỳ chọn — phòng thủ thêm ở runner** (nếu sau này muốn chắc chắn hơn):

- Trước `mt5.login()`, runner gọi API máy chủ `GET /lease/{login}` → nếu cho thuê thuộc runner khác → tự từ chối + ghi nhật ký CRITICAL → máy chủ đã gửi nhầm.
- Kiểm tra này chạy trong tiến trình worker; nếu thất bại thì worker thoát + slot về trạng thái sạch.

Đây chỉ là lớp phòng thủ phụ — siết chặt chính vẫn ở luồng *acquire* phía máy chủ.

## 4. Kịch bản thử

Nhóm máy chủ cần xác minh trước khi đưa vào vận hành thật:

- [ ] **Đường vui:** gửi `START_BOT` cho login X → chiếm được cho thuê → ghi nhật ký khóa cho thuê → gia hạn qua nhịp tim → `STOP_BOT` → giải phóng cho thuê.
- [ ] **Gửi đồng thời:** hai yêu cầu giao diện `START_BOT` cùng login X → một thắng, một nhận `409 LOGIN_BUSY` kèm chủ hiện tại.
- [ ] **Phục hồi sau sập:** runner A giữ cho thuê → SIGKILL → sau 60 giây cho thuê hết hạn → máy chủ gửi cho runner B → không cần can thiệp tay.
- [ ] **Chia cắt mạng:** Redis không tới được từ máy chủ → mọi `START_BOT` bị chặn với `503` → khi Redis lên lại, gửi lệnh tiếp tục.
- [ ] **Chuyển máy:** gửi `STOP_BOT` cho A → đợi `BOT_STOPPED` → giải phóng → chiếm cho B → `START_BOT` B → không chồng lấn thời gian.
- [ ] **Phát hiện runner cũ:** nhịp tim A chết giữa vòng lặp → sau 90 giây máy chủ gỡ đăng ký → giải phóng cho thuê → B nhận cho thuê (không chồng lấn).

## 5. Giám sát và cảnh báo

Máy chủ nên công bố chỉ số:

- `mt5_login_lease_active{runner_id, broker}` — đo số cho thuê đang giữ.
- `mt5_login_lease_acquire_failures_total{reason}` — đếm `LOGIN_BUSY` / `REDIS_DOWN`.
- `mt5_login_lease_orphaned_total` — đếm trường hợp TTL hết mà runner vẫn sống (báo mất đồng bộ runner–máy chủ).

Cảnh báo nghiêm trọng:

- `mt5_login_lease_orphaned_total > 0` trong một phút → Telegram + gọi ca trực.

## 6. Lộ trình đề xuất

1. **Tuần 1:** nhóm máy chủ rà đặc tả này, thống nhất Redis so với khóa tư vấn Postgres.
2. **Tuần 2:** triển khai `acquire` / `renew` / `release` + kịch bản thử 1, 2.
3. **Tuần 3:** triển khai kịch bản 3–6 (nhánh lỗi).
4. **Tuần 4:** triển khai môi trường thử với canary một khách → quan sát 7 ngày → vận hành thật.

**Phụ trách:** nhóm máy chủ. **Người rà soát:** nhóm runner + DevOps ca trực. **Cập nhật:** 2026-05-10.

## 7. Tham chiếu

- Đề xuất từ rà soát phía runner: [docs/DIAGNOSTIC_RECIPES.md](DIAGNOSTIC_RECIPES.md) — rủi ro số 1.
- Cộng đồng MQL5: IP VPS bị cấm khi cùng login nhiều IP — [diễn đàn 464652 trang 3](https://www.mql5.com/en/forum/464652/page3).
- Mẫu ngành: idempotent + cho thuê — [blog EquatorOps](https://equatorops.com/resources/blog/idempotency-business-layer).
