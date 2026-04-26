# MT5 Account Verification Runbook

Scope: Windows runner account verification for Spider AI MT5 slots.

This document records the root cause and operating model for the Exness verification timeout issue fixed on 2026-04-26. Use it before changing `runner/control_plane/verification.py`, `runner/app/interactive_verification_worker.py`, slot template bootstrap, or Linux verification callback contracts.

## Product Contract

- Linux remains the control plane.
- Windows remains the execution plane.
- Verification must follow the product path: Linux API -> Redis `mt5:runner:{runner_id}:verification` -> Windows runner -> Session 2 interactive worker -> Linux callback.
- Plaintext MT5 credentials must not be logged, committed, or placed in Redis command queues.
- START_BOT must stay disabled until Linux marks the account connected or verification state `VERIFIED`.

## Current Windows Verification Path

The default Windows path is terminal-log verification, not Python MT5 IPC:

1. Linux enqueues a verification job and Windows consumes it.
2. Windows fetches the secure account bundle from Linux.
3. `AccountVerifier` prepares the selected slot with `prepare_terminal_log_verification_slot()`.
4. The runner writes MT5 `config/common` for that slot without printing the password.
5. The runner launches `terminal64.exe` in the interactive session with `/portable`, `/config`, `/nobanner`, and no CLI password argument.
6. The runner watches `engineer/slots/slot_XX/logs/YYYYMMDD.log` from the captured offset.
7. `'<login>': authorized on <server>` means verified.
8. `authorization failed`, `Invalid account`, or equivalent login failure means wrong credential/server.
9. If no login result appears before the terminal-log timeout, the result is retryable/transient from the product point of view, not proof of bad credentials.

The Python `mt5.initialize()` verification path is intentionally retained behind `RUNNER_VERIFICATION_LOG_FAST_PATH_ENABLED=0` as a compatibility and diagnostic fallback. It is not the normal product path because Python MT5 IPC can hang even when the visible terminal logs in manually within a few seconds.

## Root Cause From 2026-04-26

User symptom:

- Mini App showed the public timeout message: `MT5 did not respond to verification; please retry later.`
- Several jobs failed with `terminal_log_verification_timeout` or older `verification_subprocess_timeout`.

Actual root cause:

- MT5 did authorize the account, but the runner sometimes classified the job as timeout before reading the newest terminal log line at the deadline.
- First Exness launches can also spend extra seconds in LiveUpdate/restart before authorization appears, so the old shorter wait window was too tight for the real terminal lifecycle.

Evidence:

- Verification job `84`, `account_id=33`, `slot-01` timed out around `2026-04-26 18:08:10 +07`.
- The slot terminal log then showed the same login authorized on `Exness-MT5Trial7` around `2026-04-26 18:08:13 +07`.
- Local production-equivalent probe report `runner/logs/local_backend_bundle_33_probe_20260426_181830.json` later verified the same account through `terminal_log` in `4265 ms`.

Fix applied:

- `_wait_for_terminal_login_log()` now reads the terminal log one final time at the deadline before returning timeout.
- Terminal log reads use Windows shared-read semantics so polling can read while MT5 owns the log handle.
- The default terminal-log wait is `20s`; the subprocess guard floor is `terminal_log_timeout + 6s`.
- The default path avoids `mt5.initialize()` and validates from terminal log authorization. Do not fallback to Python MT5 IPC by default after log timeout; IPC can hang even when the visible terminal has already logged in.

## Expected Timing

- Warm Exness terminal with healthy template: usually 3-10 seconds.
- First launch after template rebuild or Exness LiveUpdate: may approach 20 seconds.
- More than 20 seconds should be treated as slot/template/terminal health investigation, not immediately as bad credentials.

## Failure Classification

| Evidence | Classification | User-facing meaning |
|---|---|---|
| Terminal log contains `authorized on <server>` for requested login | verified | Account can be connected |
| Terminal log contains `authorization failed`, `Invalid account`, or direct login failure for requested login | credential/server failure | Ask user to check login, password, and server |
| No auth or auth-fail line, terminal did not launch, or terminal log stayed silent | slot/template/terminal issue | Tell user MT5 is slow/unavailable, allow retry |
| Auth line appears after Windows callback timeout | timeout policy/parser issue | Do not blame credential; adjust wait/parser or inspect slot health |

## Debug Checklist

Run these from `C:\hethongspider\spider-windows`.

Find recent verification records:

```powershell
Get-ChildItem runner\app\storage\control_plane\verifications -Filter *.json |
  Sort-Object {[int]$_.BaseName} -Descending |
  Select-Object -First 5
```

Read only scrubbed fields from the relevant job:

- `job_id`
- `account_id`
- `slot_id`
- `status`
- `last_error`
- `response.reason`
- `response.phase`
- `response.verification_method`
- `response.terminal_log_elapsed_ms`
- timestamps

Check terminal log around the job time:

```powershell
Select-String -Path engineer\slots\slot_01\logs\$(Get-Date -Format yyyyMMdd).log `
  -Pattern "authorized on|authorization failed|Invalid account|LiveUpdate"
```

Check runner health:

```powershell
python -m runner.app.warm_pool_report --slots 10
python -m runner.tools.runner_metrics_report
```

Safe config inspection rule:

- It is acceptable to confirm that a password field exists.
- Do not print, copy, commit, or paste the password value.

## Do Not Do

- Do not use a manual MT5 UI screenshot as source of truth.
- Do not call the password-bearing MT5 command line; process arguments can leak.
- Do not clear Redis or PostgreSQL to fix a Windows terminal-log timeout.
- Do not mark a timeout as wrong password unless the terminal log proves auth failure.
- Do not delete the Python MT5 IPC fallback while tests still cover it; it is the rollback/diagnostic path for `RUNNER_VERIFICATION_LOG_FAST_PATH_ENABLED=0`.

## Code Map

- `runner/control_plane/verification.py`: `AccountVerifier`, terminal-log parser, timeout classification.
- `runner/app/worker/mt5_surgeon.py`: slot preparation for terminal-log verification.
- `runner/app/shared/config.py`: terminal-log and subprocess timeout defaults.
- `runner/app/interactive_verification_worker.py`: Session 2 worker wrapper.
- `runner/app/interactive_verification_handoff.py`: request/response file handoff.
- `tests/test_control_plane_integration.py`: parser, timeout, fallback, and callback regression tests.
