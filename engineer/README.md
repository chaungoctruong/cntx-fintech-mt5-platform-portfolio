# Engineer runtime wrappers

**Trạng thái:** bề mặt runtime **đang dùng** — thư mục này được worker Windows load trực tiếp. Không coi mọi thư mục con là dữ liệu thử nghiệm có thể xóa tùy tiện.

## Thuộc về sản phẩm gì

Mỗi bot production cần một **wrapper** nhỏ dưới `engineer/<bot_code>/` để `START_BOT` resolve `strategy_id` hoặc `bot_code`. Logic chiến lược thật nằm ở package bot ngoài repo runner (đường dẫn triển khai do tổ chức quy định).

Cấu trúc wrapper tối thiểu:

```text
engineer/<bot_code>/src/app/bootstrap.py
engineer/<bot_code>/src/app/runner_impl.py
```

## Quy tắc bắt buộc

- **Không** xóa các file wrapper đang được liệt kê inventory khi “dọn dẹp”.  
- **Không** nhét logic chiến lược đầy đủ vào wrapper — chỉ bootstrap / định tuyến.  
- **Không** đặt mật khẩu, token, API key, `.env`, hay vật liệu DPAPI trong `engineer/`.  
- **Không** clone `templates/verify-*` làm wrapper bot runtime.  
- **Không** dùng thư mục này để bypass slot lock, khớp login account, hay guard START.

## Inventory hiện tại (ví dụ)

```text
gsalgo_mt5_bot
  package bot thật: do triển khai cấu hình (thường dưới thư mục bot-trading riêng)
  required by: START_BOT cho GsAlgo
```

Cập nhật inventory khi thêm/bớt bot wrapper.

## Kiểm tra trước khi xóa / di chuyển

Từ thư mục gốc repo (có venv đã cài dependency runner):

```powershell
.\.venv\Scripts\python.exe -c "from runner.app.engine_loader import get_available_bot_codes; print(get_available_bot_codes())"
```

Nếu bot còn được Linux/backend gọi, `bot_code` tương ứng phải còn xuất hiện trong danh sách.

## Đọc thêm (trong repo này)

- [README.md](../README.md) — tổng quan sản phẩm Windows runner.  
- [runner/README.md](../runner/README.md) — luồng lệnh và module `runner/`.  
- [docs/DOCS_INDEX.md](../docs/DOCS_INDEX.md) — mục lục runbook và kiến trúc.  
- [runner/app/worker/bot_runner/run_main_flow/README.md](../runner/app/worker/bot_runner/run_main_flow/README.md) — map luồng START_BOT.

*Tài liệu contract wrapper từng có thể nằm ở path khác trong monorepo; nếu không thấy file trong `docs/` của repo này, làm theo quy trình nội bộ tổ chức.*
