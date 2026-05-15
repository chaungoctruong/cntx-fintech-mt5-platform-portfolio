# runner/models - Nhiá»‡m vá»¥ vÃ  chuáº©n dá»¯ liá»‡u lÃµi

Xem chÃ­nh sÃ¡ch lá»‡nh tá»•ng thá»ƒ: [`../../AGENTS.md`](../../AGENTS.md) (Redis-only cho intake lá»‡nh; HTTP lÃ  API phá»¥ trá»£).

## 1) Má»¥c tiÃªu cá»§a module
`runner/models` chá»©a cÃ¡c model lÃµi cho runtime slot cá»§a runner:
- Chuáº©n hÃ³a tráº¡ng thÃ¡i slot vÃ  vÃ²ng Ä‘á»i slot.
- Chuáº©n hÃ³a binding giá»¯a slot vÃ  account/deployment.
- Chuáº©n hÃ³a quy Æ°á»›c tÃªn slot giá»¯a storage ná»™i bá»™ vÃ  contract vá»›i backend.
- Äá»‹nh nghÄ©a policy tÃ i nguyÃªn theo profile runner (light/normal/heavy).

NÃ³i ngáº¯n gá»n: Ä‘Ã¢y lÃ  lá»›p â€œdomain modelâ€ Ä‘á»ƒ má»i thÃ nh pháº§n khÃ¡c nÃ³i cÃ¹ng má»™t ngÃ´n ngá»¯ tráº¡ng thÃ¡i.

## 2) File nÃ o lÃ m gÃ¬

### `slot_runtime.py`
LÃ  file quan trá»ng nháº¥t, Ä‘á»‹nh nghÄ©a:
- `RunnerProfileClass`: `light`, `normal`, `heavy`.
- `SlotState`: toÃ n bá»™ state lifecycle cá»§a slot (EMPTY, READY, ACTIVE, DEGRADED, BROKEN, ...).
- `SlotFailureCategory`: phÃ¢n loáº¡i lá»—i (MT5, credential, process, ...).
- `SlotBinding`: dá»¯ liá»‡u gáº¯n account/deployment/bot vÃ o slot.
- `SlotRuntimeRecord`: báº£n ghi runtime Ä‘áº§y Ä‘á»§ cá»§a má»™t slot.
- `SlotStateMachine`: luáº­t chuyá»ƒn tráº¡ng thÃ¡i há»£p lá»‡ + persist/emit hook.
- `runner_profile_supports(...)`: kiá»ƒm tra compatibility bot profile vÃ  runner profile.

---

### `slot_contract.py`
Chá»©a quy Æ°á»›c mapping vÃ  dá»¯ liá»‡u contract cho control-plane:
- `slot_storage_id(...)`: chuáº©n hÃ³a id theo dáº¡ng storage (vÃ­ dá»¥ `slot_01`).
- `slot_contract_id(...)`: chuáº©n hÃ³a id theo dáº¡ng contract/backend (vÃ­ dá»¥ `slot-01`).
- `slot_control_plane_state(...)`: gom nhiá»u state runtime thÃ nh nhÃ³m tráº¡ng thÃ¡i control-plane (`ready`, `allocated`, `degraded`, `broken`).
- `summarize_mt5_recovery(...)`: tá»•ng há»£p tÃ¬nh tráº¡ng recovery MT5 toÃ n node.

---

### `resource_policy.py`
Äá»‹nh nghÄ©a policy tÃ i nguyÃªn runner theo profile:
- `RunnerResourcePolicy`: dataclass policy.
- `DEFAULT_RESOURCE_POLICIES`: bá»™ máº·c Ä‘á»‹nh cho light/normal/heavy.
- `resolve_runner_resource_policy(...)`: resolve policy hiá»‡u lá»±c theo `runner_profile` vÃ  `max_slots`.

---

### `__init__.py`
Export cÃ¡c model cÃ´ng khai Ä‘á»ƒ module khÃ¡c import thá»‘ng nháº¥t.

## 3) Ã nghÄ©a váº­n hÃ nh thá»±c táº¿
`runner/models` lÃ  â€œsingle source of truthâ€ cho state slot.
Khi gateway/orchestrator/control_plane/registration bÃ¡o tÃ¬nh tráº¡ng slot, táº¥t cáº£ Ä‘á»u dá»±a vÃ o cÃ¡c model nÃ y Ä‘á»ƒ:
- TrÃ¡nh lá»‡ch nghÄ©a giá»¯a cÃ¡c service.
- TrÃ¡nh bug do Ä‘á»•i tÃªn state hoáº·c mapping khÃ´ng Ä‘á»“ng bá»™.
- Báº£o Ä‘áº£m payload gá»­i backend nháº¥t quÃ¡n theo contract.

## 4) CÃ¡c Ä‘iá»ƒm quan trá»ng cáº§n náº¯m khi train nhÃ¢n viÃªn

### State runtime vs state control-plane
- Runtime state trong `SlotState` ráº¥t chi tiáº¿t (vÃ­ dá»¥ `IPC_CHECKING`, `RESIDENT_STARTING`, `VERIFYING`...).
- Control-plane state chá»‰ lÃ  nhÃ³m tá»•ng quÃ¡t (`ready`, `allocated`, `degraded`, `broken`) Ä‘á»ƒ backend/scheduler quyáº¿t Ä‘á»‹nh nhanh.

### Start eligibility khÃ´ng chá»‰ dá»±a vÃ o â€œslot ráº£nhâ€
Trong `slot_contract.py`, slot Ä‘Æ°á»£c xem lÃ  cÃ³ thá»ƒ nháº­n account má»›i cÃ²n phá»¥ thuá»™c:
- `ipc_ready`
- resident worker cÃ²n sá»‘ng/fresh heartbeat
- binding hiá»‡n táº¡i
- chÃ­nh sÃ¡ch clean start

=> NhÃ¬n â€œREADYâ€ chÆ°a Ä‘á»§, pháº£i nhÃ¬n thÃªm `start_eligible` vÃ  `start_block_reason`.

### Quy Æ°á»›c ID slot
- Ná»™i bá»™ file/storage dÃ¹ng `slot_01`.
- Contract/backend dÃ¹ng `slot-01`.
- LuÃ´n dÃ¹ng helper chuyá»ƒn Ä‘á»•i, khÃ´ng hard-code chuá»—i.

## 5) Checklist onboarding nhanh
1. Thuá»™c 3 enum chÃ­nh: `RunnerProfileClass`, `SlotState`, `SlotFailureCategory`.
2. Hiá»ƒu `SlotRuntimeRecord` lÃ  record chuáº©n cá»§a má»—i slot.
3. Khi debug Ä‘iá»u phá»‘i slot, Æ°u tiÃªn Ä‘á»c:
   - `slot_control_plane_state`
   - `start_eligible`
   - `start_block_reason`
4. KhÃ´ng tá»± táº¡o mapping state thá»§ cÃ´ng á»Ÿ module khÃ¡c; dÃ¹ng hÃ m trong `slot_contract.py`.
5. Khi thÃªm state má»›i, pháº£i cáº­p nháº­t:
   - state machine transition
   - mapping control-plane
   - logic inventory/recovery náº¿u liÃªn quan.

## 6) TÃ³m táº¯t 1 cÃ¢u Ä‘á»ƒ onboarding
`runner/models` lÃ  lá»›p chuáº©n hÃ³a tráº¡ng thÃ¡i slot vÃ  policy tÃ i nguyÃªn cá»§a runner, giÃºp toÃ n há»‡ thá»‘ng Ä‘iá»u phá»‘i vÃ  quan sÃ¡t slot theo cÃ¹ng má»™t contract.
