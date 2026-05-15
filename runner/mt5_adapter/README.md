# runner/mt5_adapter - Nhiá»‡m vá»¥ vÃ  kiáº¿n trÃºc adapter MT5

## 1) Má»¥c tiÃªu cá»§a module
`runner/mt5_adapter` lÃ  lá»›p adapter thá»±c thi lá»‡nh giao dá»‹ch theo slot, giÃºp tÃ¡ch:
- Lá»›p Ä‘iá»u phá»‘i runtime (orchestrator/control-plane)
- Khá»i lá»›p giao tiáº¿p thá»±c táº¿ vá»›i worker MT5 theo tá»«ng slot.

Nhiá»‡m vá»¥ chÃ­nh:
- Chuáº©n hÃ³a interface thao tÃ¡c execution theo slot.
- Táº¡o/attach session runtime cho slot.
- Äá»“ng bá»™ tráº¡ng thÃ¡i positions/orders.
- Thá»±c thi lá»‡nh `PLACE_ORDER`, `CLOSE_ORDER` qua bridge tá»›i worker.

## 2) Module nÃ y lÃ m / khÃ´ng lÃ m
### CÃ³ lÃ m
- Äá»‹nh nghÄ©a protocol chung cho execution adapter.
- Cung cáº¥p adapter tháº­t kiá»ƒu worker-managed qua file bridge.
- Cung cáº¥p adapter mock cho test.

### KhÃ´ng lÃ m
- KhÃ´ng trá»±c tiáº¿p Ä‘iá»u phá»‘i lifecycle slot toÃ n cá»¥c.
- KhÃ´ng tá»± sinh chiáº¿n lÆ°á»£c giao dá»‹ch.

## 3) CÃ¡c file chÃ­nh vÃ  vai trÃ²

### `base.py`
Äá»‹nh nghÄ©a contract lÃµi:
- `MT5OrderResult`: káº¿t quáº£ thao tÃ¡c lá»‡nh (accepted/reason/payload).
- `MT5SlotSession`: snapshot session cá»§a slot Ä‘ang attach (slot, terminal, worker, account/deployment, owner token, runtime generation...).
- `SlotExecutionAdapter` (Protocol): interface chuáº©n gá»“m:
  - `resolve_terminal_path`
  - `start_or_attach`
  - `sync_state`
  - `place_order`
  - `close_order`

Ã nghÄ©a: toÃ n há»‡ thá»‘ng gá»i adapter qua interface thá»‘ng nháº¥t, khÃ´ng phá»¥ thuá»™c implementation cá»¥ thá»ƒ.

---

### `file_bridge.py`
Chá»©a `FileBridgeClient` giao tiáº¿p vá»›i worker qua file request/response:
- Ghi request JSON vÃ o thÆ° má»¥c bridge theo `slot_id`.
- Worker Ä‘á»c qua helper `runner.app.shared.execution_bridge_files` (Ä‘á»•i tÃªn `.json` â†’ `.processing` khi báº¯t Ä‘áº§u xá»­ lÃ½, trÃ¡nh xá»­ lÃ½ trÃ¹ng).
- Poll file response theo `request_id` Ä‘áº¿n khi timeout.
- Gáº¯n metadata runtime ownership:
  - `runtime_owner_token`
  - `runtime_generation`
- Tráº£ `BridgeResponse` chuáº©n hÃ³a.

Ã nghÄ©a: bridge Ä‘Æ¡n giáº£n, tÃ¡ch process an toÃ n, dá»… debug theo file artifact.

---

### `worker_managed.py`
Chá»©a 2 adapter:

#### `WorkerManagedMT5Adapter` (adapter thá»±c)
- Resolve terminal path theo slot.
- `start_or_attach(...)`:
  - theo dÃµi `active_jobs/<profile>.json`
  - chá»‰ attach khi `runtime_state == running`
  - báº¯t lá»—i náº¿u state fatal hoáº·c timeout.
- `sync_state(...)`:
  - gá»i bridge command `SYNC_STATE`
  - náº¿u bridge lá»—i thÃ¬ fallback snapshot tá»« file persisted.
- `place/close_order(...)`:
  - gá»­i command tÆ°Æ¡ng á»©ng qua bridge
  - tráº£ `MT5OrderResult`.

#### `MockExecutionAdapter` (adapter test)
- KhÃ´ng dÃ¹ng MT5 tháº­t.
- Tráº£ session/snapshot giáº£ láº­p.
- LuÃ´n tráº£ lá»‡nh thÃ nh cÃ´ng Ä‘á»ƒ phá»¥c vá»¥ unit/integration test.

---

### `__init__.py`
Export API cÃ´ng khai:
- `MT5OrderResult`, `MT5SlotSession`, `SlotExecutionAdapter`
- `WorkerManagedMT5Adapter`, `MockExecutionAdapter`

## 4) Luá»“ng execution Ä‘iá»ƒn hÃ¬nh
1. ThÃ nh pháº§n Ä‘iá»u phá»‘i chá»n slot vÃ  cÃ³ `SlotRuntimeRecord`.
2. Gá»i `adapter.start_or_attach(record, timeout_sec)` Ä‘á»ƒ láº¥y `MT5SlotSession`.
3. Gá»i `adapter.sync_state(session)` Ä‘á»ƒ láº¥y tráº¡ng thÃ¡i hiá»‡n táº¡i.
4. Khi cáº§n giao dá»‹ch:
   - `place_order(...)`
   - `close_order(...)`
5. Adapter gá»­i request qua file bridge tá»›i worker slot vÃ  nháº­n pháº£n há»“i.

## 5) Äiá»ƒm cáº§n lÆ°u Ã½ váº­n hÃ nh
- Session attach phá»¥ thuá»™c `active_jobs` vÃ  `runtime_state`; náº¿u worker chÆ°a lÃªn `running` sáº½ timeout.
- Bridge timeout lÃ  lá»—i thÆ°á»ng gáº·p khi worker treo/cháº¿t hoáº·c inbox/outbox file lá»—i.
- `runtime_owner_token` vÃ  `runtime_generation` giÃºp giáº£m nguy cÆ¡ gá»­i lá»‡nh nháº§m runtime cÅ©.
- `sync_state` cÃ³ fallback snapshot Ä‘á»ƒ há»‡ thá»‘ng khÃ´ng â€œmÃ¹ hoÃ n toÃ nâ€ khi bridge táº¡m lá»—i.

## 6) Checklist train nhÃ¢n viÃªn má»›i
1. Thuá»™c 2 lá»›p chÃ­nh:
   - `WorkerManagedMT5Adapter` (production)
   - `MockExecutionAdapter` (test)
2. Hiá»ƒu bridge file lÃ  giao tiáº¿p liÃªn tiáº¿n trÃ¬nh theo slot.
3. Khi lá»—i execution, kiá»ƒm tra theo thá»© tá»±:
   - `active_jobs` cÃ³ Ä‘Ãºng slot/profile khÃ´ng
   - `runtime_state` Ä‘Ã£ `running` chÆ°a
   - request/response file bridge cÃ³ sinh ra khÃ´ng
   - worker slot cÃ²n sá»‘ng khÃ´ng
4. Náº¯m ráº±ng adapter chá»‰ lÃ  â€œcáº§u ná»‘i executionâ€, khÃ´ng pháº£i nÆ¡i quyáº¿t Ä‘á»‹nh business logic.

## 7) TÃ³m táº¯t 1 cÃ¢u Ä‘á»ƒ onboarding
`runner/mt5_adapter` lÃ  lá»›p cáº§u ná»‘i chuáº©n hÃ³a giá»¯a runtime Ä‘iá»u phá»‘i vÃ  worker MT5 theo slot, Ä‘áº£m báº£o thao tÃ¡c execution Ä‘i qua má»™t interface thá»‘ng nháº¥t, dá»… kiá»ƒm soÃ¡t vÃ  dá»… test.
