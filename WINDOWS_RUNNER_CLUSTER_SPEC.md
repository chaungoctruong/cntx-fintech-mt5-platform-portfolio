# Windows Runner Cluster Execution Spec

Mandatory status:
- Read this file before changing Windows runner architecture, slot allocation, MT5 execution flow, bot runtime lifecycle, or node supervision.
- This file is a companion source of truth to `AGENTS.md`.
- Do not consider the Windows execution-plane work complete until the acceptance criteria in this file are satisfied.

## Mission

Design and implement the Windows Runner Cluster as the MT5 execution plane for the SaaS bot platform.

User flow:
1. User enters `server`, `login`, and `password` for the MT5 account in the Mini App.
2. User selects a bot by name.
3. User presses `Start Bot`.

Execution-plane outcome:
1. Runner receives the execution command.
2. Runner allocates the correct slot for that account.
3. Runner starts the bot runtime almost immediately.
4. Runner starts or attaches the MT5 terminal bound to that slot.
5. Bot logic runs in Python or C++ worker processes inside the slot.
6. MT5 is used only as the broker execution adapter.
7. Events, heartbeat, state, and logs flow back to the Linux backend.

## Non-Negotiable Architecture Rules

1. Bot logic does not live in the Linux backend.
2. Bot logic does not live fully inside MQL5.
3. Bot logic lives in the per-slot Bot Runtime Worker written in Python or C++.
4. MT5 is only the execution adapter.
5. Do not run bot strategy logic inside MT5; MT5 remains a thin broker execution adapter.
6. Queueing is isolated by account and slot.
7. One active account maps to one slot.
8. One slot maps to one dedicated MT5 instance.
9. A slot failure must not bring down the whole node.
10. Scale horizontally by adding runner nodes, not by collapsing slot isolation.
11. Persistent system-of-record data must use PostgreSQL.

## High-Level Execution Plane

```text
[Linux Backend / Control Plane]
    |
    | execution command
    v
[Command Listener API]
    |
    v
[Message Bridge (ZeroMQ / TCP)]
    |
    v
[Local Command Queue]
    |
    v
[Slot Manager]
    |
    +--> [Slot 01]
    |       - Account Binding
    |       - Bot Runtime Worker (Python / C++ process)
    |       - Risk Guard
    |       - MT5 Terminal
    |       - MT5 Execution Adapter
    |       - State Sync
    |
    +--> [Slot 02]
    +--> [Slot 03]
    +--> [Slot N]
```

Per slot:
- `1 account active = 1 slot`
- `1 slot = 1 dedicated MT5`
- Bot logic runs in the Python or C++ worker in that slot.
- MT5 is execution only.
- A broken slot must be isolated from the rest of the node.

Outbound flow from slot:
- `order / modify / close -> broker`
- `fill / reject / position update -> state sync`
- `heartbeat / runtime log / execution event -> event publisher -> Linux backend`

## Mandatory Scope

### A. Node Management Layer

Required components:
- Runner Manager
- Slot Manager
- Watchdog / Auto Restart
- Heartbeat Agent
- Log Collector and Metrics

Responsibilities:
- Node lifecycle and health
- Slot inventory and policy
- Process restart and crash containment
- Node-level telemetry
- Log and metrics aggregation

### B. Control Channel Layer

Required components:
- Command Listener API
- Message Bridge (`ZeroMQ` or `TCP`)
- Local Command Queue
- Event Publisher

Responsibilities:
- Receive normalized commands from Linux backend
- Route commands to the correct local queue or slot
- Preserve account isolation
- Publish normalized events back upstream

### C. Per-Slot Execution Layer

Each slot must contain:
- Account Binding
- Bot Runtime Worker
- Risk Guard
- MT5 Terminal
- MT5 Execution Adapter
- State Sync

Responsibilities:
- Bind one account to one slot
- Launch the correct bot package and runtime
- Maintain per-slot strategy state
- Validate and execute order intents
- Sync orders, fills, positions, and health

### D. Shared Local Resources

Required local resources:
- Terminal Profiles
- Local Cache
- Crash Dumps
- Execution Logs
- Bot Runtime Cache

Responsibilities:
- Reusable terminal profile storage
- Fast local runtime assets
- Failure artifacts for debugging
- Per-slot execution logs
- Bot package and runtime cache

## Data Storage Policy

- PostgreSQL is the required persistent relational database for this system.
- Use PostgreSQL for durable control-plane data such as account registry, bot deployment metadata, slot bindings, audit records, execution history, and state snapshots that must survive node restarts.
- Redis may still be used for queueing, streams, ephemeral coordination, and short-lived cache.
- Local files and cache directories may still be used for terminal profiles, runtime cache, crash dumps, and execution logs.
- Do not introduce SQLite or another relational database as the primary durable store for this project.

## Standard Start Flow

When the user presses `Start Bot`:

1. Linux backend sends `START_BOT`.
2. Runner receives the command.
3. Slot Manager selects or allocates a slot for that account.
4. Account Binding binds the account credentials to that slot.
5. Bot Runtime Worker launches with the selected bot package, profile, and config.
6. MT5 for that slot is started or attached.
7. MT5 execution adapter becomes ready through the worker-owned IPC gate.
8. State Sync starts tracking:
   - positions
   - orders
   - fills
   - rejects
   - slot health
9. Event Publisher sends `BOT_STARTED`, `HEARTBEAT`, and runtime events back to Linux backend.

Mandatory behavior:
- Start fast.
- Avoid blocking the whole node.
- Never let multiple active accounts override the same slot runtime.

## Bot Repository Contract

Runner must support bot packages from the bot-trading repository.

Allowed package types:
- Python bot
- C++ bot
- Other runtime via adapter

Runner must understand bot metadata without hardcoding bot names:
- `bot_name`
- `runtime_language`
- `entrypoint`
- `config_path`
- `profile_class` such as `light`, `normal`, `heavy`
- `strategy_tags`
- `resource_hints`
- `version`

Required rule:
- Build a generic runtime launcher for bot packages.
- Do not hardcode per-bot logic in the runner control plane.

## Bot Runtime Contract

Minimum runtime contract for every bot worker:

```text
start(context)
stop()
pause()
resume()
heartbeat()
snapshot()
emit_order_intent()
handle_position_update()
handle_order_update()
handle_runtime_signal()
```

Rules:
- Strategy state belongs to the bot worker.
- Indicators, DCA, EMA, SL, TP, basket logic, and decision logic live in the bot worker.
- MT5 must not own the main strategy state.

## Slot State Machine

Each slot must have an explicit state machine:

```text
EMPTY
PREPARING
READY
ACTIVE
DEGRADED
BROKEN
STOPPING
STOPPED
REBUILDING
```

Minimum transitions:
- `EMPTY -> PREPARING -> READY`
- `READY -> ACTIVE`
- `ACTIVE -> DEGRADED`
- `DEGRADED -> ACTIVE`
- `DEGRADED -> BROKEN`
- `ACTIVE -> STOPPING -> STOPPED`
- `BROKEN -> REBUILDING -> READY`

Requirements:
- Slot state must be persisted.
- State change events must be emitted.
- Process failures, MT5 failures, and sync failures must be classified separately.

## Risk Guard

Each slot must include a local Risk Guard.

Minimum protections:
- Limit order count
- Limit basket count
- Validate order intent before MT5 send
- Throttle bot spam behavior
- Block abnormal modify storms
- Enforce protection at account level, not only at node level

## MT5 Resource Optimization

MT5 must be optimized for RAM and CPU without weakening bot logic.

Rules:
- Reduce unnecessary UI, charts, and panels
- Limit visible charts
- Tune bars and historical depth to sane values
- Do not let bot logic depend on chart UI
- If a bot needs EMA 100/200 or deeper lookback, data must still be sufficient in the bot runtime
- Heavy bots with many indicators or DCA logic must have separate slot or runner policy

Summary rule:
- Optimize MT5 UI and terminal overhead
- Never optimize in a way that changes strategy correctness

## Communication Contract

Runner must accept normalized commands:
- `START_BOT`
- `STOP_BOT`
- `PLACE_ORDER`
- `MODIFY_ORDER`
- `CLOSE_ORDER`
- `SYNC_STATE`

Runner must emit normalized events:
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

## Internal Process Model

Recommended separation:
- node control service
- command listener
- slot supervisor
- per-slot bot runtime worker
- MT5 adapter worker
- heartbeat and log agent

Rule:
- Do not collapse the whole execution plane into one giant process.

## Out Of Scope

- Mini App implementation
- Backend auth or billing
- Putting the full strategy into MQL5/terminal-side logic
- UI automation to click terminal buttons
- Letting Linux send broker orders directly instead of the runner

## Mandatory Deliverables

The execution-plane work is not complete until the project contains:

1. Runner Manager
2. Slot Manager
3. Command Listener API
4. Message Bridge
5. Local Command Queue
6. Event Publisher
7. Slot runtime model
8. Bot Runtime Worker launcher
9. MT5 adapter integration layer
10. State Sync
11. Heartbeat, log, and metrics pipeline
12. Watchdog and Auto Restart
13. Deployment README

## Acceptance Criteria

The work is complete only when all of the following are true:

- Runner receives `START_BOT`
- Slot is allocated correctly for the account
- The slot bot runtime worker starts successfully
- MT5 for the correct slot is started or attached
- `BOT_STARTED` and `HEARTBEAT` events are sent
- One broken slot does not crash the whole node
- Queue isolation by account works correctly
- `light`, `normal`, and `heavy` policy separation is supported
- The architecture remains easy to scale and easy to debug

## Implementation Priority

Follow this order:

1. Slot state machine
2. Command listener and local queue
3. Slot manager
4. Bot runtime launcher
5. MT5 adapter
6. State sync
7. Heartbeat, logs, and metrics
8. Watchdog and restart
9. Resource optimization policy
10. Cleanup and deployment docs

## Repository Mapping For This Project

Current repository areas that should evolve toward this target architecture:

- `runner/app/gateway`
  Expected role: command listener, command normalization, bridge ingress, queue handoff

- `runner/app/orchestrator`
  Expected role: slot manager, slot supervisor, allocation, recovery, node watchdog, rebuild flow

- `runner/app/worker`
  Expected role: per-slot runtime, MT5 adapter lifecycle, parking, surgeon, runtime bootstrap

- `runner/app/worker/bot_runner`
  Expected role: bot runtime contract, slot runtime loop, lifecycle, heartbeat, stateful strategy execution

- `runner/app/shared`
  Expected role: contracts, config, event schema, logging, slot health, shared resource policy

- `runner/watchdog.py`
  Expected role: node-level watchdog and multi-process supervision entrypoint

- `archive/debug_tools_20260425/runner/engineer_monitor.py`
  Historical monitor/debug utility, archived outside the active runtime surface

- `engineer`
  Expected role: bot-trading package repository consumed by the generic runtime launcher

## Mandatory Future Rule

For all future work in this repository:

- Keep implementing against this target until the runner cluster is complete and production-grade.
- Do not drift into ad hoc one-off scripts that bypass the slot architecture.
- Do not move strategy logic out of the slot worker.
- Do not let MT5 become the main strategy engine.
- Do not declare the execution plane done while deliverables or acceptance criteria are still missing.
