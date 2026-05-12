# runner/tools — Tiện ích CLI / script

## 1) Mục tiêu
Script nhỏ chạy tay hoặc trong CI để **in version**, kiểm tra nhanh, đồng bộ env — không phải tiến trình runtime của bot.

**Tài liệu sản phẩm:** [README repo](../../README.md) · [AGENTS.md](../../AGENTS.md) · [mục lục `runner/`](../README.md).

## 2) File hiện có

| File | Việc |
|------|------|
| `print_version.py` | In thông tin phiên bản runner (dùng khi support yêu cầu “đang chạy bản nào”). |
| `__init__.py` | Package marker. |

## 2b) Script vận hành ở gốc repo
Nhiều script **preflight / log / đồng bộ env** nằm trong [`../../tools/README.md`](../../tools/README.md) (thư mục `tools/` cạnh `runner/`), không nằm trong `runner/tools/`. Khi train nhân viên: phân biệt **thư mục này** (Python package nhỏ) với **`tools/` repo**.

## 3) Liên kết
- [`../README.md`](../README.md) — mục lục `runner/`.
