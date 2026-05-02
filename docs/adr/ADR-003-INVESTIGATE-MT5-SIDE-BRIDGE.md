# ADR-003: Investigate MT5-Side Execution Bridge

Status: Accepted For Design

Date: 2026-05-02

## Context

Python `MetaTrader5` IPC has failed repeatedly on DBGMarkets clean/runtime provisioning attempts with `IPC_10003`. The failure occurs before `terminal_info()` and `account_info()` can be used as product evidence.

For a financial execution platform, an adapter that depends on unstable attach behavior cannot be the only strategic path.

## Decision

Design an MT5-side bridge as the next strategic adapter path.

The bridge runs inside each MT5 terminal, normally as an EA or script service, and exposes a local per-slot channel to the Python worker.

Target direction:

```text
Python worker
-> local per-slot channel
-> MT5 EA/bridge inside terminal
-> MT5 account/trade APIs
-> local response/heartbeat
-> Python worker/runtime events
```

## Design Requirements

- one bridge per MT5 terminal/slot
- no cross-slot sharing
- no UI clicking
- no live orders during MVP dry-run
- account login match before runtime ready
- per-command idempotency key
- symbol allowlist
- risk guard before trade execution
- heartbeat and latency metrics
- no password/token/secret in bridge messages

## Candidate Channels

- file queue under the slot folder
- named pipe
- localhost TCP
- WebSocket
- ZeroMQ only if the deployment environment explicitly allows the dependency

The MVP should prefer the simplest channel that can be implemented, audited, and recovered safely.

## Relationship To Existing Bridge

The repository already has a Python-side execution bridge. That bridge still depends on Python `MetaTrader5` being attached and ready.

The proposed bridge is different: the MT5-side component owns terminal API access from inside MT5, while Python talks to it through local messages.

## Acceptance Direction

A slot becomes bridge-ready only after:

- bridge heartbeat is fresh
- bridge reports expected login/server
- dry-run `GET_ACCOUNT` succeeds
- dry-run `GET_POSITIONS` succeeds
- dry-run order validation rejects or simulates safely
- no secret leak
- no process leak

This ADR does not approve implementation of live order execution. It approves architecture design and MVP planning.
