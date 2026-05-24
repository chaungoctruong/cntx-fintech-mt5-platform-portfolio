# `tools/` â€” Script váº­n hÃ nh (gá»‘c repo)

ÄÃ¢y **khÃ´ng** pháº£i package [`runner/tools/`](../runner/tools/README.md) (CLI nhá» in version). ThÆ° má»¥c nÃ y chá»©a script **PowerShell / Python** dÃ¹ng khi triá»ƒn khai, kiá»ƒm tra node, Ä‘á»“ng bá»™ mÃ´i trÆ°á»ng vÃ  Ä‘á»c log.

ChÃ­nh sÃ¡ch lá»‡nh/Redis cá»§a há»‡ thá»‘ng: [`../AGENTS.md`](../AGENTS.md). Tá»•ng quan sáº£n pháº©m & runbook: [`../README.md`](../README.md) Â· [`../docs/DOCS_INDEX.md`](../docs/DOCS_INDEX.md).

## Báº£ng script hiá»‡n cÃ³

| File | Má»¥c Ä‘Ã­ch (tÃ³m táº¯t) |
|------|---------------------|
| `preflight_windows_runner.ps1` | Kiá»ƒm tra Ä‘iá»u kiá»‡n trÆ°á»›c khi cháº¡y runner trÃªn Windows. |
| `collect_mt5_debug_logs.ps1` | Thu tháº­p log MT5 phá»¥c vá»¥ debug. |
| `clear_runtime_logs_for_new_run.ps1` | Dá»n log runtime trÆ°á»›c phiÃªn cháº¡y má»›i. |
| `log_query.py` | Truy váº¥n / lá»c log (CLI). |
| `mt5_slot_lifecycle_probe.ps1` | ThÄƒm dÃ² vÃ²ng Ä‘á»i slot MT5. |
| `request_runner_code_reload.ps1` | Ghi marker reload để watchdog restart nhẹ `node_control` và nạp code mới, không restart MT5 slot terminals. |
| `deploy_ea_bridge_to_slots.ps1` | Compile EA bridge trong `labs` vÃ  deploy chá»‰ `.ex5` xuá»‘ng slot production. |
| `setup_redis_host_178.ps1` | Thiáº¿t láº­p Redis trÃªn host (mÃ´i trÆ°á»ng 178). |
| `ssh_tunnel_178.py` | Tunnel SSH (mÃ´i trÆ°á»ng 178). |
| `sync_host_178_env.ps1` | Äá»“ng bá»™ biáº¿n mÃ´i trÆ°á»ng host 178. |
| `sync_mt5_template_to_slots.ps1` | Äá»“ng bá»™ template MT5 xuá»‘ng cÃ¡c slot. |

Chi tiáº¿t tham sá»‘: má»Ÿ tá»«ng file hoáº·c cháº¡y `-Help` / `--help` náº¿u script há»— trá»£.

## LiÃªn káº¿t
- [`../runner/README.md`](../runner/README.md) â€” má»¥c lá»¥c tÃ i liá»‡u `runner/`.
