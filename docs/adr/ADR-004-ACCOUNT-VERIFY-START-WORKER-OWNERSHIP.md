# ADR-004: Account Verification Does Not Own Runtime MT5

Status: Accepted

Date: 2026-05-02

## Context

The product flow has two separate phases:

```text
User enters MT5 account
-> Linux verifies the account through the Windows verify path
-> Linux stores the verified account credential encrypted in PostgreSQL

User presses START_BOT
-> Linux creates a deployment
-> scheduler selects a sticky Windows slot
-> the slot resident/runtime worker logs in to that slot terminal
-> bot runtime starts only after account checks pass
```

Verification proves the credential is valid. It does not mean a runtime slot is already holding a user MT5 session.

This distinction matters because Python `MetaTrader5` IPC can fail with infrastructure errors such as `-10003` or `-10005` if a worker attaches to the wrong terminal, attaches too early, or uses a slot that has not passed readiness.

## Decision

The official runtime contract is:

```text
1 MT5 account
-> 1 active deployment
-> 1 sticky runtime slot
-> 1 terminal64.exe
-> 1 resident/runtime worker owns MT5
```

When an account is verified:

- Linux records the account as verified only if login succeeds.
- The password is stored encrypted by the control plane.
- No runtime sticky slot is created solely because verification passed.
- No product code may assume the verify terminal is the user's future runtime terminal.

When `START_BOT` is requested:

- Linux validates subscription, account status, bot config, and duplicate deployment state.
- Linux sends the account credential in the runner command path.
- Windows selects only a slot that passes the runtime slot policy.
- The selected worker receives login/password/server in memory from the hydrated command.
- The worker locks and owns the exact slot terminal path.
- The worker uses credential-first MT5 login against that exact terminal.
- `terminal_info()` and `account_info()` must succeed.
- `account_info.login` must equal the expected login before the bot is marked running.

The Windows runner must reject START if the selected slot is not ready.

## Duplicate Deployment Rule

An account may have only one active deployment.

If the same account already has a running deployment, a second START must be rejected or treated as an idempotent replay only when it is the same deployment command.

No product path may run two workers for one account or attach two workers to one terminal.

## IPC Error Policy

The product does not promise that MT5 can never return `-10003` or `-10005`.

The product promise is:

```text
IPC failure
-> bounded retry inside the owning worker
-> exact slot recycle if allowed
-> mark slot DEGRADED/REJECTED after repeated failure
-> keep the slot out of the runtime pool
-> report a clear capacity/status result upstream
```

Raw `-10003` must not leak to the user as an ambiguous bot failure.

## Rejected Practices

- `mt5.initialize()` without an explicit terminal path.
- START using the verify terminal.
- START using a clean seeded slot that is not `ipc_ready`.
- START using a slot owned by a different resident worker.
- Multiple workers attaching to one terminal.
- One worker moving between terminals.
- UI click automation or AutoHotkey as a readiness strategy.
- Treating manual slot priming as a scale plan.

## Consequences

Windows runner capacity is not the number of copied slot folders.

Capacity is:

```text
count(slots where ipc_ready=true or bridge_ready=true, resident owner is fresh, broker/server match, and slot is not degraded)
```

If no slot passes that gate:

```text
SAFE_TO_HANDOFF_LINUX = NO
SAFE_TO_SCALE_VPS = NO
```

This keeps financial execution deterministic: prove readiness first, then assign users.
