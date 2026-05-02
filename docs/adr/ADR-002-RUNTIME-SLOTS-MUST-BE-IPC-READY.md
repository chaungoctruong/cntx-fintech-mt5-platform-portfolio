# ADR-002: Runtime Slots Must Be IPC_READY Before Scheduler Assignment

Status: Accepted

Date: 2026-05-02

## Context

The Windows runner must preserve strict execution isolation:

```text
1 active account -> 1 deployment -> 1 slot -> 1 terminal64.exe -> 1 worker owns MT5
```

Testing showed that a clean slot can be secure and broker-correct while still not being Python IPC-ready. Therefore, a clean slot cannot be used as an execution slot until it proves runtime readiness.

## Decision

A slot is eligible for runtime pool assignment only when:

- state is `IPC_READY` or `WARM_IDLE`
- `ipc_ready=true`
- resident worker owns the slot
- resident worker heartbeat is fresh
- broker/server match the command
- last healthcheck is fresh enough for the local policy
- the slot is not marked `DEGRADED`, `REJECTED`, or `BROKEN`

The local Windows runner is the final authority for slot readiness. Linux may request work, but Windows must reject unsafe slots.

## Required Evidence

`ipc_ready=true` can be written only after:

- `terminal_info()` is available through the accepted runtime adapter
- `account_info()` is available
- `account_info.login == expected_login`
- no real order is placed during provisioning
- no password/token/secret is written to logs or manifests

## Rejected Practices

- assigning a user to a clean seeded slot
- using verify-worker as runtime slot
- using live user slot as golden source
- retrying IPC forever
- cloning a degraded slot
- handoff to Linux with zero IPC-ready slots

## Consequences

Slot inventory exposed to Linux must include `ipc_ready`, state, broker, server, resident worker status, and health timestamp. Slots that fail the gate remain local-only evidence and must not enter the runtime pool.
