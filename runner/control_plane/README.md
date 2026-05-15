# runner/control_plane - Cáº§u ná»‘i runner <-> Linux backend


## 1) Nhiá»‡m vá»¥ chÃ­nh
`runner/control_plane` lÃ  lá»›p tÃ­ch há»£p giá»¯a Windows runner vÃ  backend Linux.

Module nÃ y chá»‹u trÃ¡ch nhiá»‡m:
- Chuáº©n hÃ³a dá»¯ liá»‡u backend thÃ nh `RunnerCommand` ná»™i bá»™.
- Gá»­i tráº¡ng thÃ¡i giao lá»‡nh (`dispatched`, `acknowledged`, `failed`) vá» backend.
- Gá»­i event runtime vá» backend, cÃ³ idempotency + retry khi lá»—i máº¡ng.
- ÄÄƒng kÃ½ metadata node/slot Ä‘á»‹nh ká»³ Ä‘á»ƒ backend scheduler biáº¿t nÄƒng lá»±c runner.

NÃ³i ngáº¯n gá»n: Ä‘Ã¢y lÃ  â€œcá»•ng Ä‘iá»u phá»‘i control-planeâ€ cá»§a runner.

## 2) Vai trÃ² tá»«ng file

### `service.py`
Chá»©a 2 khá»‘i quan trá»ng:
- `BackendIntegratedEventPublisher`
  - ÄÄƒng sá»± kiá»‡n lÃªn backend (vÃ  tÃ¹y chá»n pháº£n chiáº¿u sang luá»“ng Redis).
  - LÆ°u event vÃ o store Ä‘á»ƒ retry khÃ´ng máº¥t dá»¯ liá»‡u khi backend táº¡m lá»—i.
  - Gá»­i cáº£nh bÃ¡o Telegram khi giao event backend tháº¥t báº¡i.
- `RunnerControlPlaneService`
  - Cháº¡y luá»“ng xá»­ lÃ½ cho hÃ ng Ä‘á»£i lá»‡nh vÃ  hÃ ng Ä‘á»£i xÃ¡c minh.
  - PhÃ¢n tÃ­ch tin nháº¯n, xá»­ lÃ½ tráº¡ng thÃ¡i giao lá»‡nh idempotent.
  - Hydrate `START_BOT` báº±ng package tá»« backend trÆ°á»›c khi submit vÃ o manager.

---

### `client.py`
`LinuxBackendClient` vÃ  helper chuáº©n hÃ³a payload:
- HTTP client: `fetch_bundle`, `fetch_deployment_package`, `post_event`, `post_registration`, `post_command_delivery`, bootstrap/readiness **GET** (probe read-only), v.v.
- Chuáº©n hÃ³a headers/auth/API key.
- `fetch_command(command_id)`: Ä‘á»c command theo id (há»— trá»£ tÃ­ch há»£p/kiá»ƒm tra) â€” **khÃ´ng** pháº£i vÃ²ng láº¥y lá»‡nh chÃ­nh; lá»‡nh chÃ­nh Ä‘áº¿n qua **Redis** á»Ÿ `RunnerControlPlaneService`.
- `resolve_runner_command(...)`: cá»‘ parse schema chuáº©n, fallback tá»« Linux row cÅ©.
- `hydrate_start_command(...)`: há»£p nháº¥t command vá»›i deployment/account package tá»« backend.

File nÃ y lÃ  Ä‘iá»ƒm then chá»‘t Ä‘á»ƒ Ä‘áº£m báº£o tÆ°Æ¡ng thÃ­ch contract giá»¯a Windows runner vÃ  backend Linux.

---

`AccountVerifier` cho kiá»ƒm tra account MT5:
- Chuáº©n bá»‹ terminal/config, init/login/verify session MT5.
- Há»— trá»£ nhiá»u mode:
  - warm attach
  - template no-kill
  - terminal log fast-path
- CÃ³ lock Ä‘á»ƒ trÃ¡nh Ä‘á»¥ng nhau khi init MT5.

---

### `registration.py`
`RunnerRegistrationAgent`:
- XÃ¢y payload Ä‘Äƒng kÃ½ runner (version, capability, scale_vps, slot inventory, bot catalog).
- Sync Ä‘á»‹nh ká»³ vá»›i backend.
- CÃ³ signature Ä‘á»ƒ chá»‰ gá»­i láº¡i khi tráº¡ng thÃ¡i thá»±c sá»± thay Ä‘á»•i.

GiÃºp scheduler backend cÃ³ cÃ¡i nhÃ¬n Ä‘Ãºng vá» tráº¡ng thÃ¡i vÃ  kháº£ nÄƒng nháº­n táº£i cá»§a node.

---

### `idempotency.py`
`FileBackedIdempotencyStore`:
- LÆ°u record idempotency theo key dÆ°á»›i dáº¡ng JSON file.
- Há»— trá»£ `get/put/merge/iter`.
- Ghi file an toÃ n vá»›i temp file + `os.replace` + retry (phÃ¹ há»£p mÃ´i trÆ°á»ng Windows dá»… lock file).


---

### `bot_catalog.py`
QuÃ©t catalog bot tá»« thÆ° má»¥c bot-trading:
- Äá»c manifest/bootstrap metadata, sanitize thÃ´ng tin nháº¡y cáº£m.
- Tráº£ danh sÃ¡ch bot/codes/names cho registration + heartbeat.
- Há»— trá»£ exclude bot theo cáº¥u hÃ¬nh.

Manifest-only registry note:
- Khi `BOT_TRADING_ROOT` **trá» tá»›i** `bot-runner` hoáº·c thÆ° má»¥c gá»‘c cÃ³ `_catalog_policy.json`, scanner cháº¡y á»Ÿ cháº¿ Ä‘á»™ **manifest-only**: chá»‰ cÃ¡c thÆ° má»¥c con trá»±c tiáº¿p cÃ³ `bot_manifest.json` há»£p lá»‡ má»›i Ä‘Æ°á»£c Ä‘Æ°a vÃ o catalog bÃ¡o cÃ¡o.
- ThÆ° má»¥c con cÃ³ tÃªn báº¯t Ä‘áº§u báº±ng `_` hoáº·c `.` (vÃ­ dá»¥ `_templates/`) **khÃ´ng** Ä‘Æ°á»£c quÃ©t thÃ nh má»™t bot.

---

### `__init__.py`
File package marker (khÃ´ng export logic chÃ­nh).

## 3) Luá»“ng command control-plane
1. Consumer Ä‘á»c message tá»« **Redis** (kiá»ƒu key cÃ³ thá»ƒ lÃ  stream hoáº·c list â€” `_pop_queue_message` trong `service.py`).
2. Parse/resolve command vá» `RunnerCommand`.
3. Kiá»ƒm tra command Ä‘Ã£ xá»­ lÃ½ chÆ°a (idempotency store).
4. Gá»­i tráº¡ng thÃ¡i `dispatched`.
5. Vá»›i `START_BOT`, fetch package vÃ  hydrate command.
6. Submit vÃ o `RunnerManager` vÃ  chá» káº¿t quáº£.
7. Gá»­i `acknowledged` hoáº·c `failed` vá» backend.
8. Náº¿u lá»—i, phÃ¡t event `COMMAND_REJECTED`/`RUNTIME_LOG`.

2. Xáº¿p hÃ ng theo slot Ä‘á»ƒ trÃ¡nh verify chá»“ng chÃ©o cÃ¹ng slot.
4. Fetch account bundle tá»« backend.
5. Cháº¡y `AccountVerifier.verify(...)` (direct hoáº·c interactive handoff).
6. Callback káº¿t quáº£ vá» backend.
7. Cháº¡y háº­u xá»­ lÃ½:
   - Ä‘Ã¡nh dáº¥u category lá»—i (credential/mt5/unknown)
   - trigger recovery náº¿u lÃ  lá»—i MT5 cÃ³ thá»ƒ há»“i phá»¥c.
8. Náº¿u callback lá»—i, chuyá»ƒn `callback_pending` vÃ  retry theo lá»‹ch.

## 5) CÆ¡ cháº¿ an toÃ n quan trá»ng
- Event publish cÃ³ retry loop, khÃ´ng máº¥t event khi backend giÃ¡n Ä‘oáº¡n ngáº¯n.
- Registration chá»‰ sync khi payload thay Ä‘á»•i Ä‘á»ƒ giáº£m táº£i backend.

## 6) Biáº¿n mÃ´i trÆ°á»ng/váº­n hÃ nh cáº§n chÃº Ã½
- **Báº¯t buá»™c cho live:** `REDIS_URL` hoáº·c `BOT_COMMAND_QUEUE_REDIS_URL` (writer), `NODE_ID` / `RUNNER_ID`, backend URL + API key (xem `ensure_required_env` / `RunnerEnv`).
- `RUNNER_TRANSPORT` / `RUNNER_COMMAND_TRANSPORT`: nÃªn Ä‘áº·t `redis_queue` (giÃ¡ trá»‹ khÃ¡c bá»‹ bá» qua, cÃ³ log cáº£nh bÃ¡o).
- Backend:
  - `backend_url`, `backend_api_key`, `backend_api_header_name`
  - `backend_auth_bearer_enabled`, `backend_http_timeout_sec`
- Queue/consumer:
  - `control_plane_consumer_count`
- Event retry:
  - `runner_event_retry_sec`
- Registration:
  - `runner_registration_enabled`, `runner_registration_interval_sec`

## 7) Checklist onboard nhÃ¢n viÃªn má»›i
2. Äá»c `client.py` Ä‘á»ƒ hiá»ƒu contract backend vÃ  hydrate `START_BOT`.
4. Äá»c `idempotency.py` Ä‘á»ƒ hiá»ƒu vÃ¬ sao command/event khÃ´ng bá»‹ xá»­ lÃ½ láº·p.
5. Äá»c `registration.py` + `bot_catalog.py` Ä‘á»ƒ hiá»ƒu dá»¯ liá»‡u scheduler nhÃ¬n tháº¥y tá»« runner.
6. Thá»±c hÃ nh 2 ca:
   - command success + failed delivery

## 8) TÃ³m táº¯t 1 cÃ¢u cho training
`runner/control_plane` lÃ  lá»›p tÃ­ch há»£p sáº£n xuáº¥t giá»¯a runner vÃ  backend Linux: nháº­n/giao lá»‡nh, verify account, publish event cÃ³ retry-idempotency, vÃ  Ä‘Äƒng kÃ½ nÄƒng lá»±c node Ä‘á»ƒ scheduler phÃ¢n táº£i an toÃ n.
