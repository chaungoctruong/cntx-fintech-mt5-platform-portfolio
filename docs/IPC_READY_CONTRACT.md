# IPC_READY Contract

`IPC_READY` is the minimum Windows-side proof required before a slot can enter the runtime pool.

This contract exists to enforce the hard ownership invariant:

```text
1 account -> 1 slot -> 1 terminal64.exe -> 1 resident worker owns MT5
```

The worker is the only component allowed to turn credential into an MT5 session for a runtime slot. It receives login/password/server from the secure runtime command path. The source of truth is PostgreSQL through the Linux control plane, not direct DB reads from Windows.

Account verification does not create `IPC_READY`. Verification only proves that the credential can log in and lets Linux store the encrypted account record. Runtime readiness is produced later, inside the selected slot's resident worker, when `START_BOT` or provisioning proves the exact slot terminal can satisfy the checks below.

## Required Proof

A slot can be marked `ipc_ready=true` only by its resident slot worker after:

- the worker acquires `slot_terminal_ipc_lock`
- the worker launches the slot's own `terminal64.exe`
- MT5 is launched in the interactive Windows runner session
- credential is supplied through DPAPI/env/in-memory flow, not persisted as plaintext
- `terminal_info()` succeeds
- `account_info()` succeeds
- `account_info.login == expected_login`
- no order placement occurs

If any of these checks fail, the slot must stay out of the runtime pool.

## What Does Not Count

The following are not product gates:

- raw shell `mt5.initialize`
- short-lived CLI provisioning as the final gate
- `prepare_account`
- path-only terminal launch
- UI click automation
- copying a clean template and assuming IPC readiness

## Manifest And Runtime Truth

`slot_manifest.json` is local evidence, not the only source of truth. START must also check current runner state:

- resident worker owner flag
- resident worker PID
- resident heartbeat freshness
- slot state
- broker/server match
- degraded/rejected flags

If evidence is stale, the slot is `IPC_READY_STALE` and must be rechecked before START.

## Secret Policy

Passwords and tokens must not appear in:

- slot manifest
- reports
- logs
- command arguments
- broker package
- golden template

Only masked login and server may be written for evidence.

## Fail-Fast Policy

For a slot health gate:

- default attempts: 1
- hard max attempts: 2
- default IPC timeout: 45 seconds
- hard max IPC timeout: 60 seconds
- target total gate duration: stop around 1-2 minutes
- repeated `IPC_10003` -> `BLOCKED_RUNTIME_IPC_10003`
- repeated `IPC_10005` -> `BLOCKED_RUNTIME_IPC_10005`
- no infinite retry
- no Linux handoff while `IPC_READY_SLOT_COUNT = 0`

`IPC_10003` is handled as a readiness failure. It must not be papered over by path-only launch, UI clicking, raw shell probes, or assigning the user anyway.

The production path is Python worker/resident-worker code. Command-line wrappers may exist for maintenance, but they are not the production readiness gate.
