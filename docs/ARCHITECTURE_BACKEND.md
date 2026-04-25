# Linux Backend Control Plane Contract

Read [AGENTS.md](C:/hethongspider/spider-windows/AGENTS.md), [WINDOWS_RUNNER_CLUSTER_SPEC.md](C:/hethongspider/spider-windows/WINDOWS_RUNNER_CLUSTER_SPEC.md), and [ARCHITECTURE_RUNNER.md](C:/hethongspider/spider-windows/ARCHITECTURE_RUNNER.md) first.

## Role Split

- Linux backend is the control plane only.
- Windows runner is the execution plane only.
- Bot logic stays inside Python or C++ workers on Windows slots.
- MT5 remains the execution adapter.
- Persistent business state belongs in PostgreSQL.
- Redis is used for queues, streams, and ephemeral coordination.

## Shared Contracts

Canonical schema files in this repo:

- [runner/schemas/commands.py](C:/hethongspider/spider-windows/runner/schemas/commands.py)
- [runner/schemas/events.py](C:/hethongspider/spider-windows/runner/schemas/events.py)
- [runner/schemas/examples.py](C:/hethongspider/spider-windows/runner/schemas/examples.py)

Runner integrations must not drift from these models.

## Redis Keys

Linux backend writes or consumes these keys:

- `mt5:runner:{runner_id}:commands`
- `mt5:runner:{runner_id}:verification`
- `mt5:execution:commands`
- `mt5:execution:events`

Windows runner consumes the per-runner queues and calls the runner HTTP endpoints.
Linux control plane owns `mt5:execution:commands` and `mt5:execution:events`.
Windows runner does not need to publish directly to those streams in the normal live path.

## Internal Runner API

Linux backend exposes the runner-facing endpoints below:

- `GET /api/v2/runner/accounts/{account_id}/bundle`
- `GET /api/v2/runner/deployments/{deployment_id}/package`
- `GET /api/v2/runner/commands/{command_id}`
- `POST /api/v2/runner/commands/{command_id}/delivery`
- `POST /api/v2/runner/account-verifications/result`
- `POST /api/v2/runner/heartbeat`
- `POST /api/v2/runner/events`

Auth header used by the live backend:

- `X-Backend-Api-Key: <BACKEND_API_KEY>`
- `Authorization: Bearer <BACKEND_API_KEY>` is also accepted

## Delivery Lifecycle

Command delivery state must follow this exact flow:

- `queued`
- `dispatched`
- `acknowledged` or `failed`

Windows runner treats `command_id` as the idempotency key and replays the final delivery state for duplicate commands instead of executing twice.

## Start Flow

1. Linux backend enqueues `START_BOT` to `mt5:runner:{runner_id}:commands`.
2. Windows runner reads the command and marks delivery as `dispatched`.
3. Windows runner hydrates runtime state from `GET /api/v2/runner/deployments/{deployment_id}/package`.
4. Slot manager allocates or reuses the sticky slot.
5. Runtime launcher starts the Python or C++ worker plus the MT5 adapter worker.
6. Runner publishes `BOT_STARTED`, `HEARTBEAT`, `SLOT_STATE_CHANGED`, and execution events upstream.
7. Delivery is updated to `acknowledged` or `failed`.

## Verification Flow

1. Linux backend enqueues verification jobs to `mt5:runner:{runner_id}:verification`.
2. Windows runner fetches the account bundle from `GET /api/v2/runner/accounts/{account_id}/bundle`.
3. Runner verifies MT5 login/session locally on the assigned runner.
4. Runner posts the result to `POST /api/v2/runner/account-verifications/result`.

## Security Rules

- Do not put plaintext MT5 credentials into Redis queues.
- Do not log plaintext MT5 credentials.
- Hydrate credentials from backend bundle or package endpoints only when the runner needs them locally.

## Durable Backend Data

The Linux backend owns durable state in PostgreSQL, including:

- deployments
- commands
- events
- account bindings
- node health
- execution audit
- position snapshots

Windows runner keeps only operational cache, slot state, and local execution artifacts.
