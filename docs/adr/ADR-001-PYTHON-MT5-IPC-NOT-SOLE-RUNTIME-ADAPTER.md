# ADR-001: Python MetaTrader5 IPC Is Not Accepted As The Sole Runtime Adapter Without IPC_READY

Status: Accepted

Date: 2026-05-02

## Context

The Windows runner currently uses the Python `MetaTrader5` package for MT5 terminal attach, account checks, and runtime execution adapter behavior.

Maintenance testing confirmed:

- dirty credential modal risk is guarded
- broker/package mismatch is guarded
- worker-owned lifecycle is implemented
- resident worker skeleton exists
- seeded clean DBGMarkets slots repeatedly fail `IPC_10003`
- no DBGMarkets runtime slot has local evidence of `terminal_info OK`, `account_info OK`, and `account_info.login == expected`

The repeated failure mode is:

```text
terminal64.exe launches
credential-first terminal bootstrap is attempted
Python MetaTrader5 initialize waits for IPC pipe
IPC pipe does not answer
-> IPC_10003
```

This is not acceptable as a probabilistic production gate for financial infrastructure.

## Decision

Python `MetaTrader5` IPC must not be treated as the only runtime adapter unless a slot has passed the Windows `IPC_READY` contract.

`START_BOT` must reject any slot where:

- `ipc_ready != true`
- resident worker owner is missing
- resident worker heartbeat is stale
- broker/server do not match
- slot is degraded, rejected, broken, rebuilding, stopping, or already running

No Linux handoff or VPS scale-out is allowed while `IPC_READY_SLOT_COUNT = 0`.

## Consequences

- Clean MT5 packages remain useful only as source material.
- Clean seeded slots are not runtime-ready by default.
- Runtime assignment must use only slots that passed `IPC_READY`.
- Repeated `IPC_10003` or `IPC_10005` marks the slot `DEGRADED` or `REJECTED`.
- The product needs a strategic adapter path that does not depend on Python attach behavior.

## Non-Goals

- This ADR does not remove Python `MetaTrader5` support.
- This ADR does not approve live trading tests.
- This ADR does not change Linux backend behavior.
- This ADR does not permit UI clicking, AutoHotkey, or manual slot priming as a scale plan.

## Follow-Up

Design an MT5-side execution bridge that runs inside the terminal and communicates with the Python worker through a local channel.
