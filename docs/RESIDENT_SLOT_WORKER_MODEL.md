# Resident Slot Worker Model

Windows runner does not scale MT5 by cloning a clean slot and hoping Python IPC attaches.

The runtime unit is:

```text
1 slot folder
1 terminal64.exe
1 resident slot worker
1 IPC ownership lock
```

The resident worker owns the slot from provisioning through warm idle runtime. `START_BOT` must use a slot already owned by a resident worker and already marked `ipc_ready=true`.

## Mandatory Ownership Invariant

The scale invariant is non-negotiable:

```text
1 active account -> 1 deployment -> 1 slot -> 1 terminal64.exe -> 1 resident worker owns MT5
```

The worker receives runtime credential from the control-plane command path, whose source of truth is PostgreSQL. Windows runner does not query production DB directly and must not persist plaintext password into the slot.

Credential flow:

```text
PostgreSQL -> Linux control plane -> runner command/queue -> resident worker memory -> MT5 terminal
```

If the resident worker cannot prove `terminal_info`, `account_info`, and `account_info.login == expected_login`, the slot is not usable. The slot must be marked `DEGRADED` or `REJECTED`; it must not be assigned to a user.

## Rules

- Do not use raw shell `mt5.initialize` as a product gate.
- Do not use short-lived CLI provisioning as the final IPC_READY gate.
- Do not click MT5 UI or use AutoHotkey.
- Do not place orders during provisioning.
- Do not log password, token, or secret.
- Do not use verify-worker directories as runtime slots.
- Do not use live user slots as golden templates.
- Do not bypass the resident worker ownership gate to avoid `IPC_10003`.
- Do not let a user START on a slot that has not already passed the worker-owned readiness gate.

## Lifecycle

```text
CREATED -> SEEDED -> RESIDENT_STARTING -> TERMINAL_LAUNCHED
-> IPC_CHECKING -> IPC_READY -> WARM_IDLE -> RESERVED -> RUNNING
-> STOPPING -> WARM_IDLE
```

Failure path:

```text
IPC_CHECKING -> DEGRADED
TERMINAL_LAUNCHED -> DEGRADED
DEGRADED -> REBUILDING -> SEEDED
```

## Product Contract

`START_BOT` must reject a slot unless all are true:

- `ipc_ready=true`
- `resident_worker_owner=true`
- resident worker heartbeat is fresh
- broker/server match the request
- slot is not degraded, rejected, broken, active, stopping, or rebuilding

This keeps Linux handoff safe: Linux may see inventory, but Windows is still the execution authority for slot readiness.

The product promise is not that MT5 can never emit `-10003`; the promise is that a user is never assigned to a slot where that failure has not already been contained by the resident worker gate.
