# ADR 001: MT5 Runtime Adapter Strategy

Status: Accepted

Date: 2026-05-02

## 1. Context

The product is a SaaS trading platform with:

- Linux control plane for API, auth, scheduling, PostgreSQL source of truth, Redis delivery, audit, and routing.
- Windows MT5 runner for execution-plane work.
- MT5 terminal as the broker execution adapter.

MT5 is a GUI application. Python `MetaTrader5` IPC can fail with infrastructure-level errors such as:

- `-10003` IPC initialize failed / pipe server did not answer
- `-10005` IPC timeout
- `terminal_info None`
- `account_info None`

The system already has important guards:

- dirty credential state guard
- worker ownership model
- resident worker skeleton
- START guard requiring readiness
- DPAPI demo credential store
- fail-fast policy

DBGMarkets verification and runtime testing showed that clean runtime slots have not yet passed the full `IPC_READY` gate. In a financial infrastructure system, infrastructure uncertainty must not leak to the user as an ambiguous START failure.

## 2. Decision

Python `MetaTrader5` IPC may be used only when the slot has passed `IPC_READY`.

`START_BOT` may run only on a slot where:

- `ipc_ready=true`
- resident worker owns the slot
- resident worker heartbeat is fresh
- broker/server match the command
- slot is not degraded, rejected, broken, rebuilding, stopping, or already running

Slots that do not pass readiness must be marked:

- `DEGRADED`, or
- `REJECTED`

They must not be added to the runtime pool.

The product must not scale by cloning a clean MT5 template directly into user runtime. Scale happens through provisioning gates and `IPC_READY` inventory.

Linux handoff remains blocked while:

```text
IPC_READY_SLOT_COUNT = 0
```

If Python MT5 IPC continues to be unstable for a broker/runtime package, the strategic adapter options are:

- MT5-side bridge
- broker API where available

## 3. Invariants

Runtime isolation is mandatory:

```text
1 account -> 1 deployment -> 1 slot -> 1 terminal64.exe -> 1 resident worker owns MT5
```

Credential flow is mandatory:

```text
PostgreSQL
-> Linux control plane
-> runner command/queue
-> resident worker memory
-> MT5 terminal
```

The Windows runner must not query production PostgreSQL directly for credentials.

Secrets policy:

- do not log password/token/secret
- do not write plaintext password to slot manifests
- do not write plaintext password to reports
- do not store password in broker packages or golden templates

Rejected production gates:

- raw shell `mt5.initialize`
- `prepare_account`
- path-only terminal launch
- click UI / AutoHotkey
- manual slot priming as a scale plan
- verify-worker as runtime slot

## 4. Consequences

User START may return queued, no slot available, or degraded capacity if no `IPC_READY` slot exists.

This is expected and safer than assigning the user to a slot that can fail with an ambiguous MT5 IPC error.

New VPS nodes must be provisioned before they receive user traffic:

```text
broker package installed
verify-worker pass
runtime slot provisioned
IPC_READY pass
START sandbox pass
STOP sandbox pass
soak pass
```

Linux scheduler integration must consume only Windows runner inventory that proves slot readiness.

`-10003` may still occur internally. The product rule is that it must not leak to users as an unclear runtime failure:

```text
slot fails readiness
-> mark DEGRADED/REJECTED
-> keep out of pool
-> scheduler chooses another slot
-> user sees clear capacity/status result
```

## 5. Acceptance Gates

Windows runner may be handed off to Linux only after:

- verify-worker pass
- at least one runtime slot has `ipc_ready=true`
- runtime START sandbox pass
- runtime STOP sandbox pass
- soak pass or explicitly accepted deferred risk
- no password/token/secret leak
- no live order was placed during sandbox gates

If Gate 4, runtime START sandbox, fails:

```text
SAFE_TO_HANDOFF_LINUX = NO
SAFE_TO_SCALE_VPS = NO
```

## 6. Current Status

As of 2026-05-02:

```text
DBGMarkets verify-worker = PASS for routing/ownership work, but not sufficient as runtime source
IPC_READY_SLOT_COUNT = 0
Runtime START sandbox = FAIL/BLOCKED
Known-good DBGMarkets runtime base source = NOT_FOUND
SAFE_TO_HANDOFF_LINUX = NO
SAFE_TO_SCALE_VPS = NO
```

The current blocker is:

```text
DBGMarkets runtime slot has not automatically reached IPC_READY through Python MetaTrader5 IPC.
```

## 7. Next Options

Option A: Continue resident/provisioning worker work until at least one runtime slot reaches `IPC_READY`.

Use this only with fail-fast rules:

- default 1 attempt per slot
- hard max 2 attempts per slot
- default IPC timeout 45 seconds
- hard max IPC timeout 60 seconds
- stop around 1-2 minutes if readiness is not proven
- no repeated clean-slot retries
- no debug loop beyond the agreed timebox
- mark failed slots `DEGRADED/REJECTED`

Option B: Implement MT5-side bridge.

Target direction:

```text
Python worker
-> local per-slot channel
-> MT5 EA/bridge inside terminal
-> MT5 account/trade APIs
```

This avoids relying on Python `MetaTrader5.initialize()` as the terminal attach path.

Option C: Use broker API where available.

This should be evaluated per broker and must preserve:

- account isolation
- risk gates
- audit trail
- idempotency
- no secret leak

## 8. Final Policy

Do not declare the Windows runner ready while:

```text
IPC_READY_SLOT_COUNT = 0
```

Do not scale VPS from clean templates alone.

Do not let MT5 IPC errors become user-facing mystery failures.

The product-grade rule is readiness-first:

```text
prove slot readiness
then assign user
otherwise degrade/reject and choose another slot
```
