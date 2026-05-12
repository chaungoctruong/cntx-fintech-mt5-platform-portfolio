# runner/monitoring - Nhiệm vụ và giám sát vận hành

Telemetry heartbeat / liveness / metrics — bổ sung quan sát cho node đã nhận lệnh qua **Redis** (chính sách [`../../AGENTS.md`](../../AGENTS.md)).

## 1) Mục tiêu của module
`runner/monitoring` là lớp giám sát sức khỏe runtime của runner, giúp:
- Phát heartbeat định kỳ để backend biết node còn sống.
- Theo dõi tình trạng liveness của MT5/worker/adapter theo từng slot.
- Tổng hợp chỉ số vận hành (slot, hàng đợi, event retry, tài nguyên).
- Phát hiện chuyển trạng thái quan trọng để tạo runtime log/event.

Nói ngắn gọn: đây là “hệ đo nhịp tim và sức khỏe” của node runner.

## 2) Các file chính và vai trò

### `heartbeat.py`
Chứa `HeartbeatAgent`:
- Chạy thread định kỳ theo `interval_sec`.
- Lấy `metrics_snapshot()` từ `slot_manager`.
- Có thể gắn thêm bot catalog vào heartbeat payload.
- Publish `RunnerEvent` loại `HEARTBEAT`.
- Theo dõi thay đổi trạng thái:
  - `scale_vps`
  - `mt5_recovery`
- Khi có thay đổi signature, phát thêm `RUNTIME_LOG` để audit/alert.

Ý nghĩa: vừa giữ nhịp monitoring đều đặn, vừa bắt được transition quan trọng.

---

### `mt5_liveness.py`
Là watchdog liveness chuyên sâu cho MT5 runtime:
- Định nghĩa:
  - `MT5LivenessState`: `healthy` / `degraded` / `broken`
  - `MT5RecyclePlan`: mức recycle (`worker`, `adapter`, `terminal`, hoặc full deployment)
  - `MT5LivenessReport`: báo cáo chi tiết theo slot
- `MT5TerminalLivenessWatchdog` kiểm tra:
  - active job có còn hợp lệ không
  - worker PID/adapter PID còn sống không
  - `terminal64.exe` có chạy đúng slot không
  - execution snapshot có stale/hung không
  - identity có mismatch account/deployment không
  - runtime_state có vào trạng thái fatal không
- Từ đó suy luận mức độ lỗi và đề xuất scope recycle phù hợp.

Ý nghĩa: tránh “slot tưởng sống nhưng thực tế chết ngầm”, đồng thời tránh recycle quá tay.

---

### `runner_metrics.py`
Thu thập và ghi các metric tổng hợp của node:
- Đọc dữ liệu từ:
  - `storage/slot_registry`
  - `storage/control_plane/*`
  - báo cáo warm pool / warm guard
  - process runtime (nếu có `psutil`)
- Tính toán các nhóm metric:
  - trạng thái slot (`ready/active/verifying/degraded/broken`)
  - queue pending (commands, verifications)
  - event retry pending + tuổi heartbeat cuối
  - bộ nhớ terminal (`RSS`, private)
  - latency verification (p50/p95)
  - snapshot/recovery counters
- Có hàm ghi file metrics ra `runner/logs/runner_metrics.json`.

Ý nghĩa: tạo bức tranh telemetry tổng hợp để dashboard hoặc probe tiêu thụ.

---

### `log_metrics.py`
`LogMetricsCollector` là collector nhẹ:
- Đếm nhanh phân bố slot theo state.
- Đếm active users.
- Tính soft/hard capacity remaining.
- Đếm một số dấu hiệu runtime bất thường trong metadata:
  - duplicate terminal
  - resident worker presence
  - runtime generation / owner token presence

Phù hợp cho log định kỳ hoặc summary ngắn.

---

### `__init__.py`
Export chính:
- `HeartbeatAgent`
- `LogMetricsCollector`

## 3) Luồng giám sát điển hình
1. Slot manager cập nhật trạng thái slot/runtime.
2. `HeartbeatAgent` lấy snapshot và publish heartbeat.
3. Watchdog liveness đánh giá sức khỏe MT5 theo slot.
4. Metrics collector tổng hợp dữ liệu thành payload/file metrics.
5. Hệ phía trên (control-plane/alert/dashboard) đọc các event và metrics để ra quyết định.

## 4) Điểm quan trọng khi vận hành
- Liveness không chỉ dựa vào “process còn sống”, mà còn dựa vào:
  - độ mới snapshot
  - trạng thái bootstrap/recovery
  - tính nhất quán account/deployment
- Heartbeat có thêm log transition để giảm “im lặng giả” (node còn chạy nhưng trạng thái đã đổi).
- Dữ liệu metrics có cache/scan limit ở một số phần để tránh quá tải I/O.
- Một số metric phụ thuộc `psutil`; thiếu `psutil` thì vẫn chạy nhưng giảm độ sâu quan sát process.

## 5) Checklist train nhân viên mới
1. Phân biệt 4 lớp:
   - heartbeat event
   - liveness report
   - metrics snapshot
   - log metrics summary
2. Khi có sự cố MT5, đọc theo thứ tự:
   - `MT5LivenessReport.state`
   - `reasons`
   - `recycle.scope`
3. Khi node bị “đầy ảo”, kiểm tra:
   - pending queues
   - event retry backlog
   - active jobs/snapshot stale
4. Theo dõi p50/p95 verification latency để phát hiện nghẽn xác minh account.
5. Luôn đối chiếu `scale_vps` và `mt5_recovery` transition trong heartbeat log khi phân tích incident.

## 6) Tóm tắt 1 câu để onboarding
`runner/monitoring` là lớp theo dõi sức khỏe node và slot MT5 theo thời gian thực, phát heartbeat/event và tổng hợp metrics để hệ thống vận hành phản ứng đúng lúc.
