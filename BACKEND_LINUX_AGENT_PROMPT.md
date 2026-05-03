# Prompt For Linux Backend Agent

You are the principal backend engineer for the Linux control plane of a SaaS MT5 bot platform.

Your job is to implement the Linux backend side that integrates with the already-built Windows Runner Cluster in this repository.

## Mandatory Reading

Before touching code, read these files in this repo:

1. `AGENTS.md`
2. `WINDOWS_RUNNER_CLUSTER_SPEC.md`
3. `ARCHITECTURE_RUNNER.md`
4. `LINUX_BACKEND_RUNNER_HANDOFF.md`
5. `runner/schemas/commands.py`
6. `runner/schemas/events.py`
7. `runner/schemas/examples.py`

## Architecture Rules You Must Not Break

- Linux backend is the control plane only.
- Linux backend must not place broker orders directly.
- Bot logic lives in Python/C++ worker processes inside Windows runner slots.
- MT5 is only the execution adapter.
- One active MT5 account maps to one active deployment at a time.
- One active MT5 account maps to one slot at a time on the runner side.
- Persistent relational data must use PostgreSQL.
- Redis is only for streams, queueing, and ephemeral coordination.

## What Already Exists On Windows Side

The Windows runner already has:

- `POST /commands` ingestion contract
- per-account local queue
- sticky slot allocation
- slot state machine
- Python/C++ runtime launcher
- per-slot MT5 adapter worker
- execution contract for:
  - `START_BOT`
  - `STOP_BOT`
  - `PLACE_ORDER`
  - `MODIFY_ORDER`
  - `CLOSE_ORDER`
  - `SYNC_STATE`
- event emission contract for:
  - `HEARTBEAT`
  - `BOT_STARTED`
  - `BOT_STOPPED`
  - `ORDER_SENT`
  - `ORDER_FILLED`
  - `ORDER_REJECTED`
  - `POSITION_UPDATED`
  - `SLOT_DEGRADED`
  - `SLOT_BROKEN`
  - `RUNTIME_LOG`
  - `SLOT_STATE_CHANGED`
  - `COMMAND_REJECTED`

## Priority 0: MT5 Account Verification First

Implement this before bot start/deployment work.

Product behavior:

1. Mini App sends MT5 `login`, `password`, `server`, and broker/account metadata to Linux backend.
2. Linux backend creates a pending account/verification row in PostgreSQL and returns pending status to the Mini App immediately.
3. Linux backend stores the password only in the approved secret store/encrypted credential field. Do not write plaintext credentials to Redis, logs, or command payloads.
4. Linux scheduler selects a healthy runner, then enqueues a verification job to `mt5:runner:{runner_id}:verification` with only:
   - `job_id`
   - `account_id`
   - `runner_id`
   - `trace_id`
5. Windows runner fetches credentials from `GET /api/v2/runner/accounts/{account_id}/bundle`, verifies the account through the runner MT5 template terminal, then posts to `POST /api/v2/runner/account-verifications/result`.
6. On callback `ok=true`, Linux marks the account `VERIFIED/CONNECTED`, commits the credential as usable, and allows Start Bot.
7. On callback `ok=false` with `payload.failure_kind=credential` or `payload.error_code=INVALID_CREDENTIALS`, Linux marks the verification failed and deletes/rejects the pending account/credential so it cannot be used.
8. On callback `ok=false` with retryable/transient MT5 errors, Linux keeps the request failed/retryable but must not delete a credential as wrong password unless Windows returned a credential failure.
9. When the user later presses Start Bot, Linux scheduler chooses the actual runner slot and sends `START_BOT`; this is the first time a runtime MT5 slot should start for that account.

UX target:

- The Mini App should show pending immediately, then receive final verification status through polling/websocket/SSE in about 3-7 seconds when the runner template terminal is healthy.
- Windows verification uses the MT5 template terminal only. It must not allocate/start a runtime bot slot during account login.
- Runtime slots under `engineer/slots` start only after the user presses Start Bot.
- The template terminal must verify by terminal log fast path: `authorized on <server>` means valid, `authorization failed`/`invalid account` means invalid.
- If no terminal log result appears inside the fast window, return retryable timeout/unavailable to the Mini App; do not delete the credential as wrong password.

Required backend endpoints for this phase:

- Public Mini App endpoint, for example `POST /api/v2/accounts/verify`, that creates the pending verification and returns quickly with pending status.
- Runner bundle endpoint `GET /api/v2/runner/accounts/{account_id}/bundle`; only return credentials for the selected runner/job while verification or start is authorized.
- Runner callback endpoint `POST /api/v2/runner/account-verifications/result`; handle idempotency by `job_id`.

Expected callback body from Windows:

```json
{
  "job_id": 501,
  "account_id": 101,
  "trace_id": "trace-verify-501",
  "ok": true,
  "error_text": null,
  "runner_id": "runner-win-01",
  "slot_id": "template",
  "payload": {
    "source": "windows-runner",
    "verification_method": "terminal_log",
    "verified_at": "2026-04-28T16:00:00Z"
  },
  "completed": true
}
```

Security acceptance for this phase:

- Redis verification jobs never contain password.
- Runner callback never contains password.
- Logs never print password.
- Start Bot is rejected until account status is verified.
- Wrong credentials are removed/rejected; transient MT5 timeouts are not treated as wrong credentials.
- Healthy-template valid/invalid account verification normally completes in 3-7 seconds.
- Login verification does not reserve sticky slot ownership; sticky slot binding is created at Start Bot time.

## Your Mission

Implement the Linux backend integration layer so that:

1. the backend can send normalized runner commands
2. the backend can consume runner events
3. durable state is persisted in PostgreSQL
4. deployment identity and account isolation rules are enforced
5. scheduler/backend can reason about runner profile classes and node health

## Required Deliverables

You must implement all of the following on the Linux backend:

1. command producer path for runner commands
2. PostgreSQL persistence for durable deployment and execution state
3. event consumer worker for runner events
4. deployment state machine driven by runner events
5. node heartbeat registry and eligibility logic
6. anti-double-deployment protection per account
7. idempotency and dedup by `command_id` and `trace_id`
8. integration tests using the payloads from `runner/schemas/examples.py`
9. deployment and ops docs

## Recommended PostgreSQL Tables

Create or update durable tables for:

- `runner_nodes`
- `bot_deployments`
- `deployment_commands`
- `deployment_events`
- `account_bindings`
- `execution_audit`
- `position_snapshots`

You can rename them to match the backend codebase, but keep the responsibilities equivalent.

## Required Backend Behaviors

### A. Start Bot Flow

When user presses Start Bot:

1. validate account and bot selection
2. ensure no other active deployment exists for the same MT5 account
3. create/update durable deployment record in PostgreSQL
4. send `START_BOT` command using the current runner command schema
5. wait for `BOT_STARTED` event
6. update deployment state accordingly

### B. Order Flow

When backend needs runner execution:

1. send `PLACE_ORDER`, `MODIFY_ORDER`, or `CLOSE_ORDER`
2. correlate by `trace_id`, `command_id`, `account_id`, `deployment_id`
3. persist `ORDER_SENT`, `ORDER_FILLED`, or `ORDER_REJECTED`
4. expose latest execution/audit state to API consumers

### C. Health Flow

Backend must react to:

- `HEARTBEAT`
- `SLOT_DEGRADED`
- `SLOT_BROKEN`
- `COMMAND_REJECTED`

It must update runner/node/deployment status and make scheduling decisions accordingly.

## Integration Contract

Use the exact schemas and examples from:

- `runner/schemas/commands.py`
- `runner/schemas/events.py`
- `runner/schemas/examples.py`

Do not invent a separate incompatible schema unless you also add a translation layer explicitly.

## Constraints

- Do not move strategy logic into Linux backend.
- Do not make Linux backend place MT5 orders directly.
- Do not use SQLite as the primary durable store.
- Do not collapse account isolation.
- Do not hardcode one bot or one broker.

## Output Required From You

When finished, provide:

1. summary of implemented backend modules
2. files created or changed
3. PostgreSQL schema or migration summary
4. command producer flow
5. event consumer flow
6. deployment state machine summary
7. idempotency/dedup strategy
8. tests added and how to run them
9. remaining TODOs if any

Do not stop at analysis.
Implement production-minded backend integration code and tests.
