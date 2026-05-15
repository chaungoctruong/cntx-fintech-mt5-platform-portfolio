# runner/app - Nhiá»‡m vá»¥ vÃ  luá»“ng váº­n hÃ nh

## 0) ChÃ­nh sÃ¡ch chung (Ä‘á»c trÆ°á»›c khi train)
- Má»¥c lá»¥c toÃ n bá»™ README trong `runner/`: [`../README.md`](../README.md).
- **HTTP(S)** backend váº«n dÃ¹ng cho Ä‘Äƒng kÃ½, heartbeat, bundle, post event â€” **khÃ´ng** lÃ  kÃªnh hÃ ng Ä‘á»£i lá»‡nh thá»© hai song song vá»›i Redis.
- **Hai luá»“ng lifecycle khÃ¡c Redis key** (cáº§n `.env` khá»›p backend):
  - **Gateway** (`gateway/redis_listener.py`): stream `MT5_COMMAND_STREAM_KEY` (+ stream theo node) â†’ file `pending_jobs/`.
  - **Control plane** (package `runner/control_plane`, cháº¡y trong node service): queue/stream `MT5_RUNNER_COMMAND_QUEUE` â†’ `RunnerCommand` â†’ `RunnerManager` (khÃ´ng Ä‘i qua `pending_jobs`).
- Giá»›i háº¡n SaaS: **tá»‘i Ä‘a 10 slot MT5 / má»™t node Windows** (`RunnerEnv.max_slots` bá»‹ clamp; scale ngang = thÃªm mÃ¡y runner).

## 1) Má»¥c tiÃªu cá»§a `runner/app`
`runner/app` lÃ  pháº§n lÃµi runtime cá»§a Windows runner MT5, chá»‹u trÃ¡ch nhiá»‡m:
- Nháº­n nhÃ¡nh lifecycle tá»« **gateway** (Redis stream â†’ `pending_jobs`) vÃ  Ä‘iá»u phá»‘i slot/worker tÆ°Æ¡ng á»©ng.
- Äiá»u phá»‘i slot (cold/warm/attached terminal) Ä‘á»ƒ cháº¡y bot.
- Khá»Ÿi táº¡o worker thá»±c thi bot trÃªn tá»«ng slot.
- Theo dÃµi vÃ²ng Ä‘á»i tiáº¿n trÃ¬nh, tá»± dá»n dá»¯ liá»‡u rÃ¡c, tá»± phá»¥c há»“i má»™t sá»‘ tráº¡ng thÃ¡i lá»—i.
- Äá»“ng bá»™ telemetry/event vá» Redis/backend Ä‘á»ƒ há»‡ thá»‘ng trung tÃ¢m theo dÃµi.

NÃ³i ngáº¯n gá»n: Ä‘Ã¢y lÃ  â€œbá»™ nÃ£o váº­n hÃ nhâ€ cá»§a node runner trÃªn VPS Windows.

## 2) Pháº¡m vi module nÃ y lÃ m / khÃ´ng lÃ m
### CÃ³ lÃ m
- Äiá»u phá»‘i thá»±c thi bot theo profile/deployment.
- Quáº£n lÃ½ vÃ²ng Ä‘á»i MT5 terminal theo slot.
- Quáº£n lÃ½ worker process vÃ  file tráº¡ng thÃ¡i (`pending_jobs`, `active_jobs`, cÃ¡c sidecar).
- Gá»­i heartbeat node Ä‘á»ƒ backend biáº¿t node cÃ²n kháº£ dá»¥ng.
- Ãp dá»¥ng guard chá»‘ng cháº¡y trÃ¹ng account/session.

### KhÃ´ng lÃ m
- KhÃ´ng pháº£i UI/API public cho ngÆ°á»i dÃ¹ng cuá»‘i.
- KhÃ´ng thay backend business logic.
- KhÃ´ng lÆ°u secret plaintext dÃ i háº¡n trong storage váº­n hÃ nh.

## 3) CÃ¡c thÃ nh pháº§n chÃ­nh

### `gateway/redis_listener.py` (Ä‘iá»ƒm vÃ o lá»‡nh lifecycle qua stream)
Nhiá»‡m vá»¥:
- Láº¯ng nghe Redis stream (global + node-specific consumer group).
- Parse payload lá»‡nh, chuáº©n hÃ³a `cmd_type` (`command_normalize.py`).
- Validate dá»¯ liá»‡u Ä‘áº§u vÃ o (profile, target node, command há»— trá»£).
- Ghi job file vÃ o `pending_jobs`.
- ACK cÃ³ Ä‘iá»u kiá»‡n: lá»—i trÆ°á»›c khi cÃ³ side effect bá»n â†’ **khÃ´ng ACK** Ä‘á»ƒ PEL retry / **XAUTOCLAIM** khi báº£n tin pending quÃ¡ idle.
- Log/audit cÃ³ cá» `from_idle_pending` (báº£n tin Ä‘Æ°á»£c xá»­ lÃ½ láº¡i sau XAUTOCLAIM, khÃ¡c nghÄ©a HTTP â€œclaimâ€ cÅ©).
- PhÃ¡t event tráº¡ng thÃ¡i ban Ä‘áº§u nhÆ° `connecting` hoáº·c `error`.

**Pháº¡m vi lá»‡nh trÃªn stream nÃ y:** chá»‰ lifecycle (`prepare_account`, `start_bot`, `soft_detach`, `stop_bot`, `profile_purge`). CÃ¡c `cmd_type` khÃ¡c â†’ log `[CMD_UNSUPPORTED]` vÃ  thÆ°á»ng váº«n ACK (khÃ´ng ghi `pending_jobs`); **lá»‡nh trade** (`PLACE_ORDER`, â€¦) dÃ¹ng luá»“ng `RunnerCommand` / control plane.

---

### `orchestrator/job_watcher.py` (bá»™ Ä‘iá»u phá»‘i trung tÃ¢m)
Nhiá»‡m vá»¥:
- Poll `pending_jobs`, phÃ¢n luá»“ng theo loáº¡i lá»‡nh.
- Xá»­ lÃ½ start/stop/soft-detach/profile-purge.
- GÃ¡n slot theo chiáº¿n lÆ°á»£c:
  - warm slot
  - attached terminal
  - cold slot
- Spawn worker qua `ProcessManager`.
- Duy trÃ¬ warm pool vÃ  cooldown slot.
- Cháº¡y heartbeat node lÃªn backend (`/api/nodes/report`).
- Cháº¡y self-heal:
  - dá»n `active_jobs` má»“ cÃ´i
  - dá»n sidecar cÅ© (ack/signal/tmp/warm registry stale)
- Guard chá»‘ng duplicate account runtime.

ÄÃ¢y lÃ  tiáº¿n trÃ¬nh â€œÄ‘iá»u phá»‘i sá»‘ngâ€ cá»§a runner.

---

### `worker/bootstrap.py` (entrypoint worker theo profile/slot)
Nhiá»‡m vá»¥:
- Khá»Ÿi Ä‘á»™ng worker á»Ÿ 2 cháº¿ Ä‘á»™:
  - `--warm <slot_id>`: warm loop
  - `<slot_id> <profile_id>`: cháº¡y bot theo active job
- Äá»c vÃ  validate job snapshot.
- Ghi nháº­n ownership an toÃ n cho `active_jobs/<profile>.json` (Ä‘á»“ng bá»™ PID/token vá»›i job Ä‘ang cháº¡y).
- Gáº¯n logger theo slot/profile.
- Láº¥y slot terminal lock (`slot_terminal_ipc_lock`) Ä‘á»ƒ trÃ¡nh Ä‘á»¥ng MT5 cÃ¹ng slot.
- Gá»i `run_bot(...)` trong `worker.bot_runner`.
- Cleanup cháº¯c cháº¯n khi thoÃ¡t:
  - release ownership
  - release lock
  - cleanup logger/handler.

Worker nÃ y lÃ  tiáº¿n trÃ¬nh trá»±c tiáº¿p thá»±c thi vÃ²ng Ä‘á»i bot.

---

### `worker/runtime_provisioning_worker.py` (chuáº©n bá»‹ slot IPC_READY)
Nhiá»‡m vá»¥:
- Provision slot thÃ nh tráº¡ng thÃ¡i sáºµn sÃ ng MT5 IPC.
- Cháº¡y healthcheck IPC vá»›i sá»‘ láº§n thá»­ giá»›i háº¡n.
- ÄÃ¡nh dáº¥u slot state (`IPC_READY`, `DEGRADED`, `REJECTED`) trong registry.
- Ghi `slot_manifest.json` Ä‘á»ƒ pháº£n Ã¡nh tráº¡ng thÃ¡i provisioning.

Má»¥c tiÃªu: tÃ¡ch bÆ°á»›c â€œchuáº©n bá»‹ runtimeâ€ khá»i luá»“ng START_BOT Ä‘á»ƒ giáº£m side effect.

---

### `worker/resident_slot_worker.py` (worker thÆ°á»ng trÃº theo slot)
Nhiá»‡m vá»¥:
- Giá»¯ ownership thÆ°á»ng trÃº cho 1 slot.
- Duy trÃ¬ healthcheck Ä‘á»‹nh ká»³ cho slot terminal.
- Giá»¯ slot á»Ÿ tráº¡ng thÃ¡i ready/warm há»£p lá»‡ Ä‘á»ƒ orchestrator cÃ³ thá»ƒ dÃ¹ng.
- Cáº­p nháº­t state store + manifest theo tráº¡ng thÃ¡i má»›i nháº¥t.

NguyÃªn táº¯c váº­n hÃ nh thá»ƒ hiá»‡n rÃµ trong file:
`1 account -> 1 slot -> 1 terminal64.exe -> 1 resident worker`.

---

### `worker/slot_adapter_worker.py` (adapter execution theo slot)
Nhiá»‡m vá»¥:
- Äá»c request bridge theo slot (PLACE/MODIFY/CLOSE/SYNC_STATE).
- Tráº£ response file cho tá»«ng request.
- Äá»“ng bá»™ snapshot tráº¡ng thÃ¡i giao dá»‹ch theo slot.
- Cháº¡y Ä‘Æ°á»£c cáº£ mode `auto` (tháº­t) vÃ  `mock`.
- CÃ³ guard session/terminal/credential-state trÆ°á»›c khi gá»i MT5 tháº­t.

ÄÃ¢y lÃ  lá»›p â€œadapter lá»‡nh executionâ€ tÃ¡ch biá»‡t khá»i orchestrator chÃ­nh.

## 4) Luá»“ng tá»•ng thá»ƒ tá»« lá»‡nh Ä‘áº¿n thá»±c thi

### NhÃ¡nh A â€” Lifecycle qua file (`pending_jobs`, Ä‘iá»ƒn hÃ¬nh miniapp / stream chuáº©n gateway)
1. Backend `XADD` Ä‘Ãºng **stream** mÃ  gateway subscribe (`MT5_COMMAND_STREAM_KEY` + stream theo node â€” xem `RunnerEnv`).
2. `gateway/redis_listener.py` Ä‘á»c (consumer group + ACK; cÃ³ vÃ²ng **XAUTOCLAIM** cho báº£n tin pending idle) â†’ chuáº©n hÃ³a `cmd_type` â†’ ghi `pending_jobs/*.json`.
3. `orchestrator/job_watcher.py` quÃ©t pending: stop / soft_detach / purge / start / prepare â†’ spawn hoáº·c cleanup qua `ProcessManager`.
4. `worker/bootstrap.py` cháº¡y bot trÃªn slot (Ä‘á»c `active_jobs`).
5. Event/telemetry: Redis stream event + HTTP backend tÃ¹y publisher/control plane.

### NhÃ¡nh B â€” `RunnerCommand` (control plane + `RunnerManager`, khÃ´ng qua bÆ°á»›c 2 á»Ÿ trÃªn)
2. `runner/control_plane/service.py` consume â†’ `RunnerManager.submit_and_wait` â†’ `slot_manager` (START/STOP/PLACE_ORDER/â€¦).

### Lá»‡nh giao dá»‹ch (`PLACE_ORDER` / `CLOSE_ORDER`)
- Äi chá»§ yáº¿u qua **nhÃ¡nh B** + `slot_manager.route_execution_command` â†’ `mt5_adapter` / file bridge worker â€” **gateway stream khÃ´ng** enqueue cÃ¡c lá»‡nh nÃ y vÃ o `pending_jobs` (náº¿u gá»­i nháº§m vÃ o stream gateway, báº£n tin cÃ³ thá»ƒ bá»‹ ACK nhÆ°ng khÃ´ng thá»±c thi trade).

### File Python náº±m trá»±c tiáº¿p dÆ°á»›i `app/` (khÃ´ng trong thÆ° má»¥c con á»Ÿ trÃªn)
| File | Viá»‡c ngáº¯n gá»n |
|------|----------------|
| `check_connectivity.py` | Kiá»ƒm tra mÃ´i trÆ°á»ng (Redis, route HTTP GET bootstrap/probe read-only). |
| `engine_loader.py` | Catalog bot / discovery phá»¥c vá»¥ orchestrator. |
| `runner_live_status.py` | Session desktop / policy slot tÆ°Æ¡ng tÃ¡c. |
| `session_shards.py`, `session_shard_report.py` | Chia nhÃ³m slot / bÃ¡o cÃ¡o shard. |
| `warm_pool_report.py`, `warm_slot_guard.py` | Warm pool vÃ  guard cooldown. |
| `recycle_slots.py` | Tiá»‡n Ã­ch dá»n / recycle slot. |
| `mt5_recovery_probe.py` | Probe phá»¥c há»“i MT5. |

## 5) Dá»¯ liá»‡u váº­n hÃ nh quan trá»ng trong `storage`
Trong thá»±c táº¿ `runner/app` dÃ¹ng máº¡nh cÃ¡c thÆ° má»¥c:
- `pending_jobs`: hÃ ng Ä‘á»£i lá»‡nh chá» xá»­ lÃ½.
- `active_jobs`: tráº¡ng thÃ¡i job Ä‘ang cháº¡y.
- `warm_registry`: thÃ´ng tin warm slot.
- `detach_signals` / `detach_ack`: handshake soft detach.
- `prepared_inbox`, `warm_inbox`: inbox theo cÆ¡ cháº¿ warm/prepare.
- `slot_registry` vÃ  manifest slot: tráº¡ng thÃ¡i sá»©c khá»e runtime.

## 6) Guard vÃ  chÃ­nh sÃ¡ch an toÃ n váº­n hÃ nh
- Chá»‘ng cháº¡y trÃ¹ng account báº±ng account guard.
- Chá»‰ nháº­n lá»‡nh Ä‘Ãºng `target_node` (náº¿u cÃ³ rÃ ng buá»™c).
- Lock terminal theo slot Ä‘á»ƒ trÃ¡nh Ä‘á»¥ng process MT5.
- Spawn grace + self-heal Ä‘á»ƒ trÃ¡nh xÃ³a nháº§m active job vá»«a spawn.
- Dedupe/cooldown warm slot Ä‘á»ƒ trÃ¡nh loop lá»—i liÃªn tá»¥c.
- Cleanup sidecar theo TTL Ä‘á»ƒ storage khÃ´ng phÃ¬nh do file stale.

## 7) CÃ¡c biáº¿n cáº¥u hÃ¬nh cÃ³ tÃ¡c Ä‘á»™ng lá»›n
Má»™t sá»‘ biáº¿n thÆ°á»ng áº£nh hÆ°á»Ÿng trá»±c tiáº¿p hÃ nh vi:
- Warm/cold behavior: `warm_pool_size`, `force_cold_start`, `disable_warm_standby`
- Stop behavior: `stop_bot_use_soft_detach`, `kill_terminal_on_stop`
- Slot policy: `max_slots`, `disabled_slot_ids` (vÃ  cÃ¡c biáº¿n disabled tÆ°Æ¡ng Ä‘Æ°Æ¡ng)
- Redis stream idle pending (XAUTOCLAIM): `redis_xautoclaim_enabled`, `redis_xautoclaim_poll_sec`, `redis_xautoclaim_min_idle_ms`, `redis_xautoclaim_batch` â€” env `MT5_XAUTOCLAIM_*` (legacy `MT5_RECLAIM_*` váº«n Ä‘á»c Ä‘Æ°á»£c)
- Heartbeat: `heartbeat_sec`, `backend_url`, `backend_api_key`
- Lock/timeout: `slot_terminal_lock_timeout_sec`, `slot_terminal_lock_stale_sec`

LÆ°u Ã½: thay Ä‘á»•i cÃ¡c biáº¿n nÃ y cÃ³ thá»ƒ lÃ m thay Ä‘á»•i toÃ n bá»™ chiáº¿n lÆ°á»£c Ä‘iá»u phá»‘i.

## 8) Checklist train nhÃ¢n viÃªn má»›i (gá»£i Ã½ SOP)
1. Hiá»ƒu 3 vai trÃ²: `gateway` -> `orchestrator` -> `worker`.
2. Náº¯m thÆ° má»¥c tráº¡ng thÃ¡i: `pending_jobs` vÃ  `active_jobs`.
3. Biáº¿t khi nÃ o start dÃ¹ng warm/cold/attached terminal.
4. Biáº¿t quy trÃ¬nh stop:
   - soft detach (Æ°u tiÃªn)
   - hard stop (khi cáº§n cÆ°á»¡ng bá»©c)
5. Biáº¿t Ä‘á»c log theo thÃ nh pháº§n:
   - gateway log
   - orchestrator log
   - slot/worker log
6. Khi lá»—i kÃ©o dÃ i:
   - kiá»ƒm tra duplicate account
   - kiá»ƒm tra heartbeat backend
   - kiá»ƒm tra slot terminal lock vÃ  tráº¡ng thÃ¡i MT5.

## 9) TÃ³m táº¯t nhiá»‡m vá»¥ Ä‘á»ƒ onboarding nhanh
Náº¿u cáº§n mÃ´ táº£ 1 cÃ¢u cho nhÃ¢n viÃªn má»›i:

`runner/app` lÃ  há»‡ Ä‘iá»u hÃ nh thu nhá» cá»§a node MT5 runner: nháº­n lá»‡nh, Ä‘iá»u phá»‘i slot, cháº¡y worker, theo dÃµi sá»©c khá»e runtime vÃ  giá»¯ há»‡ thá»‘ng á»•n Ä‘á»‹nh khi cÃ³ lá»—i.
