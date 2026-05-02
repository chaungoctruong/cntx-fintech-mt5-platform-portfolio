# Slot State Machine

This document defines the Windows runner slot lifecycle for resident MT5 runtime ownership.

## Normal Runtime Path

```text
CREATED
-> SEEDED
-> RESIDENT_STARTING
-> TERMINAL_LAUNCHED
-> IPC_CHECKING
-> IPC_READY
-> WARM_IDLE
-> RESERVED
-> RUNNING
-> STOPPING
-> WARM_IDLE
```

`IPC_READY` is not a template property. It is an observed runtime state produced by the resident worker after MT5 terminal, IPC, and account checks pass in the interactive runner session.

## Failure Path

```text
TERMINAL_LAUNCHED -> DEGRADED
IPC_CHECKING -> DEGRADED
DEGRADED -> REBUILDING -> SEEDED
```

Repeated `IPC_10003` or `IPC_10005` means the slot is not eligible for runtime assignment. After two bounded attempts, the worker marks the slot `DEGRADED` or `REJECTED` and stops retrying that gate.

## State Meaning

- `CREATED`: slot record exists but is not seeded.
- `SEEDED`: slot folder was created from a broker package; `ipc_ready=false`.
- `RESIDENT_STARTING`: resident worker owns the slot and is starting MT5 lifecycle.
- `TERMINAL_LAUNCHED`: terminal was launched by the resident worker.
- `IPC_CHECKING`: resident worker is running bounded MT5 IPC/account health checks.
- `IPC_READY`: terminal, IPC, and account login match passed.
- `WARM_IDLE`: slot remains warm and available for START.
- `RESERVED`: slot is selected for a START command and should not be assigned twice.
- `RUNNING`: strategy/runtime is active for the bound account.
- `STOPPING`: STOP is in progress.
- `DEGRADED`: slot failed health or IPC gate and must not be selected.
- `REBUILDING`: slot is being rebuilt from broker package.

## START Eligibility

START may select only a slot where all are true:

- state is `IPC_READY` or `WARM_IDLE`
- `ipc_ready=true`
- `resident_worker_owner=true`
- resident worker heartbeat is fresh
- broker/server match the request
- slot is not degraded, rejected, broken, stopping, or already running

The Linux control plane may request work, but the Windows runner remains the authority for whether a local slot is eligible.
