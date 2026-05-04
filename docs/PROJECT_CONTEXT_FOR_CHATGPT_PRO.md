# Project Context For ChatGPT Pro Review

Date prepared: 2026-05-04, Asia/Bangkok

Purpose: send this file to ChatGPT Pro or another senior reviewer to evaluate readiness for go-live.

Important safety note: this document intentionally does not include real passwords, API keys, account passwords, or `.env` contents. If a reviewer needs secrets, provide them through a secure channel, not in chat.

## One-Line Summary

This project is a Windows MT5 runner cluster for running GsAlgo trading bots from a Linux/backend control plane, with warm MT5 slots, command ingestion, runtime worker supervision, DCA hot config update support, and recovery/watchdog layers. The main go-live blockers are Linux/backend duplicate-deployment contract enforcement and a backend state API 502 affecting bot-state/candle persistence.

## Repositories And Branches

### Windows Runner Repo

- Local path: `C:\hatang`
- GitHub remote: `https://github.com/chaungoctruong/hethongwindownsmt5.git`
- Branch: `main`
- Recent commits:
  - `a078a54 Restore cluster watchdog entrypoint`
  - `16a20bc Add hot config updates and runner smoothing`
  - `8556a3f Sync local cleanup state`
  - `e212e28 Harden runner stop recovery flow`
  - `6ef4021 Add engineer slot and template manifests`
- Current git status at review time: clean, tracking `origin/main`.

### GsAlgo Bot Repo

- Local path: `C:\hatang\bot-trading\GsAlgo`
- GitHub remote: `https://github.com/chaungoctruong/GSalgo`
- Branch: `main`
- Recent commits:
  - `a94ae65 Add backend state bridge and runtime config reload`
  - `de16b7a feat: support configurable gsalgo risk parameters`
  - `96d2f16 Remove daily and consecutive loss gates`
- Current git status at review time: clean.

## High-Level Architecture

Windows side:

- `runner/watchdog.py`
  - NSSM service entrypoint for the cluster.
  - Keeps main runner components alive.
  - Restarts child components when they exit or fail health checks.

- `runner/services/node_control.py`
  - Main Windows runner control service.
  - Local API port: `8811`.
  - Bridge port: `18811`.

- `runner/services/runner_manager.py`
  - Dispatches runner commands to slot manager.
  - Supports `START_BOT`, `STOP_BOT`, `UPDATE_BOT_CONFIG`, order commands, and `SYNC_STATE`.
  - Runs reconcile loop for pending starts, MT5 liveness, recovery, and slot rebuilds.

- `runner/slot_manager/manager.py`
  - Owns slot lifecycle.
  - Allocates slots, starts/stops bots, updates bot config, handles recovery/rebuild.

- `runner/runtime_launcher/launcher.py`
  - Builds runtime payloads/configs.
  - Spawns worker bootstrap.
  - Implements runtime config hot update for DCA.

- `runner/app/worker/bootstrap.py` and `runner/app/worker/bot_runner/*`
  - Worker process for an active account/deployment.
  - Handles MT5 init, runtime lifecycle, detach, heartbeat, snapshot, strategy wrapper.

- `engineer/gsalgo_mt5_bot/src/app/runner_impl.py`
  - Thin wrapper that launches the real GsAlgo bot from `bot-trading/GsAlgo`.
  - Tracks external process tree and updates active job with:
    - `runtime_worker_pid`
    - `external_bot_pid`
    - `external_bot_primary_pid`
    - `external_bot_child_pids`

- `runner/app/storage/*`
  - Runtime state, active jobs, slot registry, control plane command records, bot runtime config/logs.

Linux/backend side:

- Not present in this Windows workspace.
- Previously inspected by a Linux agent in another workspace.
- It owns Mini App API, deployment management, config update flow, command creation, and event ingest.
- Relevant reported paths from Linux side:
  - `frontend-v2/components/Bot/Mt5BotControlPanel.tsx`
  - `backend_ai/backend/app/schemas/control_plane.py`
  - `backend_ai/backend/app/orchestration/deployment_manager.py`
  - `backend_ai/backend/app/orchestration/deployment_config.py`
  - `backend_ai/backend/app/events/runner_event_ingest.py`

## Current Runtime State

As of this document:

- Windows service `SpiderRunnerCluster`: running.
- API `127.0.0.1:8811`: listening.
- Bridge `127.0.0.1:18811`: listening.
- Active job count: `1`.
- Active account/deployment:
  - account/profile: `143`
  - deployment: `129`
  - slot: `slot_02`
  - runtime state: `running`
  - bootstrap PID: `1104`
  - GsAlgo launcher PID: `6572`
  - GsAlgo primary child PID: `8088`
- MT5 recovery summary:
  - enabled: true
  - cooldown: 15 seconds
  - healthy slots: 1
  - degraded/broken/recovering/failed slots: 0
- Slot registry:
  - `slot_02` is bound to account `143`, deployment `129`.
  - `slot_01` is clean/warm after manual orphan cleanup.
  - Other slots are warm/IPC_READY.

Bot health:

- `deployment 129` reached `warmup_complete`.
- `deployment 129` emitted `strategy_loop_alive`.
- Logs show no duplicate active GsAlgo worker after cleanup.

## Recent Important Changes

### 1. DCA Hot Config Update Support On Windows

Windows now supports `UPDATE_BOT_CONFIG`.

Files involved:

- `runner/schemas/commands.py`
  - Added `CommandType.UPDATE_BOT_CONFIG`.

- `runner/services/runner_manager.py`
  - Dispatches `UPDATE_BOT_CONFIG` to slot manager.

- `runner/slot_manager/manager.py`
  - Handles `update_bot_config()`.
  - Emits `BOT_CONFIG_UPDATED`.

- `runner/runtime_launcher/launcher.py`
  - Applies DCA config without stopping worker/MT5.
  - Reads `payload.config.trading.dca_enabled`.

Expected command contract:

```json
{
  "command_type": "UPDATE_BOT_CONFIG",
  "deployment_id": "<current_deployment_id>",
  "account": {
    "account_id": "<account_id>"
  },
  "payload": {
    "config_contract_version": 1,
    "config": {
      "trading": {
        "dca_enabled": true
      }
    }
  }
}
```

`dca_enabled` can be `true` or `false`.

### 2. GsAlgo Runtime Config Reload

In `C:\hatang\bot-trading\GsAlgo\bot.py`:

- Bot watches runtime config modification time.
- Reloads DCA-only config while running.
- Updates `position_manager.max_bot_positions`.
- Avoids restart for DCA toggle.

### 3. Metrics/Monitoring Improvements

- `runner/command_channel/listener_api.py`
  - Metrics cache.

- `runner/monitoring/runner_metrics.py`
  - Faster/cached event retry metrics.

- `engineer/gsalgo_mt5_bot/src/app/runner_impl.py`
  - External GsAlgo process tree tracking.

### 4. Watchdog Entrypoint Restored

`runner/watchdog.py` was restored because NSSM `SpiderRunnerCluster` depends on it.

## Validation Already Run

Windows runner:

```powershell
C:\hatang\.runtime\Python312\python.exe -m compileall C:\hatang\runner C:\hatang\engineer\gsalgo_mt5_bot
```

Result: compile passed.

GsAlgo:

```powershell
C:\hatang\bot-trading\.venv\Scripts\python.exe -m compileall C:\hatang\bot-trading\GsAlgo
```

Result: compile passed.

GsAlgo unit tests:

- 86 tests passed.

Local DCA hot update smoke:

- Local `UPDATE_BOT_CONFIG` accepted.
- Existing GsAlgo PIDs stayed unchanged during hot update.

Runtime validation:

- Service running.
- One active deployment after cleanup.
- `warmup_complete` and `strategy_loop_alive` seen for current deployment.

## Incident: Orphan Worker / Duplicate Deployment

### What Happened

There was an application-level orphan, not just OS-level orphaning.

Old runtime:

- account `143`
- deployment `127`
- slot `slot_01`
- bootstrap PID `1104`
- GsAlgo launcher PID `9660`
- GsAlgo child PID `2884`

New runtime later started:

- account `143`
- deployment `128`
- slot `slot_02`
- bootstrap PID `13236`
- GsAlgo launcher PID `7432`
- GsAlgo child PID `9952`

Both old and new deployments were running for the same account for several minutes.

### Evidence

Logs showed:

- `deployment 128` started on `slot_02`.
- `deployment 127` continued emitting snapshots and `strategy_loop_alive` from `slot_01`.

### Cleanup Performed

Manual cleanup was done without code edits:

- Killed only old deployment `127` PID tree by exact command line/config path.
- Cleared stale `slot_01` binding/worker/sticky state.
- Preserved warm terminal and resident worker.
- Confirmed live deployment remained running.

### Root Cause Hypothesis

Windows active job storage is keyed by account:

```text
runner/app/storage/active_jobs/143.json
```

When deployment `128` started, it overwrote the active job file for account `143`. Deployment `127` kept running but lost its tracking handle. Existing liveness checks could see an active job file for account `143`, but did not reliably prove that the active job matched the old slot/deployment.

This created a blind spot:

- old slot still had stale binding
- old process tree still running
- active job file now pointed to new deployment
- cleanup/recovery logic could miss the old runtime

## Current Known Go-Live Blockers

### Blocker 1: Linux/Backend Must Enforce One Active Deployment Per Account

Before go-live, Linux/backend should prevent this:

- account `143`, deployment `127` still running
- backend starts account `143`, deployment `128`
- both run at once

Required backend behavior:

- For `gsalgo_mt5_bot`, each account must have only one active deployment.
- Before sending `START_BOT` for a new deployment, backend must:
  - find any old running deployment for the same account
  - send `STOP_BOT` for the old deployment
  - wait for `BOT_STOPPED` or a clear terminal acknowledged state
  - only then send `START_BOT` for the new deployment
- Backend must not rely only on `account_id`; it must match `deployment_id` and runner/slot state.

### Blocker 2: DCA Toggle Must Use `UPDATE_BOT_CONFIG`

Current desired contract:

- Toggle DCA while bot is running should not create a new deployment.
- Toggle DCA should not stop/start the worker.
- Backend should enqueue `UPDATE_BOT_CONFIG`.
- Fallback to STOP/START only if Windows returns unsupported/timeout.

Required smoke test:

- Start GsAlgo.
- Toggle DCA.
- Confirm no new deployment is created.
- Confirm no `STOP_BOT` or `START_BOT` is sent.
- Confirm Windows receives `UPDATE_BOT_CONFIG`.
- Confirm PIDs stay unchanged.
- Confirm runtime config has updated `dca.enabled`.

### Blocker 3: Backend State API Is Returning 502

Current GsAlgo logs show many warnings:

```text
backend_state_store_candle_skipped
reason=backend_state_http_502
```

The root app URL returns HTTP 200, but the bot-state/candle API path is returning `502 Bad Gateway` from nginx.

Impact:

- Bot can still run strategy loop.
- But candle/state persistence to backend is failing.
- Dashboard/audit/recovery/history may be incomplete.
- This should be fixed before go-live unless state persistence is explicitly optional.

Relevant GsAlgo files:

- `bot-trading/GsAlgo/backend_state_store.py`
- `bot-trading/GsAlgo/state_store_factory.py`
- Runtime config field:
  - `state.backend_url`
  - `state.api_prefix`
  - `state.api_key_env`
  - `state.auth_bearer_enabled`

Current configured API prefix:

```text
/api/v2/runner/bot-state/gsalgo
```

### Blocker 4: Recovery Must Be Tested Under Real Failure

Windows has several recovery layers:

- `runner/watchdog.py`
  - restarts main control components.

- `runner/services/runner_manager.py`
  - reconcile loop calls `recover_mt5_failures()`.

- `runner/monitoring/mt5_liveness.py`
  - detects:
    - `worker_process_missing`
    - `mt5_terminal_not_running`
    - `active_job_missing_for_target`
    - identity mismatch

- `runner/services/mt5_recovery_coordinator.py`
  - can restart from active job.

But recovery depends strongly on a correct active job. If `active_jobs/{account}.json` is overwritten or missing, recovery may not restart the intended deployment.

Required test:

- In a non-production test run, kill only the worker process or GsAlgo child process.
- Confirm Windows marks liveness degraded/broken.
- Confirm recovery restarts the bot.
- Confirm no duplicate deployment is created.
- Confirm the recovered active job still matches account/deployment/slot.

### Blocker 5: Secret Handling / Runtime Passwords

Runtime configs can contain MT5 credentials at rest in local storage.

Do not include these values in chat or docs.

Before go-live:

- Ensure runtime storage paths are not committed.
- Ensure `.env`, runtime secrets, and bot runtime config files remain ignored.
- Ensure server disk access is restricted.
- Consider encrypting/sealing runtime password files if this VPS is shared or exposed.

## Files Worth Reviewing

Windows runner:

- `runner/schemas/commands.py`
- `runner/services/runner_manager.py`
- `runner/slot_manager/manager.py`
- `runner/runtime_launcher/launcher.py`
- `runner/app/orchestrator/job_watcher.py`
- `runner/app/orchestrator/recovery.py`
- `runner/monitoring/mt5_liveness.py`
- `runner/services/mt5_recovery_coordinator.py`
- `runner/watchdog.py`
- `runner/app/worker/bot_runner/active_job_owner.py`
- `runner/app/worker/bot_runner/run_main.py`
- `engineer/gsalgo_mt5_bot/src/app/runner_impl.py`

GsAlgo:

- `bot-trading/GsAlgo/bot.py`
- `bot-trading/GsAlgo/backend_state_store.py`
- `bot-trading/GsAlgo/state_store_factory.py`
- `bot-trading/GsAlgo/app_config.py`

Linux/backend areas to inspect:

- deployment config update route
- DCA toggle handler
- deployment manager start/stop flow
- runner command payload builder
- event ingest for `BOT_STOPPED`, `BOT_STARTED`, `BOT_CONFIG_UPDATED`
- active deployment lookup by account and deployment

## Proposed Go-Live Checklist

1. Backend/Linux:
   - Implement one-active-deployment-per-account guard.
   - Implement DCA hot update contract.
   - Add tests for duplicate account deployment prevention.
   - Add tests for DCA toggle no restart.

2. Windows:
   - Confirm `UPDATE_BOT_CONFIG` smoke test after Linux change.
   - Confirm no duplicate process tree after new deployments.
   - Confirm recovery works after deliberate worker kill in test.

3. Backend State:
   - Fix 502 on `/api/v2/runner/bot-state/gsalgo`.
   - Confirm `store_candle` succeeds from Windows.
   - Confirm auth header/env is correct.
   - Confirm no repeated `backend_state_store_candle_skipped`.

4. Operational:
   - Confirm `SpiderRunnerCluster` service auto-starts after reboot.
   - Confirm `runner/watchdog.py` is the NSSM entrypoint.
   - Confirm only one active job for each account.
   - Confirm logs are rotating or bounded enough for VPS disk.
   - Confirm alerting/monitoring catches:
     - worker missing
     - MT5 terminal down
     - backend state 502
     - duplicate active deployment attempt

5. Security:
   - Do not send `.env` or runtime config with password to ChatGPT.
   - Keep runtime credentials out of git.
   - Verify `.gitignore` covers runtime/storage/logs/secrets.

## Questions For ChatGPT Pro / Reviewer

Please evaluate this architecture and answer:

1. Is the proposed one-active-deployment-per-account contract sufficient to prevent duplicate workers?

2. Should Windows active jobs remain keyed by `account_id`, or should they be keyed by `deployment_id` or `(account_id, deployment_id)`?

3. Is `UPDATE_BOT_CONFIG` the right contract for DCA hot reload, or should it be generalized for more config fields?

4. What exact backend state API failure modes should block go-live?

5. Is the current recovery design safe if a worker dies but the MT5 terminal is still alive?

6. What additional tests should be required before trading live funds?

7. Should STOP/DETACH signals be keyed by deployment/runtime owner token instead of only profile/account id?

8. What logs/metrics should become hard alerts?

9. Are there security risks in local runtime password storage that must be fixed before go-live?

10. What should be the minimal go-live runbook for start, stop, DCA toggle, orphan cleanup, and rollback?

## Suggested Reviewer Output Format

Please respond with:

- Go-live verdict: ready / not ready / ready with conditions.
- Blockers ranked by severity.
- Recommended code changes by repository.
- Recommended tests with exact pass criteria.
- Operational runbook.
- Any security concerns.
