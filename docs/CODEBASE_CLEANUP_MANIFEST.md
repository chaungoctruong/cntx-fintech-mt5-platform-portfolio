# Codebase Cleanup Manifest

Snapshot date: 2026-04-25
Workspace: `C:\hethongspider`
Scope of this manifest: **Windows runner repository** (`spider-windows/`).

The Linux control-plane portion of the cleanup plan (commit 2 + the Linux
parts of commit 3 and commit 4) is documented at the bottom of this file
under "Pending for Linux owner". It cannot be applied from this Windows
workspace because the Linux repos (`backend_ai/`, `frontend-v2/`, `hubbot/`,
`ops/`, `legacy/API-ic/`, `backend-ctrader/`, `bot-trading/...` other than
the locally-staged `bot-trading/XAU-60/` snapshot) are not present here.

## Cleanup Commits Applied (Windows)

| Commit | Subject | Files touched |
|---|---|---|
| `f5e6668` | `chore(cleanup-1): archive 168 stale runner/logs evidence + drop top-level .bak` | 2 tracked (`.gitignore`, `archive/runner_logs_evidence_20260425/README.md`); 168 evidence files moved on disk; 1 .bak deleted |
| (skipped) | COMMIT 2 — backend_ai dead-code delete | not applicable on this workspace; spec preserved below |
| `2bfafd9` | `chore(cleanup-3): archive dead telegram + node_watchdog modules` | 7 tracked (4 renames + 1 delete + 2 docs) |
| `2a4c091` | `chore(cleanup-4): drop 6 runner/app shims; merge slot_discovery into engine_loader` | 4 tracked (1 modified, 1 deleted, 2 added/modified) |

Validation per commit:

- compileall: `python -m compileall -q runner` — pass after each commit.
- targeted tests after commit 1: 99 / 99 pass.
- targeted tests after commit 3: 114 / 114 pass.
- full discovery after commit 4: **245 / 245 pass**, identical to baseline.
- No runtime restart, no DB/Redis touch, no MT5 templates / slot data
  touched at any commit.

## Files removed from the runtime tree

| File | Disposition | Replaced by |
|---|---|---|
| `runner/utils/__init__.py` | deleted (empty package after telegram removal) | n/a |
| `runner/app/slot_discovery.py` | deleted; logic merged | `runner/app/engine_loader.get_base_dir()` |
| `runner/app/register_runner.py` | deleted (re-export shim) | `python -m runner.tools.register_runner` |
| `runner/app/seed_slots.py` | deleted (re-export shim) | `python -m runner.tools.seed_slots` |
| `runner/app/stress_watch.py` | deleted (re-export shim) | `python -m runner.tools.stress_watch` |
| `runner/app/sandbox_recovery_flow.py` | deleted (re-export shim) | `python -m runner.tools.sandbox_recovery_flow` |
| `runner/app/verification_probe.py` | deleted (re-export shim) | `python -m runner.tools.verification_probe` |
| `runner/app/verification_stress.py` | deleted (re-export shim) | `python -m runner.tools.verification_stress` |
| `logs/warm_guard_live.20260424_113959.bak` | deleted (stale launch backup) | n/a |

The 6 shim deletions are pre-existing untracked files; they show up in the
working tree only, not in any HEAD diff. Commit 4 records them by tightening
`tests/test_tooling_surface.py` so the absence is now a regression check.

## Files archived (kept on disk, off the runtime tree)

| Archive bucket | Contents | Trackable? |
|---|---|---|
| `archive/runner_logs_evidence_20260425/runner/logs/` | 168 stale probe/reconcile/canary evidence files (~1.53 MB) moved out of `runner/logs/` | Bucket gitignored (`archive/runner_logs_evidence_*/*`); only `README.md` is tracked |
| `archive/dead_telegram_20260425/runner/utils/telegram_alert.py` | unused TelegramReporter class (only callers were already-archived debug tools) | tracked, history preserved via `git mv` |
| `archive/dead_telegram_20260425/runner/utils/telegram_report.py` | unused | tracked |
| `archive/dead_telegram_20260425/runner/utils/telegram_offset.txt` | unused offset state | tracked |
| `archive/dead_telegram_20260425/runner/app/orchestrator/node_watchdog.py` | standalone Telegram-alert daemon; never spawned by `runner/watchdog.py` | tracked |

Live runtime logs preserved in place by commit 1:

- `runner/logs/cluster_stdout.log`
- `runner/logs/runner_manager.log`
- `runner/logs/watchdog_cluster.log`
- `runner/logs/interactive_verification_worker.log`

Pre-existing archive buckets that were already established before this
cleanup pass (from a previous archival round, untouched here):

- `archive/debug_tools_20260425/runner/engineer_monitor.py`
- `archive/debug_tools_20260425/runner/tools/account_credential_matrix.py`
- `archive/debug_tools_20260425/runner/tools/launch_account_credential_matrix_session.py`
- `archive/legacy_runner_20260425/runner/01_BAT_CHINH_BAM_FILE_NAY.bat` and the
  rest of the `legacy_runner_20260425/` tree (split-stack break-glass wrappers)

## Files merged

| Source | Target | Reason |
|---|---|---|
| `runner/app/slot_discovery.py::get_base_dir` | `runner/app/engine_loader.py::get_base_dir` | `engine_loader` was the only in-repo caller; the rest of `slot_discovery` (notably `get_candidate_instances_dirs`) had zero callers |

`runner/app/engine_loader.py` also picked up the previously-uncommitted local
fixes (parameterised `_ENGINEER_FALLBACK`, removal of unused
`get_strategy_mapping()` and `RUNNER_AVAILABLE_BOTS_KEY`) inside the same
commit because those edits were strictly additive cleanup of the same file.

## Active Runtime Map (after cleanup)

The cluster mode entrypoint chain is:

```text
NSSM service
  -> python runner\watchdog.py --mode cluster
       -> python -m runner.services.node_control --runner-profile <profile> --api-port <port> --bridge-port <port>
            -> CommandListenerAPI            (runner/command_channel/listener_api.py)
            -> TCPMessageBridgeServer        (runner/command_channel/message_bridge.py)
            -> AccountCommandQueue           (runner/command_channel/local_queue.py)
            -> RunnerManager                 (runner/services/runner_manager.py)
                 -> SlotManager              (runner/slot_manager/manager.py)
                      -> SlotStateStore      (runner/slot_manager/state_store.py)
                      -> LocalRiskGuard      (runner/risk_guard/local_guard.py)
                      -> WorkerManagedMT5Adapter (runner/mt5_adapter/worker_managed.py)
                      -> RuntimeLauncher     (runner/runtime_launcher/launcher.py)
                           -> ProcessManager (runner/app/orchestrator/process_manager.py)
                           -> SnapshotStore  (runner/runtime_launcher/snapshot_store.py)
                           -> bot_runner package (runner/app/worker/bot_runner/*) [DO NOT MODIFY]
                 -> StateSyncService         (runner/state_sync/service.py)
                 -> HeartbeatAgent           (runner/monitoring/heartbeat.py)
                 -> MT5TerminalLivenessWatchdog (runner/monitoring/mt5_liveness.py)
                 -> MT5RecoveryCoordinator   (runner/services/mt5_recovery_coordinator.py)
            -> RunnerControlPlaneService     (runner/control_plane/service.py)
                 -> LinuxBackendClient       (runner/control_plane/client.py)
                 -> AccountVerifier          (runner/control_plane/verification.py)
                 -> FileBackedIdempotencyStore (runner/control_plane/idempotency.py)
            -> RunnerRegistrationAgent       (runner/control_plane/registration.py)
            -> SchemaRedisEventPublisher     (runner/event_publisher/publisher.py)
            -> BackendIntegratedEventPublisher (runner/control_plane/service.py)
```

Verification handoff is asynchronous via warm guard and the interactive
verification worker; see `runner/app/warm_slot_guard.py`,
`runner/app/interactive_verification_worker.py`,
`runner/app/interactive_verification_handoff.py`,
`runner/app/interactive_mt5_handoff.py`. **All four are runtime-critical and
must not be modified without an integrated regression review.**

Operator scheduled tasks running outside the cluster process:

- `runner/WARM_GUARD_15_SLOTS.ps1` (interactive Session 2 warm guard)
- `runner/LAUNCH_WARM_GUARD_15_SLOTS.ps1`
- `runner/OPEN_15_SLOTS_INTERACTIVE.ps1`
- `runner/WEEKLY_RECYCLE_15_SLOTS.ps1`
- `runner/REPORT_SESSION_SHARDS.ps1`
- `runner/START_SESSION_SHARD_STACK.ps1`
- `runner/support_install_*.ps1` (Task Scheduler installers)
- `runner/install_cluster_watchdog_nssm.ps1`
- `runner/START_CLUSTER_WATCHDOG.bat`

Active operator helpers under `runner/tools/`:

- `register_runner.py`, `seed_slots.py`, `stress_watch.py`,
  `sandbox_recovery_flow.py`, `verification_probe.py`,
  `verification_stress.py` (these are now the only path; runner/app shims
  are gone)
- `mt5_attach_probe.py`, `mt5_parking_seed.py`, `mt5_runtime_health.py`
- `launch_runtime_health_probe_session.py`, `launch_parking_seed_session.py`
- `session2_operator_bridge.py`, `session2_operator_request.py`,
  `run_session2_operator_bridge.ps1`
- `run_parking_seed_canary.ps1`, `run_mt5_runtime_soak.ps1`
- `04_CAP_NHAT_CODE_KHONG_RESTART.bat`

## Legacy Read-only Map (Windows)

These files are kept on disk for break-glass / forensic value but are NOT in
the cluster runtime path. Do not develop new code against them.

- `runner/app/gateway/redis_listener.py` — split-stack legacy mode, only
  spawned by `python runner\watchdog.py --mode all|gateway`.
- `runner/app/gateway/command_normalize.py` — only used by `redis_listener.py`.
- `runner/app/orchestrator/job_watcher.py` — split-stack legacy mode, only
  spawned by `--mode all|orchestrator`.
- `runner/app/orchestrator/recovery.py` — only used by `job_watcher.py`.
- `runner/watchdog.py` modes `all`, `gateway`, `orchestrator` — all preserved
  for backwards compatibility, but the production install
  (`install_cluster_watchdog_nssm.ps1`, `START_CLUSTER_WATCHDOG.bat`) only
  ever launches `--mode cluster`. The default value for `--mode` is `cluster`,
  pinned by `tests/test_startup_contracts.py::test_watchdog_defaults_to_cluster_mode`.
- `archive/legacy_runner_20260425/runner/legacy/*` — pre-existing legacy
  bundle (split-stack break-glass).
- `archive/legacy_runner_20260425/runner/01_BAT_CHINH_BAM_FILE_NAY.bat` and
  sibling 02/03/04 batch files.
- `archive/debug_tools_20260425/runner/engineer_monitor.py` and the matrix
  tooling beside it.
- `archive/dead_telegram_20260425/*` — added by commit 3 (this manifest's pass).
- `archive/runner_logs_evidence_20260425/*` — evidence snapshot from commit 1
  (gitignored bulk; only its `README.md` is tracked).

## Deploy / Runbook Map

Source-of-truth docs (mandatory reads when changing the runner):

- `AGENTS.md`
- `WINDOWS_RUNNER_CLUSTER_SPEC.md`
- `ARCHITECTURE_RUNNER.md`
- `ARCHITECTURE_FILE_MAP.md` (now updated to reflect cleanup commits 3 + 4)
- `docs/RUNNER_CONTROL_PLANE_SLOT_ARCHITECTURE.md`
- `docs/RUNNER_CLUSTER_SERVICE.md` — install / start / restart on the host
- `docs/RUNNER_LIVE_BRINGUP.md` — first-time live preflight checklist
- `docs/MT5_AUTO_RECOVERY_SANDBOX.md` — sandbox recovery validation
- `runner/SESSION_SHARDS_PRODUCT_SETUP.md` — operator runbook for session
  shard stack
- `runner/tools/README.md` — operator tooling surface contract
- `PRODUCT_HANDOFF_CLEANUP_TRACKER.md` — historical cleanup tracker (kept
  for context; this manifest is the bring-forward summary)

Standard install path on a fresh Windows host:

1. Install dependencies from `requirements.txt`.
2. Stage credentials in `.env` (never committed; pinned by `.gitignore`).
3. `cd C:\hethongspider\spider-windows`
4. `python runner\app\check_connectivity.py` — preflight against backend +
   Redis. Run with `--write-probe` only when ready to publish a probe event.
5. `runner\install_cluster_watchdog_nssm.ps1 -StartNow` — installs and
   starts the NSSM service that supervises `python runner\watchdog.py --mode cluster`.
6. `runner\support_install_warm_guard_task.ps1` and the sibling installers
   register Task Scheduler entries for the interactive Session 2 warm guard,
   prewarm, weekly recycle, and session-shard reports.
7. `runner\REPORT_SESSION_SHARDS.ps1` — confirm shard inventory after task
   install.

Operational evidence files (live, do not delete):

- `logs/warm_pool_report.json`
- `logs/warm_slot_guard_status.json`
- `logs/warm_slot_guard_history.jsonl`
- `logs/interactive_prewarm_report.json`
- `logs/mt5_session_policy.json`
- `logs/weekly_recycle_report.json`
- `runner/logs/cluster_stdout.log`
- `runner/logs/runner_manager.log`
- `runner/logs/watchdog_cluster.log`
- `runner/logs/interactive_verification_worker.log`

## Tests pinning the cleanup

| Test | What it pins |
|---|---|
| `tests/test_startup_contracts.py` | NSSM/cluster mode default + interactive prewarm/warm-guard task contract + legacy bats archived |
| `tests/test_tooling_surface.py` | (commit 4) shims removed; tools README + canonical tools surface; sandbox recovery doc points at `runner/tools/`, not `runner/app/` |
| `tests/test_cleanup_paths.py` | runtime/storage cleanup paths still sanitize correctly |
| `tests/test_warm_slot_guard.py` | warm guard verification queue contract |
| `tests/test_control_plane_integration.py` | verification subprocess timeout + callback contract |
| `tests/test_slot_manager.py` | sticky slot policy + state machine |
| `tests/test_interactive_verification_handoff.py` | verification handoff request/response roundtrip |

## Known Review-Required Items

These are not blockers for the cleanup commits but should be brought up for
product approval before any further reduction:

1. **`runner/app/gateway/`** and **`runner/app/orchestrator/job_watcher.py` +
   `recovery.py`** are LEGACY split-stack daemons. They are still preserved
   to support `python runner\watchdog.py --mode all|gateway|orchestrator`
   break-glass paths. Removing them would also require trimming
   `runner/watchdog.py` and the related test guardrails. Defer until product
   confirms split-stack is permanently retired.
2. **`runner/watchdog_native.cpp`** is a 20-line C++ scaffold for a future
   native watchdog. Production packaging is documented as pending in
   `ARCHITECTURE_RUNNER.md` ("Known Remaining Gaps"). Decide retain vs.
   archive after product confirms whether the native path is on the roadmap.
3. **`tests/` is largely untracked in git**. Only `tests/test_tooling_surface.py`
   is brought under tracking by commit 4 (because it pins the cleanup itself).
   The remaining 38 test modules continue to run from disk but are not
   protected against accidental deletion. Recommend a follow-up commit that
   `git add`s the entire `tests/` tree once a code owner confirms the test
   set as the regression baseline.
4. **`runner/app/check_connectivity.py`** carries a `try/except` fallback to
   support running `python runner\app\check_connectivity.py` directly from
   inside the `runner/app` folder. The fallback is harmless but the package
   import should be made the only path once the deploy runbook fully drops
   the legacy operator habit.
5. The `_verification_lock`-related defaults
   (`verification_subprocess_timeout_sec` = 10.0) are inlined at three
   call-sites (`shared/config.py`, `control_plane/verification.py`,
   `app/warm_slot_guard.py`) using
   `max(1.0, float(getattr(env, "verification_subprocess_timeout_sec", 10.0) or 10.0))`.
   This is intentional defensive code today but is a centralisation
   candidate post-P0 to avoid drift.
6. **`PRODUCT_HANDOFF_CLEANUP_TRACKER.md`** has not been updated to reference
   the cleanup commits in this pass. It remains valid as historical context;
   this manifest supersedes it for active runtime mapping.

## Pending for Linux owner (NOT applied here)

The following items from the original 4-commit plan touch `backend_ai/`,
`frontend-v2/`, `hubbot/`, `ops/`, and other Linux-side repos that do not
exist on the Windows host (`C:\hethongspider`). They must be applied by the
Linux owner using the same per-commit discipline.

### COMMIT 1 (Linux portion)

- `frontend-v2/tsconfig.typecheck.tsbuildinfo` — delete.
- `ops/artifacts/verification/login_latency_measurement_*.json` — archive.
- nginx / hubbot backup artifacts — archive per ops policy.
- Rotated logs — clean per the ops cleanup policy.

### COMMIT 2 (Linux only)

Owner: Linux. Delete after backend tests pass:

- `backend_ai/backend/app/services/miniapp_service.py`
- `backend_ai/backend/app/services/miniapp/runner_prepare.py`
- `backend_ai/backend/app/services/miniapp/miniapp_telemetry.py`
- `backend_ai/backend/app/services/miniapp/miniapp_bots.py`
- `backend_ai/backend/app/services/miniapp/__init__.py`
- `backend_ai/backend/app/services/runtime_status_hint.py`
- `backend_ai/backend/app/core/websocket_manager.py`
- Drop the `WebSocket`, `WebSocketDisconnect`, `ws_manager` dead imports in
  `backend_ai/backend/app/main.py`.

Do not touch in this commit:

- active `app/api/v2/*`, `control_plane_service.py`,
  `control_plane_repository.py`, `orchestration/*`, `events/*`,
  `monitoring/*`, `runner/*`, `schemas/control_plane.py`, `init_pg_schema.py`,
  regression tests.

### COMMIT 3 (Linux portion)

Add a `LEGACY_READONLY` README marker (with the wording supplied by the
plan) to:

- `legacy/API-ic/`
- `backend-ctrader/`
- `bot-trading/`
- `backend_ai/backend/app/legacy/`
- `backend_ai/backend/scripts/legacy/`
- `backend_ai/backend/app/services/broker/`
- cTrader schemas/services (until product approves removal)

### COMMIT 4 (Linux + Frontend + Hubbot)

- Linux: consider merging `backend_ai/backend/app/runner/protocol.py` into
  `queue_consumer.py` only if the import is single-caller and tests pass.
  Do not merge `internal_auth.py`. Do not split
  `control_plane_repository.py` yet.
- Frontend: review build artifacts only. `frontend-v2/lib/api.ts` is a
  SPLIT_CANDIDATE for a future commit, not a merge target now.
- Hubbot: audit `/miniapp/claim`, `/bot/start`, `/bot/stop` endpoints.
  If they no longer point at a real backend route, delete the relay or move
  to API v2. Do not let hubbot host control-plane logic.

Validation per commit (Linux side):

- `python -m py_compile backend_ai/backend/app/main.py`
- targeted backend tests
- `/health` ok
- PM2 status read-only
- DB pending = 0
- Redis queues / processing = 0

Frontend validation: lint/typecheck only when `node_modules` is present;
otherwise record as skipped.

## Risks Remaining (Windows side)

- The cluster startup chain now relies on `engine_loader.get_base_dir`
  inline. If the runner is ever launched from a CWD outside the project tree
  AND `PROJECT_ROOT` is not set, the upward walk for `engineer/` may match
  an unintended directory. The fallback `this_file.parents[2]` mitigates
  this by always returning a deterministic ancestor of `engine_loader.py`.
  Mitigation: set `PROJECT_ROOT=C:\hethongspider\spider-windows` in the
  service environment.
- `runner/app/check_connectivity.py` and a few legacy modules still use the
  dual-import pattern `from shared.config import ...` / `from runner.app.shared.config import ...`.
  Cluster mode never relies on the legacy form, but the fallback is left in
  place for operator habits where the script is invoked directly inside
  `runner/app/`. Tightening this is a post-handoff polish item.
- Most `tests/` files remain untracked (see "Known Review-Required" item 3
  above). Until brought into git, the regression suite is at risk if a
  future agent clones from `5217cd5` or rolls back without preserving the
  working tree.

## Final git status / log

```text
git log --oneline:
  2a4c091 chore(cleanup-4): drop 6 runner/app shims; merge slot_discovery into engine_loader
  2bfafd9 chore(cleanup-3): archive dead telegram + node_watchdog modules
  f5e6668 chore(cleanup-1): archive 168 stale runner/logs evidence + drop top-level .bak
  5217cd5 Initial Windows project snapshot
```

The pre-existing 800-line dirty working tree (706 deletions, 26 modifications,
68 untracked unrelated to this cleanup pass) was deliberately NOT staged.
Only the explicit cleanup paths above were committed. Future contributors
should reconcile the rest of the working tree against `5217cd5` in a separate
audit.
