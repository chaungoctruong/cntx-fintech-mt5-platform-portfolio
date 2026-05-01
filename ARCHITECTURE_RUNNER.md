# Windows Runner Cluster Architecture

Read [AGENTS.md](C:/hethongspider/spider-windows/AGENTS.md) and `WINDOWS_RUNNER_CLUSTER_SPEC.md` before changing this execution plane.
For the cross-node product contract, also read [docs/RUNNER_CONTROL_PLANE_SLOT_ARCHITECTURE.md](C:/hethongspider/spider-windows/docs/RUNNER_CONTROL_PLANE_SLOT_ARCHITECTURE.md).
For backend integration handoff, also read [LINUX_BACKEND_RUNNER_HANDOFF.md](C:/hethongspider/spider-windows/LINUX_BACKEND_RUNNER_HANDOFF.md), [BACKEND_LINUX_AGENT_PROMPT.md](C:/hethongspider/spider-windows/BACKEND_LINUX_AGENT_PROMPT.md), [docs/ARCHITECTURE_BACKEND.md](C:/hethongspider/spider-windows/docs/ARCHITECTURE_BACKEND.md), and [docs/RUNNER_LIVE_BRINGUP.md](C:/hethongspider/spider-windows/docs/RUNNER_LIVE_BRINGUP.md).

## Scope

This document describes the implemented Windows execution plane under `runner/`:

- node management
- command listener and local account queue
- sticky slot allocation
- bot runtime launcher for Python and C++
- MT5 execution adapter boundary
- per-slot risk guard
- state sync, heartbeat, logs, and watchdog hooks

Persistent system-of-record data belongs in PostgreSQL on the Linux control plane.
Redis is used only for streaming and coordination.
The Windows runner keeps only local operational cache and slot state files.

## Implemented Modules

Top-level modules added for the execution plane:

- `runner/services/runner_manager.py`: node control coordinator
- `runner/services/node_control.py`: process entrypoint for API, bridge, queue workers, reconciliation loop
- `runner/command_channel/`: HTTP listener, TCP bridge, local per-account queue
- `runner/slot_manager/`: sticky-slot registry, state persistence, slot orchestration
- `runner/runtime_launcher/`: generic bot package launcher for Python and C++
- `runner/mt5_adapter/`: MT5 adapter boundary, file bridge client, and mock adapter for tests
- `runner/risk_guard/`: local per-slot order/modify guardrails
- `runner/state_sync/`: position/order snapshot sync and per-slot heartbeat
- `runner/event_publisher/`: Redis or in-memory event publish
- `runner/control_plane/`: Linux backend HTTP client, queue consumers, delivery lifecycle, idempotency, account verification
- `runner/models/`: slot state model and runner resource policies
- `runner/watchdog.py` and `runner/watchdog_native.cpp`: restart supervision entrypoints
- `runner/services/mt5_recovery_coordinator.py`: deployment-safe MT5 recycle planner and executor
- `runner/monitoring/mt5_liveness.py`: per-slot MT5 liveness watchdog for cluster path
- `runner/app/worker/slot_adapter_worker.py`: per-slot MT5 adapter worker process

## Process Topology

Recommended runtime layout on one node:

1. `runner.services.node_control`
2. HTTP command listener inside node control
3. TCP message bridge inside node control
4. multiple command dispatch workers inside node control
5. reconciliation loop inside node control
6. per-slot bot runtime worker processes spawned by `ProcessManager`
7. worker-owned inline execution bridge per active slot
8. MT5 terminal per slot

The control plane never sends broker orders directly.
Bot logic stays inside the worker runtime.
MT5 stays the execution adapter.

Slot ownership invariant:

- one active slot has one bot runtime worker process
- that worker owns the slot MT5 IPC session from credential login through strategy execution
- the worker takes a per-slot terminal lock before touching MT5
- `slot_adapter_worker` is optional compatibility mode and is disabled by default in production
- this VPS is configured with an always-on terminal pool for `slot_01` through `slot_05`: the MT5 terminal process stays online 24/7, while the bot worker still starts only on `START_BOT`
- `WARM_POOL_SIZE=0` and `DISABLE_WARM_STANDBY=1` still mean no idle warm Python worker is kept attached to MT5; only the terminal process is kept warm
- `KILL_TERMINAL_ON_STOP=0` and `RUNNER_ALWAYS_ON_SLOTS_ENABLED=1` mean `STOP_BOT` stops the bot worker/runtime artifacts but preserves the slot terminal
- `runner/WARM_GUARD_5_SLOTS.ps1` supervises those five terminal processes from the interactive Windows session and relaunches any missing idle slot

## Node Supervision

Production node supervision on Windows is now designed as two layers:

1. `NSSM` runs:

```powershell
python runner\watchdog.py --mode cluster
```

2. `watchdog.py --mode cluster` supervises:

```text
python -m runner.services.node_control --runner-profile <profile> --api-port <port> --bridge-port <port>
```

This means:

- `NSSM` keeps the top-level watchdog service alive across logoff or process crash
- cluster watchdog keeps `node_control` alive with exponential backoff
- cluster watchdog probes both local runner API and bridge ports before considering the child healthy

Operational service install/run details live in [docs/RUNNER_CLUSTER_SERVICE.md](C:/hethongspider/spider-windows/docs/RUNNER_CLUSTER_SERVICE.md).
For safe live validation of per-slot recycle on a sandbox deployment, use [docs/MT5_AUTO_RECOVERY_SANDBOX.md](C:/hethongspider/spider-windows/docs/MT5_AUTO_RECOVERY_SANDBOX.md).

## Start Flow

Standard `START_BOT` flow:

1. Linux backend enqueues `START_BOT` to `mt5:runner:{runner_id}:commands`.
2. `RunnerControlPlaneService` reads the queue payload and posts delivery `dispatched`.
3. If needed, it resolves the canonical command from `GET /api/v2/runner/commands/{command_id}`.
4. For `START_BOT`, it hydrates runtime state from `GET /api/v2/runner/deployments/{deployment_id}/package`.
5. `CommandListenerAPI` and `TCPMessageBridgeServer` still remain available for local or legacy ingress.
6. `AccountCommandQueue` serializes commands by `account_id`.
7. `RunnerManager` dispatches the command to `SlotManager`.
8. `SlotManager` enforces anti-double-bind and sticky slot policy.
9. Slot transitions `EMPTY/STOPPED -> PREPARING`.
10. `RuntimeLauncher` writes the active job payload and spawns Python or C++ worker runtime.
11. With `RUNNER_SLOT_WORKER_OWNS_MT5=1`, the worker takes the slot terminal lock, prepares credentials, attaches/logs in to the exact slot MT5, hosts the inline execution bridge, and runs the bot strategy.
12. `slot_adapter_worker` is optional and disabled by default via `RUNNER_SLOT_ADAPTER_SIDECAR_ENABLED=0`; enabling it is a deliberate compatibility mode because it creates a second Python process that can attach to the same terminal.
13. `WorkerManagedMT5Adapter` routes execution requests to the worker-owned bridge for the slot.
14. Slot transitions `PREPARING -> READY -> ACTIVE`.
15. `StateSyncService` publishes an immediate correlated snapshot and heartbeat as soon as the slot is truly ready.
16. `BOT_STARTED` is emitted only after the worker reaches runtime state `running` and the first slot sync can be published immediately.
17. `BackendIntegratedEventPublisher` publishes `BOT_STARTED`, `HEARTBEAT`, `POSITION_UPDATED`, `SLOT_DEGRADED`, `SLOT_BROKEN`, and execution events to:
    - `POST /api/v2/runner/events`
    - `POST /api/v2/runner/heartbeat`
    - local file-backed event store used for retry when backend post is temporarily unavailable
18. Linux control plane then persists those events and is responsible for projecting them into `mt5:execution:events`.
19. Delivery is finalized as `acknowledged` or `failed`.

## Stop Flow

Standard `STOP_BOT` flow:

1. Linux backend sends `STOP_BOT`.
2. Queue routes the command by `account_id`.
3. `SlotManager` finds the active slot for that account.
4. Slot transitions `ACTIVE -> STOPPING`.
5. `RuntimeLauncher.stop()` stops the worker process tree and removes the active job record.
6. `RuntimeLauncher.stop()` also stops the per-slot adapter worker and clears execution bridge files.
7. State sync unwatches the slot.
8. Slot clears live binding and transitions `STOPPING -> STOPPED`.
9. Sticky account binding is preserved when `keep_sticky=True`.
10. `BOT_STOPPED` event is published.

For always-on runtime slots, the stop path preserves only the exact per-slot `terminal64.exe`.
Other child processes owned by the bot worker are still stopped so a stopped bot cannot keep running in the background.

## Sticky Slot Policy

Implemented policy:

- one active MT5 account maps to one active slot
- one slot maps to one dedicated MT5 terminal
- replaying `START_BOT` for the same active `deployment_id` is idempotent and returns the existing slot instead of failing
- if an account already has a different active deployment, a second start is rejected
- when an account stops, the sticky account id remains on the slot when policy allows
- a returning account prefers its previous healthy slot
- a different account will prefer neutral empty slots before stealing a sticky slot from another account
- only when no neutral slot exists may a stopped sticky slot be reused by a different account

## Slot State Machine

Implemented states:

- `EMPTY`
- `PREPARING`
- `VERIFYING`
- `READY`
- `ACTIVE`
- `DEGRADED`
- `BROKEN`
- `STOPPING`
- `STOPPED`
- `REBUILDING`

Implemented transitions:

- `EMPTY -> PREPARING -> READY -> ACTIVE`
- `EMPTY/READY/STOPPED -> VERIFYING -> READY`
- `ACTIVE -> DEGRADED -> ACTIVE`
- `DEGRADED -> BROKEN`
- `ACTIVE -> STOPPING -> STOPPED`
- `BROKEN -> REBUILDING -> READY`
- `STOPPED -> PREPARING` for restart

Every transition:

- updates persisted slot JSON in `runner/app/storage/slot_registry/`
- increments `state_version`
- records `reason`, `error`, and `failure_category`
- emits `SLOT_STATE_CHANGED`
- emits `SLOT_DEGRADED` or `SLOT_BROKEN` when relevant

Public contract notes:

- public slot ids use `slot-01`, `slot-02`, ... everywhere that talks to the Linux control plane
- internal filesystem and worker paths may still use `slot_01`, `slot_02`, ... for path stability
- `SLOT_STATE_CHANGED.state` now uses control-plane values `ready`, `allocated`, `degraded`, `broken`
- raw runner state still travels in payload fields such as `current_runner_state`

## Command Contract

Normalized commands in `runner/schemas/commands.py`:

- `START_BOT`
- `STOP_BOT`
- `PLACE_ORDER`
- `MODIFY_ORDER`
- `CLOSE_ORDER`
- `SYNC_STATE`

Required correlation fields:

- `trace_id`
- `command_id`
- `account_id`
- `deployment_id`
- `runner_id`
- `slot_id`

`payload` is used for execution requests such as order, modify, close, and sync.

The runner now also treats `command_id` as the local idempotency key for queue-driven execution and replays the final delivery result for duplicates instead of executing the command twice.

## Event Contract

Published events in `runner/schemas/events.py`:

- `HEARTBEAT`
- `BOT_STARTED`
- `BOT_STOPPED`
- `ORDER_SENT`
- `ORDER_FILLED`
- `ORDER_REJECTED`
- `POSITION_UPDATED`
- `SLOT_DEGRADED`
- `SLOT_BROKEN`
- `RUNTIME_LOG`
- `SLOT_STATE_CHANGED`
- `COMMAND_REJECTED`

Each event now carries `event_id`, which is used as the local idempotency key before posting to Linux backend.

`SYNC_STATE` now emits correlated `POSITION_UPDATED` and `HEARTBEAT` events with the triggering `command_id` and `trace_id`, so the control plane can acknowledge and audit that command without waiting for an unrelated background poll.

## Resource Policy

Implemented runner profiles in `runner/models/resource_policy.py`:

- `light`
- `normal`
- `heavy`

Current defaults:

- `light`: low slot density, reduced bars, no warm pool, for simpler bots
- `normal`: balanced concurrency, warm pool enabled, default for most bots
- `heavy`: low density, high bars/lookback allowance, reserved for DCA and heavy indicator bots

Current MT5 terminal UI default on this VPS:

- runner-owned slots now patch `MaxBars=1000` by default via `MT5_CHART_MAX_BARS`
- this is the fixed MT5 chart cap used for terminal lightweighting
- strategy lookback budgets for `light/normal/heavy` still remain a separate runtime concern

The slot manager enforces profile compatibility and the runtime launcher attaches the resolved resource policy into the job payload.

## Verification Flow

Account verification is template-first and happens before runtime slot allocation:

- Mini App account login enqueues a verification job without reserving a runtime slot
- verification dispatch is serialized by the template verification id, so only one job mutates the template terminal at a time
- when `RUNNER_VERIFICATION_USE_TEMPLATE=1`, terminal path resolution uses `TEMPLATES_ROOT\terminal64.exe`
- when `RUNNER_TEMPLATE_VERIFICATION_WORKER_ENABLED=1`, a dedicated `runner.app.template_verification_worker` process consumes only `slot_id=template` handoff jobs and verifies through the template MT5 terminal
- when `RUNNER_TEMPLATE_VERIFICATION_NO_KILL=1`, template verification takes a per-terminal file lock, attaches to the existing template terminal, calls the MT5 Python API login path, and does not kill, cleanup, or rebuild the template terminal
- runtime slots under `engineer/slots` are not started or bound during login verification
- verification returns `slot_id=template`; a real runtime slot is selected later only during `START_BOT`
- verification persists local lifecycle state as `queued -> received -> slot_locked -> bundle_fetched -> running -> completed_local -> completed|callback_pending`
- if the callback to `POST /api/v2/runner/account-verifications/result` fails, the result is persisted locally and retried idempotently by `job_id`
- stale pending verification jobs are re-queued on runner restart so a runner crash does not silently strand jobs in `dispatched`

On success Linux marks the account verified and stores the credential. On invalid credentials Linux rejects/deletes the pending credential. The actual account-to-slot sticky binding is created later when the user presses Start Bot.

## MT5 Adapter Boundary

`WorkerManagedMT5Adapter` intentionally keeps MT5 thin:

- resolves terminal path per slot
- waits for worker-managed terminal attach
- delegates `PLACE_ORDER`, `MODIFY_ORDER`, `CLOSE_ORDER`, and `SYNC_STATE` through the local file bridge
- for cold or service-owned paths, the bridge is owned by `slot_adapter_worker`
- for attached-terminal interactive paths, the bridge is owned inline by the main worker process
- falls back to direct local snapshot reads when the bridge is unavailable
- syncs orders and positions when terminal API is available

`slot_adapter_worker` is the thin execution adapter worker for each slot:

- listens on `storage/execution_requests/<slot_id>/`
- replies on `storage/execution_responses/<slot_id>/`
- persists last snapshot in `storage/execution_snapshots/<slot_id>.json`
- annotates snapshots with `last_execution` correlation metadata
- supports `mock` mode for tests and `auto` mode for MT5-backed execution
- rejects attached-terminal real MT5 execution when session policy is violated instead of silently falling back to mock behavior

This keeps strategy ownership in Python/C++ runtime instead of moving logic into MQL5.

## MT5 Liveness And Recovery

Cluster mode now has a dedicated MT5 liveness watchdog that is separate from legacy orchestrator recovery.

Inputs checked per slot:

- `active_jobs/*.json`
- `execution_snapshots/<slot>.json`
- worker pid liveness
- adapter pid liveness
- `terminal64.exe` executable liveness for the exact slot terminal

The watchdog classifies each slot as:

- `healthy`
- `degraded`
- `broken`

When the report requires recycle, the recovery coordinator rebuilds only the affected deployment stack for that slot:

- stop adapter if needed
- stop worker if needed
- kill only the runner-owned MT5 terminal for that slot
- clear local execution bridge files
- respawn worker and adapter for the same `account_id/deployment_id`
- re-attach MT5 and publish an immediate sync/heartbeat

Important safety rules:

- recovery is correlated by `account_id`, `deployment_id`, and `slot_id`
- identity mismatch blocks automatic recycle instead of guessing
- sticky slot ownership is preserved
- this path does not touch unrelated MT5 terminals such as test-bot or leaderboard systems

## Bot Snapshot / Restore

The runner now has a generic snapshot store under `runner/runtime_launcher/snapshot_store.py`.

Current behavior:

- snapshot files are keyed primarily by `deployment_id`
- snapshot metadata stores `account_id`, `deployment_id`, `strategy_id`, `bot_version`, `slot_id`, `reason`, and timestamp
- incompatible snapshots are ignored instead of restored into the wrong deployment
- worker bootstrap previews available restore candidates
- strategy runtime can call optional bot hooks:
  - `restore(ctx, snapshot)` or `restore(snapshot)`
  - `snapshot(ctx)` or `snapshot()`

If a bot does not implement snapshot hooks, runtime stays compatible and simply skips state restore.

## Linux Control Plane Integration

The new integration layer under `runner/control_plane/` implements the Linux control-plane contract:

- queue consume from `mt5:runner:{runner_id}:commands`
- verification consume from `mt5:runner:{runner_id}:verification`
- command delivery callbacks to `POST /api/v2/runner/commands/{command_id}/delivery`
- package hydration from `GET /api/v2/runner/deployments/{deployment_id}/package`
- account verification bundle fetch from `GET /api/v2/runner/accounts/{account_id}/bundle`
- event and heartbeat posts to Linux backend
- backend auth using `X-Backend-Api-Key` with optional `Authorization: Bearer ...`
- local idempotency by `command_id` and `event_id`
- file-backed retry for backend event delivery so transient `502/523` does not drop correlated slot/runtime events
- Linux-style command row translation from `execution_commands` into local `RunnerCommand`
- direct Redis mirroring to `mt5:execution:*` disabled by default because Linux control plane owns those streams

## Execution Correlation

Execution snapshots now carry `last_execution` metadata:

- `execution_seq`
- `request_id`
- `trace_id`
- `command_id`
- `command_type`
- `event_type`
- `accepted`
- `reason`
- `message`
- `processed_at`

`StateSyncService` treats this metadata separately from the durable account state:

- `POSITION_UPDATED` is based on state payload changes, not on `last_execution` churn alone
- `ORDER_FILLED` and `ORDER_REJECTED` are emitted from correlated execution metadata
- `RUNTIME_LOG` is emitted for each new correlated execution entry

This reduces noisy state updates while keeping order/audit observability high.

## Shared Local Resources

Operational files live under runner-local storage:

- bot source packages live under `bot-trading/`, for example `bot-trading/GsAlgo`
- runner-local package URIs such as `runner://runner-win-01/GsAlgo` resolve to `bot-trading/GsAlgo`
- `runner://runner-win-01/mt5` resolves to the configured MT5 slots root
- `runner://runner-win-01/workers` resolves to runner-local bot runtime storage
- `runner/app/storage/active_jobs/`
- `runner/app/storage/pending_jobs/`
- `runner/app/storage/warm_registry/`
- `runner/app/storage/slot_registry/`
- `runner/app/storage/execution_requests/`
- `runner/app/storage/execution_responses/`
- `runner/app/storage/execution_snapshots/`
- `runner/logs/`

Heartbeat payloads now include full `slot_inventory`, not only aggregate counts, so the Linux control plane can reconcile the node's real slot capacity and state.

Correlate investigations by:

- `account_id`
- `deployment_id`
- `slot_id`
- `trace_id`

## Dev And Test

Run compile validation:

```powershell
python -m compileall C:\hethongspider\spider-windows\runner
```

Run the new unit test suite:

```powershell
cd C:\hethongspider\spider-windows
python -m unittest discover -s tests -p "test_*.py" -v
```

Start the new node control service directly:

```powershell
cd C:\hethongspider\spider-windows
python -m runner.services.node_control --runner-profile normal
```

Run the live preflight checker first:

```powershell
python runner\app\check_connectivity.py
```

Supervise it with the Python watchdog:

```powershell
cd C:\hethongspider\spider-windows
python runner\watchdog.py --mode cluster
```

## Known Remaining Gaps

- real broker behavior still depends on MT5 terminal availability and broker-specific acceptance; mock-mode tests do not replace live soak testing.
- Native C++ watchdog source exists, but production packaging and service installation are still operational steps.
- Backend-side PostgreSQL schema, scheduler coordination, and bot repository fetch remain on the Linux control plane and are outside this repo’s Windows execution-plane scope.
