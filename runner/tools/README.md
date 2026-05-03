# Runner Tools

This directory holds operator tooling and QA helpers that are not part of the
Windows runner runtime surface.

Rules:

- `runner/services`, `runner/runtime_launcher`, `runner/slot_manager`, `runner/control_plane`,
  and `runner/app/worker` are product/runtime code.
- `runner/tools` is for operator tooling, provisioning helpers, validation harnesses,
  and a small number of mutating/manual maintenance scripts.
- Keep wrappers in `runner/app/` only when backward compatibility is needed for existing
  operator habits.

Current manual tools:

- `bootstrap_node.py`: one-command new-runner bootstrap; loads env/.env, validates runner id/templates/backend/Redis, checks backend TCP + Redis PING + runner queues, optionally posts `/api/v2/runner/register`, then reads `/api/v2/system/runner-readiness/{runner_id}` and writes a scrubbed artifact under `runner/logs/`
- `register_runner.py`: one-shot inventory registration helper
- `seed_slots.py`: bulk slot directory seeding helper
- `stress_watch.py`: read-only stress watch snapshot logger
- `verification_probe.py`: one-shot verification probe harness
- `verification_stress.py`: parallel verification stress harness
- `mt5_attach_probe.py`: bounded path + `portable=True` MT5 attach probe for an already-live slot terminal; must be run from the interactive MT5 session
- `mt5_runtime_health.py`: read-only MT5 runtime health snapshot and optional sequential attach stress harness; without `--probe` it is safe from Session 0 because it only reads slot registry, terminal process/session ownership, config summaries, and MT5 logs with passwords masked; use `--probe` only from the interactive MT5 session
- `certify_runtime_slot.ps1`: bounded single-slot IPC_READY certification harness; loads demo MT5 credentials from DPAPI, calls the resident-worker certification path, never takes a password on the command line, and only accepts `ipc_ready=true` when the worker returns credential-first PASS evidence
- `runner_metrics_report.py`: read-only node observability snapshot writer; writes `runner/logs/runner_metrics.json` from warm-pool reports, slot registry, local job stores, event retry state, and verification lifecycle files without reading credential bundles or emitting secrets
- `bot_catalog_report.py`: read-only bot-trading catalog scanner; prints the bot names and metadata included in runner registration and heartbeat payloads for Linux/Mini App projection
- `launch_runtime_health_probe_session.py`: best-effort one-slot Session 2 launcher for `mt5_runtime_health --probe`; tries WTS first and can use one-off schtasks fallback, then deletes the temporary task
- `run_session2_operator_bridge.ps1`: starts an allowlisted Session 2 bridge without standby credentials and waits for request files
- `session2_operator_bridge.py`: Session 2 allowlisted worker for `status`, `attach_probe`, `runtime_health_probe`, and `stop_bridge`
- `session2_operator_request.py`: Session 0-safe client that writes allowlisted request files for the Session 2 bridge
- `sandbox_recovery_flow.py`: sandbox MT5 recovery validation harness
- `04_CAP_NHAT_CODE_KHONG_RESTART.bat`: manual code-only update helper

Mutating/manual-maintenance tools:

- `04_CAP_NHAT_CODE_KHONG_RESTART.bat`: pulls code on disk without restarting services
- `seed_slots.py`: creates or re-seeds slot directory trees
- `verification_probe.py`: can kill the runner-owned slot terminal on timeout when asked
- `sandbox_recovery_flow.py`: can kill the runner-owned slot terminal during recovery validation

MT5 runtime stabilization gates:

- New Windows runner bootstrap without starting services or bots:
  `python -m runner.tools.bootstrap_node --runner-id runner-win-02 --runner-profile normal --expected-bot XAU-60 --slots 10 --backend-url https://<linux-backend> --templates-root C:\hatang\engineer\templates\exness --register --self-check --pretty`
  Prefer `BACKEND_API_KEY` and `REDIS_URL`/`BOT_COMMAND_QUEUE_REDIS_URL` from local env or `.env`; if a Redis URL is printed or written to the artifact, credentials are redacted.
- Snapshot without touching terminals:
  `python -m runner.tools.mt5_runtime_health --all-slots --out .\runner\logs\mt5_runtime_health_report_no_probe.json`
- Runner observability snapshot without touching terminals:
  `python -m runner.tools.runner_metrics_report --pretty`
- Single-slot attach probe, interactive Session 2 only:
  `python -m runner.tools.mt5_runtime_health --slot-id slot-03 --probe --timeout-sec 15 --single-call-timeout-ms 5000`
- Single-slot runtime certification harness, interactive Session 2 recommended:
  `powershell -ExecutionPolicy Bypass -File .\runner\tools\certify_runtime_slot.ps1 -SlotId slot_01`
- Optional second bounded mode after user approval:
  `powershell -ExecutionPolicy Bypass -File .\runner\tools\certify_runtime_slot.ps1 -SlotId slot_01 -IncludeSlotConfigMode`
- If the operator shell is Session 0, launch exactly one Session 2 probe:
  `python -m runner.tools.launch_runtime_health_probe_session --slot-id slot-03 --timeout-sec 15 --single-call-timeout-ms 5000 --use-schtasks-fallback`
- Repeated attach stress, interactive Session 2 only and only after one probe passes:
  `python -m runner.tools.mt5_runtime_health --all-slots --probe --rounds 10 --timeout-sec 15 --single-call-timeout-ms 5000`
- Keep `logs\warm_guard.pause` present until attach probes pass. Do not run START_BOT or Linux verification canaries while this gate is failing.

One-off IPC lab scripts used during the build/package investigation were removed after
cleanup. Use a separate lab root such as `C:\mt5_ipc_lab` for future known-good MT5
package experiments, then promote only a proven terminal package into production.

One-off account credential matrix tools from the verification investigation are archived under
`archive/debug_tools_20260425/runner/tools/`.

Archived root compatibility wrappers and old split-stack break-glass flows live under
`archive/legacy_runner_20260425/`. Neither is the preferred product startup surface for
new installs.
