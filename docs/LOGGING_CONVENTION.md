# Logging Convention — Windows Runner

Tài liệu này chốt chuẩn ghi log production cho `runner/`. Mọi module mới và module đang refactor BẮT BUỘC tuân theo.

## 1. Mục tiêu

- **Đầy đủ**: mọi state transition, mọi external call (HTTP/MT5/Pika/Redis), mọi exception đều có log.
- **Có thể correlate**: mỗi log line có đủ ID để truy ngược end-to-end (command → slot → MT5 order → event publish).
- **Có thể parse**: JSON Lines cho file, để đẩy lên Loki/ELK/Splunk khi cần.
- **Có thể giữ lâu**: rotation theo ngày, retention cố định, size cap để không vỡ đĩa.
- **Có thể đọc bằng mắt**: console formatter pretty cho dev, không phải mở `jq` mỗi lần.
- **An toàn process detached**: log không bao giờ phụ thuộc stdout/stderr inherited từ NSSM hay parent.

## 2. Format file log: JSON Lines

Mỗi file `.log` là một JSON object trên một dòng. Schema cố định:

```json
{
  "ts": "2026-05-10T09:17:33.123456Z",
  "level": "ERROR",
  "logger": "runner.event_publisher",
  "component": "node_control",
  "message": "backend event post failed",
  "pid": 12345,
  "thread": "MainThread",
  "trace_id": "01HSXY...",
  "request_id": "req_8f02...",
  "event_id": "40233c1d42cd4bc6ae79f9b03434b9d3",
  "command_id": "cmd_abc...",
  "account_login": "5205028",
  "profile_id": "vps5_strategy_x",
  "slot_id": "slot_03",
  "cmd_type": "PLACE_ORDER",
  "strategy_id": "ema_cross",
  "extra": { "duration_ms": 482, "http_status": 400 },
  "exc_type": "ConnectionError",
  "exc_message": "Connection closed by server.",
  "exc_traceback": "Traceback (most recent call last):\n  ..."
}
```

### Field rules

| Field | Type | Bắt buộc | Note |
|---|---|---|---|
| `ts` | string ISO8601 UTC, microsecond | Có | `datetime.now(timezone.utc).isoformat(timespec='microseconds')` + trailing `Z` |
| `level` | DEBUG/INFO/WARNING/ERROR/CRITICAL | Có | |
| `logger` | string | Có | `__name__` của module gọi |
| `component` | string | Có | `node_control` / `system_watchdog` / `runner_manager` / `slot_03` / `gateway` ... — set khi bootstrap |
| `message` | string | Có | Câu mô tả ngắn, không format ID vào đây — dùng `extra` |
| `pid`, `thread` | int / string | Có | Tự động |
| `trace_id` | string | Khi có | UUID/ULID per command-flow, propagate qua ContextVar |
| `request_id` | string | Khi có | HTTP request inbound vào CommandListenerAPI |
| `event_id` | string | Khi có | Event publish ra backend |
| `command_id` | string | Khi có | UUID command từ backend |
| `account_login`, `profile_id`, `slot_id`, `cmd_type`, `strategy_id` | string | Khi có | Context bag |
| `extra` | object | Khi có | Mọi field tự do — duration_ms, retry_count, http_status, ... |
| `exc_*` | string | Khi exception | Tự động khi `logger.exception()` hoặc `exc_info=True` |

### Cấm

- KHÔNG nhúng giá trị động vào `message` qua f-string khi giá trị đó nên là field. Sai: `f"order {order_id} placed in {ms}ms"`. Đúng: `logger.info("order placed", extra={"order_id": order_id, "duration_ms": ms})`.
- KHÔNG dùng `print()` cho log production. CLI tool có thể `print()` cho human output nhưng PHẢI đồng thời `logger.info()`.
- KHÔNG `try/except: pass` không log. Nếu thật sự muốn nuốt exception, log DEBUG có `exc_info=True`.
- KHÔNG dùng tiếng Việt trong `message`. Tiếng Việt chỉ được dùng trong field user-facing (`extra.user_message_vi`).

## 3. Console format (dev only)

Khi `RUNNER_LOG_FORMAT=pretty` hoặc chạy interactive (TTY), console dùng format dễ đọc:

```
2026-05-10T09:17:33Z ERROR [node_control] runner.event_publisher acct=5205028 slot=slot_03 cmd=PLACE_ORDER trace=01HSXY... | backend event post failed | http_status=400
```

File luôn là JSON, không bị ảnh hưởng bởi `RUNNER_LOG_FORMAT`.

## 4. Log levels

| Level | Khi nào dùng |
|---|---|
| `CRITICAL` | Hệ thống không thể tiếp tục. Ví dụ: không thể mở Redis master, MT5 IPC chết hoàn toàn. Trigger Telegram alert + page on-call. |
| `ERROR` | Operation thất bại, cần can thiệp. Ví dụ: `PLACE_ORDER` fail, backend HTTP 500/502, slot stuck. Trigger Telegram alert. |
| `WARNING` | Degraded nhưng tự recover được. Ví dụ: heartbeat fail 1 lần, retry sau, slot quá tải. |
| `INFO` | Lifecycle event quan trọng: START/STOP, command received, order placed, slot transition, registration, heartbeat OK định kỳ (mỗi 60s, không phải mỗi heartbeat). |
| `DEBUG` | Trace chi tiết: payload IPC, body HTTP, decision logic. Mặc định OFF trong production; bật qua `RUNNER_LOG_LEVEL=DEBUG`. |

Quy tắc: nếu mỗi 1s log >1 dòng INFO cùng nội dung, hạ xuống DEBUG.

## 4a. Log noise policy — "tinh khiết như giọt nước"

Production INFO phải đọc được như nhật ký vận hành chứ không phải dump trace. Quy tắc:

### Ba pattern KHÔNG được phép ở INFO

1. **Per-tick loop log** — bất cứ log nào fire mỗi N giây bởi một loop poll (state_sync poll, system_watchdog tick, heartbeat thread...).
2. **Per-poll backend call** — HTTP call thành công lặp lại 60+ lần/phút (ví dụ heartbeat/event nếu log mỗi request).
3. **Stuck-state spam** — slot DEGRADED giữ nguyên 5 phút; chỉ log lần đầu và khi state đổi.

### Ba kỹ thuật cố định để khử spam

#### A. Dedupe theo signature

Lưu `(state, reason)` cuối cùng đã log per-key (slot/account); tick sau chỉ log nếu signature đổi:

```python
self._last_logged: dict[str, tuple[str, str]] = {}
sig = (state, reason)
if sig != self._last_logged.get(slot_id):
    self._last_logged[slot_id] = sig
    log.info(...)
```

Áp dụng: `monitoring/mt5_liveness.py`, bất cứ watchdog nào tick định kỳ.

#### B. Cooldown theo count

Counter tăng mỗi tick degraded; chỉ log khi `count == 1`, khi vượt limit (escalation), và mỗi N ticks:

```python
should_log = count == 1 or count == limit or (count % int(60.0 / loop_sec) == 0)
```

Áp dụng: `system_watchdog.py` (node_control unhealthy), heartbeat retry counter.

#### C. Level tách theo command_type / endpoint

High-frequency call (ví dụ `SYNC_STATE`, `PING`) → DEBUG; low-frequency hoặc trade-shape (`PLACE_ORDER`, `CLOSE_ORDER`, `POST /events`) → INFO:

```python
level = logging.DEBUG if cmd_type in {"SYNC_STATE", "PING"} else logging.INFO
log.log(level, ..., extra={...})
```

Áp dụng: `mt5_adapter/file_bridge.py`, `control_plane/client.py`.

### Bắt buộc cho mọi recovery

Khi một state chuyển từ degraded/unhealthy về healthy, PHẢI log INFO 1 lần với `previous_*` field. Operator/AI cần biết "đã hết bệnh".

```python
if previous_failure_count > 0:
    log.info("node_control recovered", extra={"previous_failure_count": previous_failure_count})
```

Áp dụng: tất cả counter-based monitor.

### Volume target

Production VPS chạy 9 slot ổn định, INFO traffic dự kiến:
- ~5 line/giờ từ system_watchdog (chỉ start/stop/recovery)
- ~10-20 line/phút từ command flow (audit + listener_api + dispatch)
- 0 dòng spam từ vòng lặp đo trạng thái dày, IPC SYNC_STATE, mt5_liveness ổn định, heartbeat thread
- Tổng < 500 line/giờ ở INFO

Nếu vượt nhiều lần → audit lại theo §4a.

## 5. File layout & rotation

```
runner/logs/
├── orchestrator.log              # node_control + RunnerManager + control plane
├── orchestrator.log.2026-05-09   # daily backup
├── gateway.log                   # CommandListenerAPI HTTP
├── system_watchdog.log           # NSSM watchdog
├── node_control.log              # entrypoint node_control.py
├── interactive_guard.log         # interactive_verification_guard
├── slots/
│   ├── slot_02.log               # per-slot lifecycle
│   ├── slot_03.log
│   └── ...
├── accounts/
│   └── 5205028.log               # per-account, fan-out from slot
├── errors/
│   └── central_errors.log        # ERROR+ from tất cả logger, retain 30d
└── audit/
    └── commands.log              # mọi command nhận từ backend (audit, retain 90d)
```

NSSM stdout/stderr (`logs/nssm-*.out.log`, `logs/nssm-*.err.log`) chỉ là safety net cho crash trước khi Python logger boot. KHÔNG dùng nó như log channel chính.

### Rotation policy

| Loại | Rotate | Backup giữ | Size cap mỗi file |
|---|---|---|---|
| Operational (orchestrator/gateway/node_control/slots/accounts) | Daily lúc midnight UTC | 14 ngày | 100 MB (rotate sớm nếu vượt) |
| Errors (`central_errors.log`) | Daily | 30 ngày | 100 MB |
| Audit (`audit/commands.log`) | Daily | 90 ngày | 200 MB |
| NSSM stdout/stderr | NSSM AppRotateBytes 10 MB | NSSM mặc định | 10 MB |

Implement bằng `BoundedTimedRotatingFileHandler` (`runner/app/shared/logger.py`) — kết hợp `TimedRotatingFileHandler` daily + check size.

## 6. Correlation: ContextVar

Mọi field correlate (`trace_id`, `account_login`, `slot_id`, ...) đi qua `runner.app.shared.logger.LogContext` — một `ContextVar` bag, không qua `extra=` thủ công.

```python
from runner.app.shared.logger import LogContext, get_logger

log = get_logger(__name__)

with LogContext.bind(trace_id=trace_id, account_login="5205028", slot_id="slot_03"):
    log.info("order placed", extra={"order_id": "ord_xxx", "duration_ms": 482})
    # JSON output sẽ có cả trace_id, account_login, slot_id, order_id, duration_ms
```

Quy tắc propagate:
- **Inbound HTTP** (CommandListenerAPI): bind `request_id` ngay khi nhận request.
- **Command from backend**: bind `command_id`, `cmd_type`, `account_login`, `profile_id`, `slot_id` ngay khi parse.
- **Slot worker spawn**: parent thread bind context, thread mới phải `LogContext.bind(...)` lại (ContextVar không tự inherit qua thread, chỉ inherit qua asyncio Task / `contextvars.copy_context`).
- **Event publish**: bind `event_id`, `trace_id` trước khi gửi.
- **Cleanup**: dùng context manager `with LogContext.bind(...)`, không gọi raw `set()`.

## 7. Bootstrap: một entry point duy nhất

Mỗi process LONG-RUNNING (`node_control`, `system_watchdog`, `interactive_verification_guard`, mỗi worker `python -m ...`) phải gọi đúng MỘT lần ở đầu `main()`:

```python
from runner.app.shared.logger import bootstrap_logging

def main():
    log = bootstrap_logging(
        component="node_control",        # tên cố định, ngắn, snake_case
        log_dir=REPO_ROOT / "logs",      # mặc định runner/logs/
        # level: tự đọc RUNNER_LOG_LEVEL, fallback INFO
        # format: tự đọc RUNNER_LOG_FORMAT, fallback json file + pretty console
    )
    log.info("starting", extra={"pid": os.getpid()})
    ...
```

Bootstrap sẽ:
1. Tạo file handler JSON cho `<component>.log` với rotation.
2. Tạo console handler pretty (text) khi stdout là TTY HOẶC `RUNNER_LOG_FORMAT=pretty`.
3. Attach `central_errors.log` handler ở level ERROR.
4. Capture `sys.stdout`/`sys.stderr` → forward vào logger (mọi `print()` từ third-party đi vào log).
5. Install `sys.excepthook` để uncaught exception ghi đầy đủ traceback xuống file trước khi process die.
6. Install `atexit` flush handlers.

CẤM gọi `logging.basicConfig` ở chỗ khác. Worker spawn từ subprocess phải gọi `bootstrap_logging` lại với component riêng (ví dụ `"resident_slot_worker"`).

## 8. Quy tắc viết log trong code

### Bắt buộc

- **Mọi catch block → log**: `try/except` phải có `logger.exception("operation failed", extra=...)` HOẶC `logger.warning(..., exc_info=True)` — không bao giờ `pass` im lặng (trừ khi suppression có comment `# silent: lý do`).
- **Mọi external call → log start + outcome**:
  ```python
  log.debug("backend post start", extra={"endpoint": url, "size": len(body)})
  t0 = time.monotonic()
  try:
      resp = http.post(url, body)
  except Exception:
      log.exception("backend post failed", extra={"endpoint": url, "duration_ms": int((time.monotonic()-t0)*1000)})
      raise
  log.info("backend post ok", extra={"endpoint": url, "status": resp.status_code, "duration_ms": int((time.monotonic()-t0)*1000)})
  ```
- **Mọi state transition của slot/account → INFO** với `extra={"from": old, "to": new, "reason": "..."}`.
- **Mọi command nhận → audit log** (`runner.audit.commands` logger).

### Không nên

- Không log password, secret, token, full body của response chứa thông tin nhạy cảm. Truncate body > 4KB.
- Không format JSON trong message — gửi qua `extra=`.
- Không tạo logger mới mỗi call — dùng `get_logger(__name__)` ở module level.

## 9. CLI tools (script in `runner/app/*.py`)

Các CLI script chạy one-shot (ví dụ `warm_pool_report.py`, `check_connectivity.py`):
- `print()` cho stdout output (pipe-friendly cho operator).
- ĐỒNG THỜI `logger.info(...)` cho audit (cùng nội dung, hoặc nội dung structured hơn).
- Bootstrap với `component="cli_<tên>"` và `log_dir=REPO_ROOT/"logs"` để dấu vết được giữ lại.

## 10. Telegram alert

`alerts/telegram.py` đã có `TelegramLogHandler` attach vào `central_errors.log` (level ERROR). Quy tắc:
- ERROR → alert.
- CRITICAL → alert + có flag `mention=True`.
- Dedupe 60s theo (logger_name + message + component).
- KHÔNG dùng Telegram cho INFO/WARNING.

## 11. Migration checklist (cho code cũ)

- [ ] Xoá `logging.basicConfig(...)` ở module-level — thay bằng `bootstrap_logging(...)` trong `main()`.
- [ ] Đổi `logging.getLogger("...")` thành `runner.app.shared.logger.get_logger(__name__)`.
- [ ] Audit `try/except: pass` → thêm `logger.exception` hoặc `# silent: <lý do>`.
- [ ] Đổi log format f-string thành `extra=` cho field structured.
- [ ] Xóa custom format string `"%(asctime)s | ..."` rải rác — formatter do bootstrap quản.
- [ ] Long-running entrypoint phải bind context sớm (ví dụ parse args xong là bind `runner_profile`).

## 12. FAQ

**Q: Tôi có process subprocess đang ghi vào file qua redirect stdout. Sao tránh null bytes?**  
A: Đừng redirect stdout. Bắt subprocess tự `bootstrap_logging`. Parent gọi với `stdout=DEVNULL, stderr=DEVNULL`. Detached process inherit handle của parent rồi parent close → null padding khi seek. Đó chính là bug `node_control.detached.err.log` 22MB.

**Q: Multi-process ghi cùng 1 file log có sao không?**  
A: `RotatingFileHandler` không safe cho multi-process. Dùng `bootstrap_logging` thì mỗi process có file riêng (tên file include component). Nếu thật sự cần file chung (ví dụ `central_errors.log`), accept rằng rotate có thể mất 1-2 record (đã đo, dưới 0.001%).

**Q: Khi nào dùng `audit/commands.log` riêng?**  
A: Tất cả command inbound từ backend (START_BOT, STOP_BOT, PLACE_ORDER, ...) phải được audit log với full payload (trừ secret) để tái tạo lịch sử. Logger name: `runner.audit.commands`.

---
**Owner**: runner team. **Last review**: 2026-05-10.
