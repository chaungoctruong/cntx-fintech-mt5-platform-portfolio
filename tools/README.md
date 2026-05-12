# `tools/` — Script vận hành (gốc repo)

Đây **không** phải package [`runner/tools/`](../runner/tools/README.md) (CLI nhỏ in version). Thư mục này chứa script **PowerShell / Python** dùng khi triển khai, kiểm tra node, đồng bộ môi trường và đọc log.

Chính sách lệnh/Redis của hệ thống: [`../AGENTS.md`](../AGENTS.md). Tổng quan sản phẩm & runbook: [`../README.md`](../README.md) · [`../docs/DOCS_INDEX.md`](../docs/DOCS_INDEX.md).

## Bảng script hiện có

| File | Mục đích (tóm tắt) |
|------|---------------------|
| `preflight_windows_runner.ps1` | Kiểm tra điều kiện trước khi chạy runner trên Windows. |
| `collect_mt5_debug_logs.ps1` | Thu thập log MT5 phục vụ debug. |
| `clear_runtime_logs_for_new_run.ps1` | Dọn log runtime trước phiên chạy mới. |
| `log_query.py` | Truy vấn / lọc log (CLI). |
| `mt5_slot_lifecycle_probe.ps1` | Thăm dò vòng đời slot MT5. |
| `run_interactive_verification_guard.ps1` | Bảo vệ / hỗ trợ verification tương tác. |
| `setup_redis_host_178.ps1` | Thiết lập Redis trên host (môi trường 178). |
| `ssh_tunnel_178.py` | Tunnel SSH (môi trường 178). |
| `sync_host_178_env.ps1` | Đồng bộ biến môi trường host 178. |
| `sync_mt5_template_to_slots.ps1` | Đồng bộ template MT5 xuống các slot. |

Chi tiết tham số: mở từng file hoặc chạy `-Help` / `--help` nếu script hỗ trợ.

## Liên kết
- [`../runner/README.md`](../runner/README.md) — mục lục tài liệu `runner/`.
