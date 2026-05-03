# MT5 Bridge Adapter Architecture

Status: Proposed

Date: 2026-05-03

## Decision Context

DBGMarkets runtime certification has failed enough bounded gates to reject Python `MetaTrader5.initialize()` as the primary runtime adapter for this broker path.

Evidence:

- DPAPI demo credential load passed.
- Manual warm `slot_01` terminal was running in the interactive Windows session.
- Resident worker certification was attempted.
- `prelaunch_mode=none` failed with `IPC_HEALTH_TIMEOUT`.
- `prelaunch_mode=slot-config` also failed with `IPC_HEALTH_TIMEOUT`.
- No secret leak and no order placement occurred.
- `slot_01` remains `DEGRADED`, `ipc_ready=false`.

This does not move strategy logic into MQL5. Python remains the bot runtime, strategy owner, account/deployment owner, and risk decision layer.

## Product Boundary

```text
Linux control plane
-> Windows Python worker
-> local MT5 Bridge Adapter channel
-> minimal MQL5 Bridge EA inside the slot terminal
-> broker through MT5
```

The MQL5 Bridge EA is not a strategy bot.

The Bridge EA must not:

- decide entries or exits
- run indicators for strategy decisions
- create autonomous trades
- manage DCA, SMC, EMA, baskets, SL, TP, or bot state as strategy logic
- store user passwords
- bypass Python worker risk gates

The Bridge EA may:

- read the active MT5 account state
- read positions and orders from the terminal
- accept explicit commands from the Python worker
- execute a command only after bridge-level safety gates pass
- return structured responses and heartbeats

## Runtime Ownership Invariant

The existing invariant remains mandatory:

```text
1 active account
-> 1 deployment
-> 1 slot
-> 1 terminal64.exe
-> 1 Python worker owns the slot
-> 1 minimal Bridge EA runs inside that slot terminal
```

The Python worker owns strategy lifecycle. The Bridge EA owns only terminal-local execution IO.

## Component Roles

| Component | Responsibilities | Must Not Do |
|---|---|---|
| Linux control plane | auth, billing, scheduling, PostgreSQL source of truth, Redis command delivery, audit | direct broker execution |
| Windows Python worker | strategy runtime, risk guard, deployment context, command creation, idempotency ownership, bridge supervision | direct Python MT5 IPC as required runtime path for DBGMarkets |
| MT5 Bridge Adapter EA | command receive, account/position/order read, terminal connectivity status, guarded order execution | strategy decisions, autonomous trading, secret storage |
| Local bridge channel | request/response/heartbeat transport inside one slot boundary | cross-slot command sharing |

## Channel Options

| Option | Pros | Cons | Recommendation |
|---|---|---|---|
| File queue JSON under terminal `MQL5\Files` or slot-local shared folder | Works with MQL5 standard file APIs, no DLL, no firewall, easy evidence, compatible with service/session split | polling latency, careful atomic rename needed, file cleanup/idempotency required | MVP choice |
| localhost TCP socket | lower latency, clean request/response model | MQL5 sockets are build/policy sensitive, firewall/security concerns, more operational moving parts | P2/P3 only if file latency is unacceptable |
| named pipe | Windows-local and efficient | MQL5 native support is awkward without DLL imports; DLL use increases deployment/security burden | not MVP |
| ZeroMQ | mature messaging | requires extra native dependencies/DLLs and packaging complexity inside MT5 | not MVP |
| WebRequest/HTTP from EA to local worker | possible if terminal allows URL | MT5 WebRequest allowlist config is fragile, harder for per-slot isolation | not MVP |

## MVP Channel Choice

Use a file queue JSON bridge for P0/P1.

Canonical P0 slot-local layout:

```text
C:\hatang\engineer\slots\slot_01\bridge\
  inbox/
  outbox/
  heartbeat/
  processed/
  failed/
```

The Bridge EA may access this through:

- an MT5 `MQL5\Files` subfolder if terminal sandboxing is strict, with Python mapping per-slot paths, or
- a shared slot-local folder if MT5 file permissions allow it safely.

For standard MT5 file sandboxing, the equivalent physical path is:

```text
C:\hatang\engineer\slots\slot_01\MQL5\Files\bridge\
  inbox/
  outbox/
  heartbeat/
  processed/
  failed/
```

In that mode the EA input should stay `InpBridgeRoot=bridge`, and the Python P0 dry-run script should be run with `--bridge-root` set to that same `MQL5\Files\bridge` path.

The implementation must use atomic write semantics:

```text
Python writes inbox/<created_ms>_<command_id>.json.tmp
Python renames it to inbox/<created_ms>_<command_id>.json
EA reads inbox/<created_ms>_<command_id>.json
EA writes outbox/<command_id>.json.tmp
EA renames it to outbox/<command_id>.json
EA moves or copies request evidence to processed/
```

No password is written to bridge request files.

## P0 Implementation Files

```text
mt5_bridge/MQL5/Experts/SpiderBridgeAdapter/SpiderBridgeAdapter.mq5
runner/app/bridge/protocol.py
runner/app/bridge/file_queue_client.py
runner/tools/test_bridge_dry_run.py
tests/test_bridge_file_queue.py
```

P0 usage for a manually prepared demo slot:

```powershell
.\.venv\Scripts\python.exe .\runner\tools\test_bridge_dry_run.py `
  --slot-path C:\hatang\engineer\slots\slot_01 `
  --bridge-root C:\hatang\engineer\slots\slot_01\MQL5\Files\bridge `
  --expected-login <demo-login> `
  --server DBGMarkets-Live `
  --pretty
```

This script sends `GET_ACCOUNT` and `PLACE_ORDER_DRY_RUN` only. It does not use Python MT5 IPC and does not carry a password.

## Readiness Model

Python IPC readiness is no longer sufficient for DBGMarkets runtime.

New bridge readiness fields:

```text
bridge_ready=true
bridge_heartbeat_fresh=true
bridge_protocol_version=...
terminal_connected=true
account_login_match=true
bridge_account_login=<masked in reports only>
bridge_last_seen_at=<timestamp>
```

Slot inventory should expose both legacy and bridge fields during migration:

```text
ipc_ready=false
bridge_ready=true|false
runtime_adapter=mt5_bridge_ea
start_eligible=true only when bridge gates pass
```

For DBGMarkets, START eligibility should move from `ipc_ready=true` to an adapter-specific readiness gate:

```text
adapter_type=python_mt5_ipc -> require ipc_ready=true
adapter_type=mt5_bridge_ea -> require bridge_ready and account_login_match
```

## START Flow

```text
START_BOT command
-> SlotManager selects a bridge-capable warm slot
-> RuntimeLauncher starts Python worker
-> Python worker loads deployment/account credential through strict P0/P1 handoff
-> Python worker ensures the terminal is running and Bridge EA is installed/running
-> Python sends GET_ACCOUNT
-> Bridge EA returns login/server/connected/trade_allowed status
-> Python verifies account_login_expected matches terminal account
-> Python starts strategy loop
-> Python sends only explicit execution commands when risk guard passes
```

The Python worker must not mark the slot strategy-ready until:

- bridge heartbeat is fresh
- `GET_ACCOUNT` succeeds
- account login matches expected login
- server/broker matches expected server when available
- bridge safety gates are enabled
- no active duplicate deployment owns the slot

## STOP Flow

```text
STOP_BOT command
-> Python worker stops strategy loop
-> Python worker stops sending execution commands
-> active job/runtime artifacts are cleaned
-> terminal remains open when warm policy allows
-> Bridge EA remains loaded and heartbeat-capable
-> slot returns WARM_IDLE or STICKY_WARM when safe
```

STOP must not clear another account sticky owner. STOP must not kill the terminal when `RUNNER_KILL_TERMINAL_ON_STOP=0` or always-on policy applies.

## Risk Comparison

| Risk Area | Python MetaTrader5 IPC Runtime | MT5 Bridge Adapter |
|---|---|---|
| Attach reliability | Fragile on DBGMarkets in current testing, repeatedly `IPC_HEALTH_TIMEOUT` | EA already runs inside terminal, no Python IPC attach needed |
| Strategy ownership | Python owns strategy | Python still owns strategy |
| Secret exposure | Python must pass credential to MT5 initialize/login | Bridge requests do not carry password; terminal account session is managed by MT5/admin/bootstrap |
| Account proof | `account_info()` through Python IPC, currently blocked | `AccountInfoInteger(ACCOUNT_LOGIN)` inside EA |
| Order path | Python calls MT5 package methods | Python sends explicit commands; EA executes only command after safety gates |
| Operational complexity | simple code path but unreliable | more moving parts, but observable and terminal-native |
| Debuggability | IPC timeout is opaque | request/response/heartbeat files provide evidence |
| Scale | blocked while no `ipc_ready` slots | can scale by bridge-ready slots after START/STOP sandbox passes |

## MVP Patch Plan

### P0: Bridge Protocol And Dry-Run Readiness

- Add docs and schemas for bridge request/response.
- Add Python bridge client for file queue.
- Add MQL5 Bridge EA skeleton with `GET_ACCOUNT` and `HEARTBEAT`.
- Add `PLACE_ORDER_DRY_RUN` validation only; no real order path.
- Add slot inventory fields: `bridge_ready`, `bridge_heartbeat_fresh`, `bridge_account_login_match`.
- Add tests for Python file queue atomic write/read, timeout, stale heartbeat, duplicate response.
- No order placement.

### P1: Read Positions And Orders

- Add `GET_POSITIONS` and `GET_ORDERS`.
- Add symbol allowlist and max lot config propagation.
- Add idempotency cache in the EA and Python worker.
- Add sandbox tests with no real orders.

### P2: Real Execution Behind Risk Gates

- Add `PLACE_ORDER`, `MODIFY_ORDER`, and `CLOSE_ORDER`.
- Require risk guard decision from Python for every command.
- Require `dry_run=false` and explicit environment gate for real order capability.
- Add duplicate command reject and replay-safe response.
- Add command audit and execution event correlation.
- Run controlled demo-only smoke before any production use.

## Acceptance Gates

Bridge MVP is not production-ready until:

- Bridge EA heartbeat is fresh in the target slot.
- `GET_ACCOUNT` returns expected login.
- Python worker can start strategy in dry-run mode without Python MT5 IPC.
- `GET_POSITIONS` and `GET_ORDERS` return structured data.
- dry-run order command is accepted/rejected deterministically without a live order.
- no password/token/secret appears in bridge files, logs, reports, or manifests.
- START/STOP sandbox passes on one slot.
- Linux handoff explicitly remains blocked until Windows emits bridge-ready inventory and sandbox evidence.

## Current Verdict

```text
PYTHON_MT5_IPC_RUNTIME_REJECTED_FOR_DBGMARKETS = YES
MT5_BRIDGE_ADAPTER_IS_STRATEGY_BOT = NO
PYTHON_REMAINS_STRATEGY_RUNTIME = YES
BRIDGE_MVP_CHANNEL = FILE_QUEUE_JSON
SAFE_TO_PATCH_BRIDGE_MVP = YES_FOR_P0_DOCS_AND_DRY_RUN_ONLY
SAFE_TO_HANDOFF_LINUX = NO
SAFE_TO_SCALE_VPS = NO
```

## Locked Fallback Status

Status as of 2026-05-03:

```text
BRIDGE_STATUS = LOCKED_FALLBACK
PRIMARY_RUNTIME_PATH = PYTHON_WORKER
BRIDGE_PRODUCTION_READY = NO
BRIDGE_GO_LIVE_READY = NO
```

The Bridge Adapter is a strategic fallback path, not the active production runtime
path. The primary runtime remains the Python worker path. The Bridge must not be
promoted, deployed broadly, or used for go-live until explicitly approved after the
required promotion gates pass.

Required promotion gates:

```text
HEARTBEAT = PASS
GET_ACCOUNT = PASS
PLACE_ORDER_DRY_RUN = PASS
NO_REAL_ORDER = YES
SECRET_SCAN = PASS
START_STOP_SANDBOX = PASS
USER_APPROVAL_TO_PROMOTE = YES
```

Until then:

- do not deploy Bridge to additional slots
- do not attach Bridge to live/user slots
- do not use Bridge as production readiness evidence
- do not replace the Python worker runtime with an EA strategy
- do not claim Linux handoff or VPS scale readiness from Bridge artifacts alone
