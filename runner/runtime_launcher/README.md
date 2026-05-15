# runner/runtime_launcher - Nhiá»‡m vá»¥ vÃ  luá»“ng khá»Ÿi cháº¡y runtime


## 1) Má»¥c tiÃªu cá»§a module
`runner/runtime_launcher` lÃ  lá»›p chá»‹u trÃ¡ch nhiá»‡m khá»Ÿi cháº¡y vÃ  dá»«ng runtime bot theo slot má»™t cÃ¡ch an toÃ n.

Nhiá»‡m vá»¥ chÃ­nh:
- Chuáº©n hÃ³a payload job Ä‘á»ƒ spawn worker runtime.
- Quáº£n lÃ½ ownership runtime (`runtime_owner_token`, `runtime_generation`).
- Há»— trá»£ nhiá»u cháº¿ Ä‘á»™ start:
  - attach terminal sáºµn cÃ³
  - clean-slot start (khá»Ÿi cháº¡y sáº¡ch)
  - interactive handoff theo session policy
- Dá»«ng runtime theo soft/hard stop cÃ³ kiá»ƒm soÃ¡t.
- Quáº£n lÃ½ snapshot runtime phá»¥c vá»¥ restore/retry.

NÃ³i ngáº¯n gá»n: Ä‘Ã¢y lÃ  â€œbá»™ Ä‘iá»u khiá»ƒn vÃ²ng Ä‘á»i runtime processâ€ giá»¯a control-plane vÃ  worker.

## 2) CÃ¡c file chÃ­nh vÃ  vai trÃ²

### `launcher.py`
Chá»©a lÃµi `RuntimeLauncher` vÃ  káº¿t quáº£ `RuntimeLaunchResult`.

#### `RuntimeLaunchResult`
Tráº£ káº¿t quáº£ launch gá»“m:
- `slot_id`, `worker_pid`, `adapter_pid`, `terminal_path`
- `active_job_path`
- tráº¡ng thÃ¡i handoff (`handoff_pending`, `target_session_id`)
- cá» attach terminal vÃ  timeout ready tÆ°Æ¡ng á»©ng.

#### `RuntimeLauncher`
NhÃ³m chá»©c nÄƒng chÃ­nh:
- Quáº£n lÃ½ file tráº¡ng thÃ¡i:
  - `active_jobs`
  - `pending_jobs`
  - `detach_signals` / `detach_ack`
  - interactive launch request/response
- Build payload runtime tá»« `RunnerCommand` + `SlotRuntimeRecord`.
- Validate Ä‘iá»u kiá»‡n start:
  - credentials runtime
  - IPC ready
  - resident worker
  - broker/server phÃ¹ há»£p slot
- Spawn worker/adapters theo runtime language.
- Há»— trá»£ GsAlgo external runtime vÃ  cáº¥u hÃ¬nh state backend.
- Äiá»u phá»‘i stop:
  - soft detach trÆ°á»›c
  - fallback hard kill náº¿u cáº§n
  - cleanup artifacts + terminal kill theo policy.

---

### `snapshot_store.py`
Chá»©a logic lÆ°u/Ä‘á»c snapshot runtime:
- Sinh `snapshot_key` á»•n Ä‘á»‹nh theo deployment/profile/account.
- Serialize snapshot an toÃ n JSON.
- LÆ°u envelope snapshot cÃ³ metadata:
  - `saved_at`, `reason`, `strategy_id`, `bot_version`, `slot_id`, ...
- Load snapshot cÃ³ kiá»ƒm tra compatibility theo job hiá»‡n táº¡i.
- Peek metadata nhanh Ä‘á»ƒ quyáº¿t Ä‘á»‹nh cÃ³ restore candidate hay khÃ´ng.

Ã nghÄ©a: há»— trá»£ khá»Ÿi Ä‘á»™ng láº¡i runtime nhanh vÃ  Ä‘Ãºng ngá»¯ cáº£nh job.

---

### `__init__.py`
Export API cÃ´ng khai:
- `RuntimeLauncher`
- `RuntimeLaunchResult`

## 3) Luá»“ng start bot Ä‘iá»ƒn hÃ¬nh
1. Nháº­n `RunnerCommand` start bot + `SlotRuntimeRecord`.
2. Kiá»ƒm tra preconditions:
   - credential nguá»“n chuáº©n
   - slot cÃ³ Ä‘á»§ Ä‘iá»u kiá»‡n IPC/start policy
3. Build payload runtime vÃ  gáº¯n runtime ownership token/generation.
4. Chá»n Ä‘Æ°á»ng launch:
   - `prepared worker` reuse (náº¿u cÃ³)
   - `interactive handoff` (náº¿u policy/session yÃªu cáº§u)
   - spawn runtime trá»±c tiáº¿p
5. Ghi `active_job` + cáº­p nháº­t tráº¡ng thÃ¡i spawn/runtime.
6. Tráº£ `RuntimeLaunchResult` cho lá»›p Ä‘iá»u phá»‘i phÃ­a trÃªn.

## 4) Luá»“ng stop Ä‘iá»ƒn hÃ¬nh
1. Æ¯u tiÃªn soft stop qua detach signal + chá» ack.
2. Náº¿u soft timeout hoáº·c fail (vÃ  policy cho phÃ©p), fallback hard stop process.
3. Kill slot terminal theo policy cáº¥u hÃ¬nh.
4. Dá»n artifacts:
   - launch request/response
   - execution artifacts
   - active job / detach files liÃªn quan.

## 5) CÃ¡c cÆ¡ cháº¿ an toÃ n Ä‘Ã¡ng chÃº Ã½
- Runtime ownership:
  - `runtime_owner_token`
  - `runtime_generation`
  -> giÃºp trÃ¡nh ghi Ä‘Ã¨/Ä‘iá»u khiá»ƒn nháº§m runtime cÅ©.
- Secret handling:
  - ghi password sang runtime secret ref
  - scrub plaintext trong job payload.
- Pre-start clean:
  - cÃ³ thá»ƒ cÆ°á»¡ng bá»©c kill terminal trÆ°á»›c start Ä‘á»ƒ trÃ¡nh tráº¡ng thÃ¡i báº©n.
- Interactive handoff:
  - báº£o Ä‘áº£m process MT5 khá»›p session policy (Ä‘áº·c biá»‡t vá»›i mÃ´i trÆ°á»ng interactive).

## 6) Checklist train nhÃ¢n viÃªn má»›i
1. Hiá»ƒu 3 kiá»ƒu start:
   - prepared attach
   - interactive handoff
   - spawn trá»±c tiáº¿p
2. Biáº¿t `active_jobs` lÃ  nguá»“n sá»± tháº­t runtime hiá»‡n táº¡i.
3. Khi start fail, kiá»ƒm tra theo thá»© tá»±:
   - IPC/resident worker condition
   - broker/server mismatch
   - spawn pending/fatal runtime_state
4. Khi stop khÃ´ng sáº¡ch, kiá»ƒm tra:
   - detach ack cÃ³ vá» khÃ´ng
   - policy hard kill cÃ³ báº­t khÃ´ng
   - terminal cÃ²n PID nÃ o khÃ´ng
5. Náº¯m snapshot store Ä‘á»ƒ phÃ¢n tÃ­ch restore candidate vÃ  mismatch.

## 7) TÃ³m táº¯t 1 cÃ¢u Ä‘á»ƒ onboarding
`runner/runtime_launcher` lÃ  lá»›p Ä‘iá»u khiá»ƒn khá»Ÿi cháº¡y/dá»«ng runtime bot theo slot vá»›i cÆ¡ cháº¿ ownership, handoff vÃ  cleanup an toÃ n Ä‘á»ƒ giáº£m lá»—i vÃ²ng Ä‘á»i process.
