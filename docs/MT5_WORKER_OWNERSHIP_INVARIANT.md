# MT5 Worker Ownership Invariant

This is a mandatory scale rule for every Windows MT5 runner node.

## Hard Rule

```text
1 active account
-> 1 deployment
-> 1 runtime slot
-> 1 terminal64.exe
-> 1 resident worker owns MT5
```

No product path may attach multiple workers to one terminal.
No product path may move one worker across multiple terminals.
No product path may START a clean slot directly.

## Credential Flow

PostgreSQL remains the source of truth through the Linux control plane. The Windows runner must not query production DB directly.

The production credential flow is:

```text
PostgreSQL source of truth
-> Linux control plane validates and prepares command
-> Redis/runner command delivery
-> Windows resident/runtime worker receives credential in secure runtime payload
-> worker supplies login/password/server to its own MT5 terminal
-> worker validates account_info.login == expected_login
```

Verification is only credential evidence. It must not be treated as runtime slot ownership:

```text
VERIFY_ACCOUNT success
-> Linux stores encrypted credential and account status
-> no runtime slot is bound yet
-> no user MT5 session is assumed to be alive

START_BOT
-> Linux creates deployment and sends credential through the runner command
-> resident/runtime worker logs in to the exact sticky slot terminal
-> worker proves terminal_info and account_info.login match
-> only then can the bot become running
```

Password/token/secret must not be written to:

- slot folder
- broker package
- manifest
- report
- command line
- logs

Runtime payloads may carry the credential only through the approved command/worker path and must be protected from logging, reports, manifests, templates, and slot packaging.

## IPC_10003 Handling

`IPC_10003` must never become a user-facing runtime surprise.

The product rule is:

```text
resident worker connects and proves account_info/login match
-> slot can become IPC_READY or bridge_ready

resident worker cannot prove readiness
-> mark slot DEGRADED/REJECTED
-> do not START user
-> do not handoff Linux
-> do not scale from that slot
```

This rule does not claim MT5 can never produce `-10003`. It guarantees the scheduler must not assign users to a slot unless the worker-owned readiness gate has already passed.

START retry must stay bounded:

```text
first IPC failure
-> shutdown MT5 Python session and retry once within timeout

second repeated IPC failure
-> recycle only the exact slot terminal if policy allows

repeated failure after bounded recovery
-> mark DEGRADED/REJECTED
-> choose another slot or report no safe capacity
```

Never kill every `terminal64.exe` process to recover one slot.

## Scale Rule

VPS scale-out is allowed only with inventory evidence:

- `ipc_ready=true` for Python MT5 IPC adapter, or
- `bridge_ready=true` for MT5-side bridge adapter
- resident worker owner is present
- heartbeat is fresh
- broker/server match
- START/STOP sandbox passed
- soak passed or explicitly accepted as deferred risk

If `IPC_READY_SLOT_COUNT = 0`, then:

```text
SAFE_TO_HANDOFF_LINUX = NO
SAFE_TO_SCALE_VPS = NO
```
