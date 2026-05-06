# runner/risk_guard - Nhiệm vụ và lớp chặn rủi ro cục bộ

## 1) Mục tiêu của module
`runner/risk_guard` là lớp bảo vệ cục bộ (local guard) để chặn các lệnh có rủi ro trước khi đi sâu vào execution.

Nhiệm vụ chính:
- Giới hạn tần suất đặt lệnh trong 1 phút.
- Giới hạn tần suất sửa lệnh trong 1 phút.
- Giới hạn số lệnh trong basket theo policy.
- Chống lệnh trùng bằng `idempotency_key`.

Nói ngắn gọn: đây là “van an toàn” ở runner trước khi cho lệnh chạm MT5 runtime.

## 2) File và vai trò

### `local_guard.py`
Chứa toàn bộ logic guard:
- `GuardDecision`:
  - Kết quả đánh giá guard gồm:
    - `allowed` (cho phép hay không)
    - `reason` (lý do chặn nếu bị từ chối)
- `LocalRiskGuard`:
  - Nhận `RiskPolicy` làm cấu hình guard.
  - Theo dõi cửa sổ 60 giây cho:
    - số lần `PLACE_ORDER`
    - số lần `MODIFY_ORDER`
  - Theo dõi `idempotency_key` trong 1 giờ để chống duplicate command.
  - Có thể persist idempotency ra file để không mất trạng thái khi process restart.

---

### `__init__.py`
Export API công khai:
- `GuardDecision`
- `LocalRiskGuard`

## 3) Các rule guard đang áp dụng

### Basket limit
- Dựa trên `policy.max_basket`.
- Nếu `basket_count >= max_basket` thì chặn với reason:
  - `basket_limit_exceeded`

### Order rate limit
- Dựa trên `policy.max_order_per_minute`.
- Nếu số `PLACE_ORDER` trong 60 giây vượt ngưỡng thì chặn:
  - `order_rate_limit_exceeded`

### Modify rate limit
- Dựa trên `policy.max_modify_per_minute`.
- Nếu số `MODIFY_ORDER` trong 60 giây vượt ngưỡng thì chặn:
  - `modify_rate_limit_exceeded`

### Idempotency guard
- Áp dụng cho `PLACE_ORDER`, `MODIFY_ORDER`, `CLOSE_ORDER`.
- Nếu thiếu key:
  - `missing_idempotency_key`
- Nếu key trùng trong cửa sổ lưu:
  - `duplicate_idempotency_key`
- Key hợp lệ sẽ được đánh dấu sau khi command được chấp nhận ở guard stage tương ứng.

## 4) Cơ chế lưu idempotency
- Có thể truyền `idempotency_path` khi tạo `LocalRiskGuard`.
- Guard sẽ:
  - load key cũ từ file (nếu có)
  - tự cắt key quá hạn (TTL 1 giờ)
  - ghi lại file atomically khi thêm key mới
- Mục tiêu: giảm rủi ro duplicate command sau restart/crash.

## 5) Luồng xử lý điển hình
1. Module phía trên gọi `validate_command(command_type, basket_count, idempotency_key)`.
2. Guard kiểm tra idempotency (với lệnh order/modify/close).
3. Guard kiểm tra rate/basket tùy loại command.
4. Trả `GuardDecision`:
   - `allowed=True` => cho đi tiếp.
   - `allowed=False` => chặn và trả reason rõ ràng.

## 6) Checklist train nhân viên mới
1. Nắm 3 nhóm chặn chính:
   - basket
   - rate limit
   - idempotency
2. Luôn truyền `idempotency_key` cho lệnh order/modify/close.
3. Khi bị chặn, đọc `reason` để biết nguyên nhân đúng:
   - `duplicate_idempotency_key`
   - `order_rate_limit_exceeded`
   - `modify_rate_limit_exceeded`
   - `basket_limit_exceeded`
4. Nếu cần giữ trạng thái chống duplicate qua restart, phải cấu hình `idempotency_path`.

## 7) Tóm tắt 1 câu để onboarding
`runner/risk_guard` là lớp guard cục bộ chặn lệnh vượt ngưỡng hoặc trùng idempotency, giúp giảm lỗi vận hành và tránh spam lệnh vào MT5.
