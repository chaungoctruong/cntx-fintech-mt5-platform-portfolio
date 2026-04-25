# Linux Backend Runner Handoff

Read [AGENTS.md](C:/hethongspider/spider-windows/AGENTS.md), [WINDOWS_RUNNER_CLUSTER_SPEC.md](C:/hethongspider/spider-windows/WINDOWS_RUNNER_CLUSTER_SPEC.md), and [ARCHITECTURE_RUNNER.md](C:/hethongspider/spider-windows/ARCHITECTURE_RUNNER.md) first.

## Current Windows Runner Status

The Windows execution plane is implemented and tested locally for:

- command ingest over HTTP `/commands`
- local TCP bridge and per-account queue
- sticky slot allocation
- slot state machine
- bot runtime launch for Python and C++
- per-slot MT5 adapter worker
- execution bridge for `PLACE_ORDER`, `MODIFY_ORDER`, `CLOSE_ORDER`, `SYNC_STATE`
- event publishing to Redis streams
- state sync, heartbeat, and runtime log correlation
- per-runner Redis queue consumption for commands and account verification
- command delivery lifecycle callbacks to `/api/v2/runner/commands/{command_id}/delivery`
- deployment package hydration from `/api/v2/runner/deployments/{deployment_id}/package`
- backend event and heartbeat callbacks to `/api/v2/runner/events` and `/api/v2/runner/heartbeat`
- local idempotency by `command_id` and `event_id`

Current limitation:

- live Linux backend integration code is implemented, but the current local environment is still not configured yet
- `BACKEND_URL`, `BACKEND_API_KEY`, and Redis writer URLs are still empty locally
- live broker soak testing is still pending

## What Linux Backend Must Do

The Linux backend is the control plane only.
It must not place broker orders directly.

Required backend responsibilities:

1. Persist durable data in PostgreSQL:
- account registry
- bot deployment records
- runner node records
- deployment lifecycle state
- execution audit history
- correlated order/fill/reject events
- slot binding snapshots if needed for control-plane visibility

2. Send normalized commands to Windows runner:
- `START_BOT`
- `STOP_BOT`
- `PLACE_ORDER`
- `MODIFY_ORDER`
- `CLOSE_ORDER`
- `SYNC_STATE`

3. Consume normalized events from Windows runner:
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

4. Maintain runner node heartbeat and eligibility:
- mark node alive/dead
- expose available node inventory to scheduler
- enforce profile compatibility `light/normal/heavy`

5. Enforce deployment identity rules:
- one active deployment per MT5 account
- one active account per slot at a time
- reject duplicate active deployment attempts clearly

## Windows Runner Ingress

Current runner ingress entrypoint:

- HTTP `POST /commands`
- default bind from [node_control.py](C:/hethongspider/spider-windows/runner/services/node_control.py):
  - host `127.0.0.1`
  - port `8811`

Typical deployment expectation:

- Linux backend does not call broker directly
- Linux backend either:
  - sends command to a Windows-side gateway reachable by network, or
  - pushes to a writer Redis stream that a Windows-side gateway consumes and then forwards to `RunnerManager`

For the current repo, the most direct contract is the JSON payload accepted by `RunnerCommand`.

## Redis Event Path

Windows runner publishes upstream through Redis using:

- `REDIS_URL` or `BOT_COMMAND_QUEUE_REDIS_URL`
- event stream key default: `stream:mt5:events`

Backend Linux must:

- consume this stream reliably
- persist important events to PostgreSQL
- update deployment state machines and audit trails
- deduplicate by `command_id`, `trace_id`, and runner correlation where needed

## Required Env Contract

Windows side needs:

- `NODE_ID`
- `TEMPLATES_ROOT`
- `BACKEND_URL`
- `BACKEND_API_KEY`
- `REDIS_URL` or `BOT_COMMAND_QUEUE_REDIS_URL`

Linux backend must provide and document:

- runner registration URL
- auth key semantics
- Redis writer endpoint
- event consumption worker config

## Command And Event Examples

Canonical examples are now available in code:

- [examples.py](C:/hethongspider/spider-windows/runner/schemas/examples.py)

That file exposes:

- sample command payloads
- sample event payloads
- one bundled `contract_examples()` export

Backend Linux should use those payloads as the authoritative integration examples for this stage.

## PostgreSQL Guidance

Persistent state belongs in PostgreSQL, not Redis:

- `runner_nodes`
- `bot_deployments`
- `deployment_commands`
- `deployment_events`
- `account_bindings`
- `position_snapshots`
- `execution_audit`

Redis is only for streams/queueing/ephemeral coordination.

## Suggested Backend Deliverables

1. `RunnerCommand` producer path from deployment service to runner channel
2. event consumer worker that stores runner events into PostgreSQL
3. node heartbeat registry and scheduler visibility
4. deployment state machine that reacts to runner events
5. REST or internal API for Mini App state polling
6. command retry, dedup, and idempotency rules
7. integration tests using the examples from `runner/schemas/examples.py`

## Important Acceptance For Backend Team

Backend work should be considered ready when:

- it can send a valid `START_BOT`
- it can consume and persist `BOT_STARTED`
- it can send `PLACE_ORDER`
- it can consume and persist `ORDER_FILLED` or `ORDER_REJECTED`
- it can handle `HEARTBEAT`, `SLOT_DEGRADED`, and `SLOT_BROKEN`
- it keeps one active deployment per account
- it stores durable state in PostgreSQL
