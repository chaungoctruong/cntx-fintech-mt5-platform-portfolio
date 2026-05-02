# Runner Control Plane And Slot Architecture

This document is the target architecture for CNTx labs MT5 execution. It defines the boundary between the Linux control plane, Redis queues, Windows runner nodes, MT5 slots, bot workers, sticky slot policy, and parking account behavior.

See also [docs/adr/ADR-004-ACCOUNT-VERIFY-START-WORKER-OWNERSHIP.md](C:/hatang/docs/adr/ADR-004-ACCOUNT-VERIFY-START-WORKER-OWNERSHIP.md) for the accepted rule that account verification stores credential evidence, while `START_BOT` is the only phase that binds a user account to a runtime slot.

## System Topology

```text
[ User / Mini App / Telegram ]
             |
             v
+----------------------------------------------+
| Linux Control Plane (backend_ai)             |
|----------------------------------------------|
| - Auth / User / Subscription / Billing       |
| - Bot Catalog / Bot Config                   |
| - Account Registry                           |
| - Scheduler / Deployment Manager             |
| - Risk / Audit / Event Store                 |
| - Public API / Mini App BFF                  |
+----------------------------------------------+
             |
             | publish jobs / commands
             v
+----------------------------------------------+
| Redis                                        |
|----------------------------------------------|
| - mt5:runner:{runner_id}:verification        |
| - mt5:runner:{runner_id}:commands            |
| - account queues / processing queues         |
+----------------------------------------------+
             |
             | Windows runner pulls jobs
             v
+--------------------------------------------------------------+
| Windows VPS Runner Node                                      |
|--------------------------------------------------------------|
| - runner manager                                             |
| - slot manager                                               |
| - warm guard / recovery                                      |
| - interactive Session 2                                      |
| - local execution workers                                    |
| - heartbeat / events / callback                              |
+--------------------------------------------------------------+
   |             |             |             |             |
   v             v             v             v             v
+--------+   +--------+   +--------+   ...  +--------+   +--------+
| slot01 |   | slot02 |   | slot03 |        | slot14 |   | slot15 |
| MT5    |   | MT5    |   | MT5    |        | MT5    |   | MT5    |
| acc A  |   | acc B  |   | acc C  |        | warm   |   | warm   |
| bot A  |   | bot B  |   | bot C  |        | free   |   | free   |
+--------+   +--------+   +--------+        +--------+   +--------+
             |
             | callback result / heartbeat / events
             v
+----------------------------------------------+
| Linux Internal Runner API                    |
|----------------------------------------------|
| - /api/v2/runner/account-verifications/result|
| - /api/v2/runner/heartbeat                   |
| - /api/v2/runner/events                      |
| - /api/v2/runner/commands/{id}/delivery      |
+----------------------------------------------+
```

## Non-Negotiable Boundaries

- Linux `backend_ai` is the control plane. It owns auth, users, subscriptions, billing, bot catalog, bot config, account registry, scheduler, deployment management, risk, audit, event storage, public API, and Mini App BFF.
- Linux does not directly start, verify, stop, or drive MT5 terminals on Windows.
- Linux publishes jobs and commands to Redis per runner.
- Windows runner nodes pull jobs from Redis and execute them locally.
- MT5 must run in the interactive Windows user session, currently Session 2.
- NSSM/service code may run watchdog, node control, queue consumers, heartbeat, and orchestration, but must not directly launch `terminal64.exe`.
- Each slot is isolated. Failure in one slot must not take down the runner or other slots.

## Runner Capacity Model

- One Windows VPS runner owns 15 warm MT5 slots.
- One Windows VPS accepts at most 10 active user bots.
- Remaining slots are buffer capacity for verification, recovery, isolated slot restart, and warm spare capacity.
- One Linux backend can coordinate multiple Windows VPS runner nodes.
- Scale by adding runner nodes, not by weakening slot isolation.

## Slot Contract

One slot maps to exactly:

- one MT5 terminal path
- one account when active
- one bot worker/process when active
- one isolated local runtime state

The active bot worker owns the slot lifecycle from account context to bot runtime:

- receives the account login/password/server from the hydrated `START_BOT` payload
- takes the per-slot terminal lock
- prepares/attaches the exact slot MT5 terminal path
- performs credential-first `mt5.initialize(path=terminal_path, login=..., password=..., server=..., portable=True)`, `mt5.login`, `account_info`, and broker readiness checks
- verifies `account_info.login == expected_login` before reporting runtime ready
- hosts the inline execution bridge and then runs the selected bot package

Verification success is not runtime ownership. A verified account means Linux may store the encrypted credential and allow a later deployment; it does not mean a runtime terminal is holding the user's session.

For this Windows runner, runtime MT5 terminals may be kept always-on as a warm pool, but idle bot workers are not. Warm terminal count is not user capacity. Capacity is the count of slots that are resident-owned, fresh, broker/server matched, and `ipc_ready=true` or `bridge_ready=true`. `START_BOT` attaches a per-slot worker to the selected terminal and logs in the user account from the hydrated runtime command. `STOP_BOT` stops the worker process tree and clears active runtime artifacts, while preserving only the exact per-slot terminal process when warm policy allows. The template terminal is separate and remains online for account verification.

One active account maps to exactly:

- one runner
- one slot
- one active bot worker

Example:

```text
account_id=27
   |
   v
runner-win-01 / slot-03

Next start for account_id=27
   |
   v
reuse runner-win-01 / slot-03 when sticky policy allows
```

## Slot Selection Rules

The scheduler and Windows runner must enforce these rules consistently:

- If a slot is sticky for the target account, prefer reusing that slot.
- If a slot is sticky for another account, do not select it.
- If a slot is degraded, broken, verifying, active, stopping, or otherwise busy, do not select it.
- If a slot has no sticky account and no active account, it may be selected when healthy.
- Parking state never makes a slot unavailable to a real user account.
- Any mismatch such as `sticky_account_id != null` with `available_for_new_account=true` must resolve in favor of sticky ownership.

## Parking Account Rules

Parking exists only to keep MT5 warm and avoid the `Open an Account` wizard.

Parking account behavior:

- `parking_login` is operational warm metadata only.
- Parking must not set `sticky_account_id`.
- Parking must not set `active_account_id`.
- Parking must not be treated as a user account.
- Parking must not trade.
- Parking credentials must come from local env/secret only.
- Parking passwords must not be logged, committed, or written to handoff docs.

Valid free parked slot:

```text
slot-03
   |
   +-- sticky_account_id = null
   +-- active_account_id = null
   +-- parking_login = 415572012
   +-- state = READY / WARM

=> parking keeps MT5 warm
=> parking is not the slot owner
```

When a real user account verifies or starts:

```text
slot-03
   |
   +-- sticky_account_id = user account
   +-- active_account_id = user account when bot is running
   +-- parking yields the slot
```

When the user stops the bot:

- `active_account_id` is cleared.
- `sticky_account_id` stays with the real user account if sticky reuse policy requires it.
- Parking must never overwrite the real sticky owner.
- On always-on runner slots, the MT5 terminal process remains alive after stop; only the worker/runtime is removed.

## Verification Flow

```text
POST /api/v2/accounts/verify
         |
         v
Linux scheduler chooses healthy runner
         |
         v
Redis -> mt5:runner:{runner_id}:verification
         |
         v
Windows runner pulls verification job
         |
         v
Dedicated template verification worker (interactive MT5 session)
         |
         |-- use MT5 template terminal
         |-- mt5.initialize(path=...)
         |-- login/account_info/terminal_info
         |
         v
Result callback -> Linux
         |
         v
Verification completed / failed
```

Verification must not use local-only shortcuts when product readiness is being proven. The canonical path is Linux API -> Redis -> Windows pull -> Session 2 worker -> Linux callback.

Verification is template-first: it checks whether the user-provided account can log in before a bot runtime slot is allocated. With `RUNNER_TEMPLATE_VERIFICATION_NO_KILL=1`, the template worker takes a per-terminal lock, attaches to the existing template MT5, and must not kill or rebuild it during verification. A successful verification does not create sticky slot ownership. The runtime slot is selected later during `START_BOT`.

On success, Linux stores the account credential encrypted in PostgreSQL and marks the account verified. On failure, Linux must not keep a usable account credential. Windows verification must not be treated as a held MT5 user session.

## Start Bot Flow

```text
User starts bot
   |
   v
Linux backend_ai
   |
   |-- validate subscription / verified account / bot config
   |-- reject duplicate active deployment for the same account
   |-- scheduler chooses runner + sticky IPC_READY slot
   |
   v
Redis -> mt5:runner:{runner_id}:commands
   |
   v
Windows runner pulls command
   |
   |-- start per-slot bot worker
   |-- worker locks and attaches exact slot MT5 terminal
   |-- worker logs in account from login/password/server in the command
   |-- worker verifies terminal_info and account_info.login match
   |-- worker loads bot config and hosts inline execution bridge
   |
   v
ACTIVE
```

The Mini App should see `ACTIVE` only after Windows has attached the correct MT5 slot, started the correct bot worker, verified the expected account, and sent the result/event callback.

If the worker hits repeated MT5 IPC errors such as `-10003` or `-10005`, the slot must be marked `DEGRADED` or `REJECTED` and kept out of the user pool. The raw IPC error must not become an ambiguous user-facing bot failure.

## Stop Bot Flow

```text
STOP_BOT
   |
   v
Linux backend_ai
   |
   v
Redis -> mt5:runner:{runner_id}:commands
   |
   v
Windows runner pulls command
   |
   |-- stop bot worker
   |-- clear active binding
   |-- keep MT5 warm when policy allows
   |
   v
Slot returns to READY / WARM
```

Stop must not clear another account's sticky reservation. Stop must not convert parking into sticky ownership.

## Slot States

Canonical operational states:

- `EMPTY`
- `WARMING`
- `READY`
- `VERIFYING`
- `ACTIVE`
- `STOPPING`
- `DEGRADED`
- `RECOVERING`
- `BROKEN`

Implementation may keep compatibility aliases, but external behavior must preserve these meanings:

- `READY` / `WARM`: terminal is available and healthy.
- `VERIFYING`: verification is in progress and the slot is not selectable for other work.
- `ACTIVE`: one real account and one bot worker are running.
- `DEGRADED`: slot must be skipped by scheduler until repaired and probed.
- `BROKEN`: slot requires recovery/rebuild and must not be selected.

## Callback Contract

Windows runner reports back to Linux through internal runner APIs:

- `POST /api/v2/runner/account-verifications/result`
- `POST /api/v2/runner/heartbeat`
- `POST /api/v2/runner/events`
- `POST /api/v2/runner/commands/{id}/delivery`

Callbacks must include enough correlation to tie every event back to:

- runner id
- slot id
- account id
- deployment id or verification job id
- command id or trace id

## Production Invariants

- One backend Linux coordinates many Windows VPS runners.
- One VPS has 15 warm MT5 slots.
- One VPS runs at most 10 active user bots.
- One slot equals one MT5 terminal.
- One active slot equals one account.
- One active account equals one bot worker.
- Sticky slots are reused only by the owning account.
- Sticky slots owned by another account are rejected.
- Degraded and busy slots are skipped.
- Parking keeps MT5 warm but is never ownership.
- Session 0 never launches MT5 terminals directly.

## Implementation Checklist

Before changing scheduler, runner, verification, start/stop, parking, or recovery code:

- Confirm Linux remains control-plane only.
- Confirm all product commands go through Redis runner queues.
- Confirm Windows runner pulls and executes locally.
- Confirm `terminal64.exe` launch/repair happens only in the interactive MT5 session.
- Confirm sticky slot mismatch rejects fail closed.
- Confirm degraded/busy slots cannot be selected.
- Confirm parking does not set sticky or active ownership.
- Confirm verification uses canonical Linux -> Redis -> Windows -> callback path for product readiness.
- Confirm START_BOT is not run until verification passes through the canonical path.
- Confirm slot-level recovery cannot disrupt unrelated slots.
