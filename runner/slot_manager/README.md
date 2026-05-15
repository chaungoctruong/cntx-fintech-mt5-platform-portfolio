# runner/slot_manager - Quáº£n lÃ½ vÃ²ng Ä‘á»i slot runtime

## 1) Nhiá»‡m vá»¥ chÃ­nh
`runner/slot_manager` lÃ  trung tÃ¢m quáº£n lÃ½ tráº¡ng thÃ¡i vÃ  vÃ²ng Ä‘á»i cá»§a tá»«ng slot MT5 trÃªn node runner.

Module nÃ y chá»‹u trÃ¡ch nhiá»‡m:
- Theo dÃµi vÃ  persist tráº¡ng thÃ¡i slot (`EMPTY`, `READY`, `ACTIVE`, `DEGRADED`, `BROKEN`, ...).
- Chá»n slot phÃ¹ há»£p khi nháº­n `START_BOT`.
- Äiá»u phá»‘i `START_BOT` / `STOP_BOT` / `UPDATE_BOT_CONFIG`.
- Chuyá»ƒn tiáº¿p lá»‡nh execution (`PLACE_ORDER`, `CLOSE_ORDER`, `SYNC_STATE`) tá»›i adapter.
- Äá»‘i soÃ¡t Ä‘á»‹nh ká»³ Ä‘á»ƒ phÃ¡t hiá»‡n tiáº¿n trÃ¬nh lá»—i vÃ  degrade/break slot.
- Tá»± Ä‘á»™ng rebuild slot há»ng vÃ  auto-recovery MT5 khi Ä‘á»§ Ä‘iá»u kiá»‡n.

NÃ³i ngáº¯n gá»n: Ä‘Ã¢y lÃ  â€œbá»™ nÃ£o tráº¡ng thÃ¡i slotâ€ cá»§a runner.

**Giá»›i háº¡n node:** cáº¥u hÃ¬nh `max_slots` bá»‹ **clamp tá»‘i Ä‘a 10** slot MT5 / má»™t mÃ¡y Windows (SaaS); muá»‘n nhiá»u MT5 song song â†’ thÃªm node runner.

## 2) File chÃ­nh vÃ  vai trÃ²

### `manager.py`
Lá»›p `SlotManager` chá»©a toÃ n bá»™ Ä‘iá»u phá»‘i cho slot:
- Quáº£n lÃ½ danh sÃ¡ch `SlotRuntimeRecord` trong memory + Ä‘á»“ng bá»™ vá»›i state store.
- DÃ¹ng `SlotStateMachine` Ä‘á»ƒ chuyá»ƒn tráº¡ng thÃ¡i cÃ³ kiá»ƒm soÃ¡t.
- ÄÄƒng sá»± kiá»‡n tráº¡ng thÃ¡i (`SLOT_STATE_CHANGED`, `SLOT_DEGRADED`, `SLOT_BROKEN`) vÃ  nháº­t kÃ½ runtime.
- Táº¡o/duy trÃ¬ `LocalRiskGuard` theo tá»«ng slot cho execution command.
- TÃ­ch há»£p:
  - `RuntimeLauncher` (launch/stop/update runtime)
  - `StateSyncService` (sync state/position)
  - `MT5TerminalLivenessWatchdog` (Ä‘Ã¡nh giÃ¡ tÃ¬nh tráº¡ng MT5)
  - `MT5RecoveryCoordinator` (láº­p káº¿ hoáº¡ch/phá»¥c há»“i MT5).

CÃ¡c API váº­n hÃ nh quan trá»ng:
- `start_bot(command)`
- `stop_bot(command, keep_sticky=True)`
- `update_bot_config(command)`
- `route_execution_command(command, request)`
- `reconcile_slots()`
- `rebuild_broken_slots()`
- `recover_mt5_failures()`
- `resume_pending_starts()`
- `resume_pending_recoveries()`

---

### `state_store.py`
Lá»›p `SlotStateStore` lÆ°u/Ä‘á»c tráº¡ng thÃ¡i slot trÃªn file JSON:
- LÆ°u theo file `slot_xx.json`.
- Ghi an toÃ n báº±ng file táº¡m + `replace` (giáº£m rá»§i ro file há»ng khi ghi dá»Ÿ).
- Tá»± bootstrap record máº·c Ä‘á»‹nh náº¿u slot chÆ°a cÃ³ dá»¯ liá»‡u.
- Há»— trá»£ load tá»«ng slot, load toÃ n bá»™, vÃ  iterate record.

ÄÃ¢y lÃ  nguá»“n dá»¯ liá»‡u bá»n vá»¯ng Ä‘á»ƒ khÃ´i phá»¥c tráº¡ng thÃ¡i slot qua láº§n restart.

---

### `__init__.py`
Export lazy `SlotManager` vÃ  `SlotStateStore` Ä‘á»ƒ import thá»‘ng nháº¥t.

## 3) Luá»“ng start bot (cá»‘t lÃµi)
1. `start_bot` kiá»ƒm tra `CommandType`, bot bá»‹ disable hay khÃ´ng, profile runner cÃ³ Ä‘á»§ nÄƒng lá»±c khÃ´ng.
2. Kiá»ƒm tra account Ä‘Ã£ active chÆ°a (idempotent replay náº¿u cÃ¹ng deployment).
3. Ãp dá»¥ng quyáº¿t Ä‘á»‹nh scale VPS (`allow_start_on_this_runner`).
4. Chá»n slot theo Æ°u tiÃªn:
   - sticky slot Ä‘Ãºng account (vÃ  khá»›p credential náº¿u cÃ³),
   - slot neutral chÆ°a sticky,
   - slot reusable.
5. Gáº¯n binding + chuyá»ƒn slot sang `PREPARING`.
6. Gá»i `RuntimeLauncher.launch_start(...)`.
7. Náº¿u launch thÃ nh cÃ´ng:
   - phÃ¡t `BOT_WORKER_STARTED`,
   - active slot vÃ  watch state sync.
8. Náº¿u lá»—i:
   - phÃ¡t `BOT_START_FAILED` (runtime log),
   - cleanup runtime snapshot/job,
   - Ä‘Æ°a slot vá» tráº¡ng thÃ¡i an toÃ n (`READY`/`REBUILDING` tÃ¹y ngá»¯ cáº£nh).

## 4) Luá»“ng stop/update/execute
- **`stop_bot`**
  - TÃ¬m active slot theo account/deployment (cÃ³ fallback active job).
  - Chuyá»ƒn `STOPPING`, phÃ¡t `BOT_STOP_REQUESTED`.
  - Gá»i launcher stop vÃ  unwatch state sync.
  - Chuyá»ƒn vá» `WARM_IDLE` / `IPC_READY` / `READY` tÃ¹y cáº¥u hÃ¬nh + metadata.
  - PhÃ¡t `BOT_STOPPED`.
  - CÃ³ nhÃ¡nh idempotent cleanup náº¿u account khÃ´ng cÃ²n active.

- **`update_bot_config`**
  - Chá»‰ cho slot active/warm-bound há»£p lá»‡.
  - Hot-update runtime config khÃ´ng cáº§n stop worker/MT5.
  - Ghi metadata cáº­p nháº­t vÃ  phÃ¡t `RUNTIME_LOG` (`BOT_CONFIG_UPDATED`).

- **`route_execution_command`**
  - Chá»‰ nháº­n khi slot `ACTIVE`.
  - Cháº¡y `LocalRiskGuard` trÆ°á»›c khi gá»­i lá»‡nh.
  - Bá»• sung `trace_id`, `command_id`, `runtime_owner_token`, `runtime_generation` vÃ o request.
  - Chuyá»ƒn tiáº¿p sang adapter (`place/close/sync`) vÃ  phÃ¡t sá»± kiá»‡n káº¿t quáº£.

## 5) Reconcile vÃ  tá»± chá»¯a lá»—i
- **`reconcile_slots()`**
  - Kiá»ƒm tra worker/adapter/terminal theo slot.
  - ÄÃ¡nh dáº¥u `DEGRADED` khi lá»—i má»›i phÃ¡t sinh.
  - Náº¿u Ä‘Ã£ degraded mÃ  lá»—i kÃ©o dÃ i -> chuyá»ƒn `BROKEN`.

- **`rebuild_broken_slots()`**
  - Tá»± rebuild slot `BROKEN` (trá»« má»™t sá»‘ trÆ°á»ng há»£p MT5 cáº§n recovery riÃªng).
  - Cleanup runtime + clear binding.
  - Chuyá»ƒn `REBUILDING` -> `READY`.

- **`recover_mt5_failures()`**
  - Dá»±a trÃªn liveness report Ä‘á»ƒ quyáº¿t Ä‘á»‹nh cÃ³ recycle/recover.
  - Quáº£n lÃ½ ngÃ¢n sÃ¡ch thá»­ láº¡i, thá»i gian nguá»™i, siÃªu dá»¯ liá»‡u lá»—i.
  - CÃ³ thá»ƒ phá»¥c há»“i vá» `ACTIVE` náº¿u MT5/worker/adapter á»•n Ä‘á»‹nh láº¡i.
  - Khi quÃ¡ ngÃ¢n sÃ¡ch recovery sáº½ Ä‘Æ°a slot vá» `BROKEN`.

## 6) CÆ¡ cháº¿ an toÃ n quan trá»ng
- Chuyá»ƒn tráº¡ng thÃ¡i Ä‘i qua `SlotStateMachine` Ä‘á»ƒ trÃ¡nh nháº£y tráº¡ng thÃ¡i sai.
- Persist state thÆ°á»ng xuyÃªn vÃ o file store Ä‘á»ƒ chá»‘ng máº¥t tráº¡ng thÃ¡i khi khá»Ÿi Ä‘á»™ng láº¡i tiáº¿n trÃ¬nh.
- Sticky account chá»‰ lÃ  affinity lá»‹ch sá»­, khÃ´ng Ä‘Æ°á»£c cháº·n vÃ´ lÃ½ slot sáº¡ch cho account má»›i.
- Risk guard per-slot chá»‘ng lá»‡nh trade nguy hiá»ƒm/láº·p láº¡i.
- Event/runtime log Ä‘áº§y Ä‘á»§ Ä‘á»ƒ truy váº¿t nguyÃªn nhÃ¢n fail/start/stop/recovery.

## 7) Checklist onboard nhÃ¢n viÃªn má»›i
1. Äá»c `SlotState`/`SlotStateMachine` trong `runner/models` trÆ°á»›c.
2. Äá»c `start_bot`, `stop_bot`, `route_execution_command` Ä‘á»ƒ náº¯m flow chÃ­nh.
3. Äá»c `reconcile_slots`, `rebuild_broken_slots`, `recover_mt5_failures` Ä‘á»ƒ hiá»ƒu self-healing.
4. Äá»c `state_store.py` Ä‘á»ƒ hiá»ƒu cÆ¡ cháº¿ persist vÃ  khá»Ÿi táº¡o slot máº·c Ä‘á»‹nh.
5. Kiá»ƒm tra metadata quan trá»ng trong record:
   - `ipc_ready`, `resident_worker_*`
   - `runtime_generation`, `runtime_owner_token_present`
   - `mt5_recovery_*`
6. Thá»±c hÃ nh: gá»­i chuá»—i START -> PLACE_ORDER -> STOP vÃ  Ä‘á»‘i chiáº¿u event/state theo tá»«ng bÆ°á»›c.

## 8) TÃ³m táº¯t 1 cÃ¢u cho training
`runner/slot_manager` lÃ  lá»›p Ä‘iá»u phá»‘i tráº¡ng thÃ¡i slot Ä‘áº§u-cuá»‘i: chá»n slot, cháº¡y/dá»«ng bot, route execution, vÃ  tá»± chá»¯a lá»—i Ä‘á»ƒ node runner giá»¯ Ä‘Æ°á»£c tÃ­nh á»•n Ä‘á»‹nh production.
