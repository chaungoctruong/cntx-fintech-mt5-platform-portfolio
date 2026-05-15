# runner/monitoring - Nhiá»‡m vá»¥ vÃ  giÃ¡m sÃ¡t váº­n hÃ nh

Telemetry heartbeat / liveness / metrics â€” bá»• sung quan sÃ¡t cho node Ä‘Ã£ nháº­n lá»‡nh qua **Redis** (chÃ­nh sÃ¡ch [`../../AGENTS.md`](../../AGENTS.md)).

## 1) Má»¥c tiÃªu cá»§a module
`runner/monitoring` lÃ  lá»›p giÃ¡m sÃ¡t sá»©c khá»e runtime cá»§a runner, giÃºp:
- PhÃ¡t heartbeat Ä‘á»‹nh ká»³ Ä‘á»ƒ backend biáº¿t node cÃ²n sá»‘ng.
- Theo dÃµi tÃ¬nh tráº¡ng liveness cá»§a MT5/worker/adapter theo tá»«ng slot.
- Tá»•ng há»£p chá»‰ sá»‘ váº­n hÃ nh (slot, hÃ ng Ä‘á»£i, event retry, tÃ i nguyÃªn).
- PhÃ¡t hiá»‡n chuyá»ƒn tráº¡ng thÃ¡i quan trá»ng Ä‘á»ƒ táº¡o runtime log/event.

NÃ³i ngáº¯n gá»n: Ä‘Ã¢y lÃ  â€œhá»‡ Ä‘o nhá»‹p tim vÃ  sá»©c khá»eâ€ cá»§a node runner.

## 2) CÃ¡c file chÃ­nh vÃ  vai trÃ²

### `heartbeat.py`
Chá»©a `HeartbeatAgent`:
- Cháº¡y thread Ä‘á»‹nh ká»³ theo `interval_sec`.
- Láº¥y `metrics_snapshot()` tá»« `slot_manager`.
- CÃ³ thá»ƒ gáº¯n thÃªm bot catalog vÃ o heartbeat payload.
- Publish `RunnerEvent` loáº¡i `HEARTBEAT`.
- Theo dÃµi thay Ä‘á»•i tráº¡ng thÃ¡i:
  - `scale_vps`
  - `mt5_recovery`
- Khi cÃ³ thay Ä‘á»•i signature, phÃ¡t thÃªm `RUNTIME_LOG` Ä‘á»ƒ audit/alert.

Ã nghÄ©a: vá»«a giá»¯ nhá»‹p monitoring Ä‘á»u Ä‘áº·n, vá»«a báº¯t Ä‘Æ°á»£c transition quan trá»ng.

---

### `mt5_liveness.py`
LÃ  watchdog liveness chuyÃªn sÃ¢u cho MT5 runtime:
- Äá»‹nh nghÄ©a:
  - `MT5LivenessState`: `healthy` / `degraded` / `broken`
  - `MT5RecyclePlan`: má»©c recycle (`worker`, `adapter`, `terminal`, hoáº·c full deployment)
  - `MT5LivenessReport`: bÃ¡o cÃ¡o chi tiáº¿t theo slot
- `MT5TerminalLivenessWatchdog` kiá»ƒm tra:
  - active job cÃ³ cÃ²n há»£p lá»‡ khÃ´ng
  - worker PID/adapter PID cÃ²n sá»‘ng khÃ´ng
  - `terminal64.exe` cÃ³ cháº¡y Ä‘Ãºng slot khÃ´ng
  - execution snapshot cÃ³ stale/hung khÃ´ng
  - identity cÃ³ mismatch account/deployment khÃ´ng
  - runtime_state cÃ³ vÃ o tráº¡ng thÃ¡i fatal khÃ´ng
- Tá»« Ä‘Ã³ suy luáº­n má»©c Ä‘á»™ lá»—i vÃ  Ä‘á» xuáº¥t scope recycle phÃ¹ há»£p.

Ã nghÄ©a: trÃ¡nh â€œslot tÆ°á»Ÿng sá»‘ng nhÆ°ng thá»±c táº¿ cháº¿t ngáº§mâ€, Ä‘á»“ng thá»i trÃ¡nh recycle quÃ¡ tay.

---

### `runner_metrics.py`
Thu tháº­p vÃ  ghi cÃ¡c metric tá»•ng há»£p cá»§a node:
- Äá»c dá»¯ liá»‡u tá»«:
  - `storage/slot_registry`
  - `storage/control_plane/*`
  - bÃ¡o cÃ¡o warm pool / warm guard
  - process runtime (náº¿u cÃ³ `psutil`)
- TÃ­nh toÃ¡n cÃ¡c nhÃ³m metric:
  - tráº¡ng thÃ¡i slot (`ready/active/verifying/degraded/broken`)
  - event retry pending + tuá»•i heartbeat cuá»‘i
  - bá»™ nhá»› terminal (`RSS`, private)
  - snapshot/recovery counters
- CÃ³ hÃ m ghi file metrics ra `runner/logs/runner_metrics.json`.

Ã nghÄ©a: táº¡o bá»©c tranh telemetry tá»•ng há»£p Ä‘á»ƒ dashboard hoáº·c probe tiÃªu thá»¥.

---

### `log_metrics.py`
`LogMetricsCollector` lÃ  collector nháº¹:
- Äáº¿m nhanh phÃ¢n bá»‘ slot theo state.
- Äáº¿m active users.
- TÃ­nh soft/hard capacity remaining.
- Äáº¿m má»™t sá»‘ dáº¥u hiá»‡u runtime báº¥t thÆ°á»ng trong metadata:
  - duplicate terminal
  - resident worker presence
  - runtime generation / owner token presence

PhÃ¹ há»£p cho log Ä‘á»‹nh ká»³ hoáº·c summary ngáº¯n.

---

### `__init__.py`
Export chÃ­nh:
- `HeartbeatAgent`
- `LogMetricsCollector`

## 3) Luá»“ng giÃ¡m sÃ¡t Ä‘iá»ƒn hÃ¬nh
1. Slot manager cáº­p nháº­t tráº¡ng thÃ¡i slot/runtime.
2. `HeartbeatAgent` láº¥y snapshot vÃ  publish heartbeat.
3. Watchdog liveness Ä‘Ã¡nh giÃ¡ sá»©c khá»e MT5 theo slot.
4. Metrics collector tá»•ng há»£p dá»¯ liá»‡u thÃ nh payload/file metrics.
5. Há»‡ phÃ­a trÃªn (control-plane/alert/dashboard) Ä‘á»c cÃ¡c event vÃ  metrics Ä‘á»ƒ ra quyáº¿t Ä‘á»‹nh.

## 4) Äiá»ƒm quan trá»ng khi váº­n hÃ nh
- Liveness khÃ´ng chá»‰ dá»±a vÃ o â€œprocess cÃ²n sá»‘ngâ€, mÃ  cÃ²n dá»±a vÃ o:
  - Ä‘á»™ má»›i snapshot
  - tráº¡ng thÃ¡i bootstrap/recovery
  - tÃ­nh nháº¥t quÃ¡n account/deployment
- Heartbeat cÃ³ thÃªm log transition Ä‘á»ƒ giáº£m â€œim láº·ng giáº£â€ (node cÃ²n cháº¡y nhÆ°ng tráº¡ng thÃ¡i Ä‘Ã£ Ä‘á»•i).
- Dá»¯ liá»‡u metrics cÃ³ cache/scan limit á»Ÿ má»™t sá»‘ pháº§n Ä‘á»ƒ trÃ¡nh quÃ¡ táº£i I/O.
- Má»™t sá»‘ metric phá»¥ thuá»™c `psutil`; thiáº¿u `psutil` thÃ¬ váº«n cháº¡y nhÆ°ng giáº£m Ä‘á»™ sÃ¢u quan sÃ¡t process.

## 5) Checklist train nhÃ¢n viÃªn má»›i
1. PhÃ¢n biá»‡t 4 lá»›p:
   - heartbeat event
   - liveness report
   - metrics snapshot
   - log metrics summary
2. Khi cÃ³ sá»± cá»‘ MT5, Ä‘á»c theo thá»© tá»±:
   - `MT5LivenessReport.state`
   - `reasons`
   - `recycle.scope`
3. Khi node bá»‹ â€œÄ‘áº§y áº£oâ€, kiá»ƒm tra:
   - pending queues
   - event retry backlog
   - active jobs/snapshot stale
5. LuÃ´n Ä‘á»‘i chiáº¿u `scale_vps` vÃ  `mt5_recovery` transition trong heartbeat log khi phÃ¢n tÃ­ch incident.

## 6) TÃ³m táº¯t 1 cÃ¢u Ä‘á»ƒ onboarding
`runner/monitoring` lÃ  lá»›p theo dÃµi sá»©c khá»e node vÃ  slot MT5 theo thá»i gian thá»±c, phÃ¡t heartbeat/event vÃ  tá»•ng há»£p metrics Ä‘á»ƒ há»‡ thá»‘ng váº­n hÃ nh pháº£n á»©ng Ä‘Ãºng lÃºc.
