# `runner/` â€” Má»¥c lá»¥c tÃ i liá»‡u ná»™i bá»™


## ÄÆ°á»ng dá»¯ liá»‡u lá»‡nh (tÃ³m táº¯t Ä‘á»ƒ khÃ´ng nháº§m)

| Luá»“ng | Redis / cá»•ng | File / module tiÃªu thá»¥ |
|--------|----------------|-------------------------|
| **á»¨ng dá»¥ng nhá» vÃ²ng Ä‘á»i** (báº­t/táº¯t/tÃ¡ch má»m/dá»n) | Luá»“ng theo `MT5_COMMAND_STREAM_KEY` + luá»“ng theo nÃºt (`RunnerEnv`) | `app/gateway/redis_listener.py` â†’ `storage/pending_jobs/` â†’ `app/orchestrator/job_watcher.py` |
| **Lá»‡nh ná»™i bá»™ / cÃ´ng cá»¥** | KhÃ´ng qua Redis cÃ´ng khai | `command_channel/` (HTTP/TCP mÃ¡y cá»¥c bá»™) â†’ Ä‘á»• vÃ o `RunnerManager` |

## README theo thÆ° má»¥c (train láº§n lÆ°á»£t)

1. [`app/README.md`](app/README.md) â€” cá»•ng, Ä‘iá»u phá»‘i, worker, lÆ°u trá»¯.
2. [`control_plane/README.md`](control_plane/README.md) â€” tiÃªu thá»¥ Redis + HTTP mÃ¡y chá»§ + xÃ¡c minh.
3. [`services/README.md`](services/README.md) â€” `node_control`, `RunnerManager`, khÃ´i phá»¥c.
4. [`command_channel/README.md`](command_channel/README.md) â€” trÃ¬nh láº¯ng nghe ná»™i bá»™.
5. [`slot_manager/README.md`](slot_manager/README.md) â€” tráº¡ng thÃ¡i slot, báº­t/táº¯t, tuyáº¿n thá»±c thi.
6. [`schemas/README.md`](schemas/README.md) â€” `RunnerCommand` / `RunnerEvent`.
7. [`models/README.md`](models/README.md) â€” tráº¡ng thÃ¡i slot, mÃ£ há»£p Ä‘á»“ng.
8. [`mt5_adapter/README.md`](mt5_adapter/README.md) â€” cáº§u ná»‘i tá»›i worker MT5.
9. [`risk_guard/README.md`](risk_guard/README.md) â€” giá»›i háº¡n tá»‘c Ä‘á»™ / idempotent.
10. [`state_sync/README.md`](state_sync/README.md) â€” há»i tráº¡ng thÃ¡i, vá»‹ trÃ­ sá»± kiá»‡n.
11. [`runtime_launcher/README.md`](runtime_launcher/README.md) â€” khá»Ÿi cháº¡y / dá»«ng tiáº¿n trÃ¬nh khi cháº¡y.
12. [`event_publisher/README.md`](event_publisher/README.md) â€” Ä‘áº©y luá»“ng Redis + nhÃ¡nh Telegram phÃ¡t sá»± kiá»‡n.
13. [`monitoring/README.md`](monitoring/README.md) â€” nhá»‹p tim, sá»‘ng, chá»‰ sá»‘.
14. [`alerts/README.md`](alerts/README.md) â€” thÃ´ng bÃ¡o Telegram.
15. [`app/worker/bot_runner/run_main_flow/README.md`](app/worker/bot_runner/run_main_flow/README.md) â€” báº£n Ä‘á»“ tá»‡p luá»“ng `START_BOT`.
16. [`executor_lifecycle/README.md`](executor_lifecycle/README.md) â€” rÃ ng buá»™c executor (má»ng).
17. [`config/README.md`](config/README.md) â€” tá»‡p `.env` / JSON máº«u.
18. [`tools/README.md`](tools/README.md) â€” dÃ²ng lá»‡nh trong gÃ³i `runner/tools`.
19. [`logs/README.md`](logs/README.md) â€” thÆ° má»¥c nháº­t kÃ½ máº·c Ä‘á»‹nh trÃªn nÃºt.

**Cáº¥u hÃ¬nh máº«u (khÃ´ng secret):** [`config/live_backend.env.example`](config/live_backend.env.example).

**Tiáº¿n trÃ¬nh giá»¯ cá»•ng / Ä‘iá»u phá»‘i sá»‘ng:** tá»‡p `watchdog.py` trong thÆ° má»¥c `runner/` (tham sá»‘ `--help` / `MODE` trong mÃ£ nguá»“n â€” dÃ¹ng khi cáº¥u hÃ¬nh NSSM hoáº·c dá»‹ch vá»¥ Windows).

**Script váº­n hÃ nh repo (ngoÃ i `runner/tools`):** thÆ° má»¥c [`../tools/README.md`](../tools/README.md) á»Ÿ gá»‘c repo (kiá»ƒm tra Ä‘áº§u vÃ o, `log_query`, Ä‘á»“ng bá»™ biáº¿n mÃ´i trÆ°á»ng, â€¦).
