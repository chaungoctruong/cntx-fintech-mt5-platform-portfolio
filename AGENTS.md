# AGENTS.md — Runner MT5 Windows (`hethongwindownsmt5`)

Đây là **chính sách kỹ thuật** (bắt buộc đọc trước khi chỉnh luồng lệnh hoặc Redis). Hướng dẫn đầy đủ cho nhân viên: [README.md](README.md) · danh mục tài liệu: [docs/DOCS_INDEX.md](docs/DOCS_INDEX.md).

## Cách gửi lệnh (chuẩn duy nhất)

- **Lệnh điều khiển bot và việc xác minh (verification)** chỉ được runner **lấy từ Redis** (danh sách và/hoặc luồng — *stream* — theo biến môi trường `RunnerEnv`, ví dụ khóa `MT5_RUNNER_COMMAND_QUEUE`, `MT5_RUNNER_VERIFICATION_QUEUE`). Phải cấu hình **`REDIS_URL` hoặc `BOT_COMMAND_QUEUE_REDIS_URL`** (máy ghi — *writer*) và giữ **tên hàng đợi khớp** với **`NODE_ID` / `RUNNER_ID`**.
- Trong file `.env` nên đặt rõ **`RUNNER_TRANSPORT=redis_queue`** và **`RUNNER_COMMAND_TRANSPORT=redis_queue`**. Mọi giá trị khác runner **bỏ qua** (ghi **một lần** cảnh báo trong log khi khởi động); **không** làm đổi quy tắc “chỉ Redis” cho lệnh.
- **HTTPS tới máy chủ Linux (backend)** vẫn dùng cho các gọi API thông thường (đăng ký, nhịp tim — *heartbeat*, gói cấu hình — *bundle*, gửi sự kiện, gọi ngược — *callback*). Đường HTTPS **không** được coi là **hàng đợi lệnh thứ hai** cho runner.

## Đọc tiếp ở đâu

| Nội dung cần | File |
|--------------|------|
| README sản phẩm (16 mục, mẫu hỗ trợ) | [README.md](README.md) |
| Danh sách biến môi trường (không chứa bí mật thật) | [runner/config/live_backend.env.example](runner/config/live_backend.env.example) |
| Mục lục & sổ tay vận hành | [docs/DOCS_INDEX.md](docs/DOCS_INDEX.md) |
| Mục lục trong thư mục `runner/` + **3 luồng** lệnh | [runner/README.md](runner/README.md) |
| Số phiên bản phát hành | [VERSION](VERSION) |
