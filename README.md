# Windows Runner - Tài liệu tổng cho toàn bộ `runner/`

## 1) Mục tiêu tài liệu này
File này là README tổng, dùng làm điểm vào chính để:
- onboard nhân viên mới,
- hiểu nhanh kiến trúc runner end-to-end,
- biết đọc module nào trước theo đúng thứ tự vận hành.

Toàn bộ logic runtime chính nằm trong thư mục `runner/`.

## 2) Runner làm gì?
Windows Runner là node thực thi bot MT5, nhận lệnh từ backend/control-plane, điều phối slot runtime, gửi lệnh xuống adapter MT5, rồi phát event/metrics ngược về hệ thống giám sát.

Luồng chuẩn:
1. Nhận command (`START_BOT`, `STOP_BOT`, `PLACE_ORDER`, ...).
2. Chọn slot phù hợp và kiểm tra điều kiện an toàn.
3. Launch hoặc điều khiển runtime/worker/adapter MT5.
4. Đồng bộ trạng thái (position/order/heartbeat).
5. Phát event + metrics cho backend/monitoring/alerting.
6. Tự reconcile và recovery khi slot/process/MT5 có sự cố.

## 3) Bản đồ module `runner/` (ưu tiên đọc)

### Tầng contract/schema
- `runner/schemas/README.md`: chuẩn dữ liệu command/event dùng toàn hệ.
- `runner/models/README.md`: domain model slot, state machine, resource policy.

### Tầng ingress + event
- `runner/command_channel/README.md`: cổng nhận lệnh HTTP/TCP và queue theo account.
- `runner/event_publisher/README.md`: phát event ra stream/backend.
- `runner/alerts/README.md`: cảnh báo lỗi quan trọng qua Telegram.

### Tầng điều phối runtime
- `runner/app/README.md`: các worker/orchestrator/gateway cốt lõi.
- `runner/services/README.md`: orchestration service-level cho node (node control, manager, recovery).
- `runner/slot_manager/README.md`: quản lý vòng đời slot và route command thực thi.
- `runner/runtime_launcher/README.md`: launch/stop runtime an toàn, snapshot/handoff.

### Tầng MT5 + safety + sync + observability
- `runner/mt5_adapter/README.md`: adapter giao tiếp MT5 (worker-managed/file bridge).
- `runner/risk_guard/README.md`: guard local (rate limit, basket, idempotency).
- `runner/state_sync/README.md`: đồng bộ state định kỳ, heartbeat, dedupe event.
- `runner/monitoring/README.md`: metrics, liveness watchdog, heartbeat tổng hợp.

## 4) Tài liệu kiến trúc bắt buộc đọc trước khi sửa hệ thống
Trước khi thay đổi kiến trúc runner, luồng START/STOP, verification, cleanup hoặc recovery, bắt buộc đọc:

- `AGENTS.md`
- `WINDOWS_RUNNER_CLUSTER_SPEC.md`
- `ARCHITECTURE_RUNNER.md`
- `docs/RUNNER_CONTROL_PLANE_SLOT_ARCHITECTURE.md`
- `docs/CURRENT_WINDOWS_RUNNER_PRODUCT_ARCHITECTURE.md`
- `docs/DEPRECATED_EXPERIMENTAL_PATHS.md`

## 5) Quy tắc vận hành an toàn (bản rút gọn)
- Không sửa schema command/event tùy ý; thay đổi contract phải đồng bộ 2 chiều backend-runner.
- Mọi transition trạng thái slot phải đi qua state machine và có event tương ứng.
- START/STOP luôn phải idempotent theo account/deployment.
- Lệnh execution phải đi qua risk guard trước khi vào MT5 adapter.
- Khi degraded/broken phải ưu tiên reconcile/recovery flow chuẩn, không “đụng tay” trực tiếp nếu chưa chẩn đoán đủ.
- Tuyệt đối không commit secret/env nhạy cảm vào repo.

## 6) Onboarding checklist cho nhân viên mới
1. Đọc mục 4 (tài liệu kiến trúc bắt buộc).
2. Đọc lần lượt:
   - `schemas` -> `models`
   - `command_channel` -> `slot_manager` -> `runtime_launcher` -> `mt5_adapter`
   - `state_sync` -> `event_publisher` -> `monitoring` -> `alerts`
3. Theo dõi 1 luồng đầy đủ: `START_BOT` -> `PLACE_ORDER` -> `STOP_BOT`.
4. Đối chiếu event phát ra ở từng bước (`BOT_WORKER_STARTED`, `POSITION_UPDATED`, `BOT_STOPPED`, ...).
5. Thực hành tình huống lỗi: worker chết, adapter mất, MT5 degraded để hiểu flow reconcile/recovery.

## 7) Phạm vi backup trong repo này
Bao gồm:
- `runner/`
- `engineer/templates/`
- `nssm-2.24/`
- scripts và dependency files liên quan dự án

Không bao gồm:
- `engineer/slots/` (dữ liệu runtime MT5)
- `runner/logs/` (log cục bộ)
- file env/secret local
- cache tạm thời

## 8) Tóm tắt 1 câu
`README.md` này là cổng điều hướng tổng cho toàn bộ Windows Runner, giúp đội mới nắm kiến trúc, đọc đúng thứ tự module và vận hành an toàn trong môi trường production.
