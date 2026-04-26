# Windows Runner Live Bring-Up

Read [AGENTS.md](C:/hethongspider/spider-windows/AGENTS.md), [WINDOWS_RUNNER_CLUSTER_SPEC.md](C:/hethongspider/spider-windows/WINDOWS_RUNNER_CLUSTER_SPEC.md), [ARCHITECTURE_RUNNER.md](C:/hethongspider/spider-windows/ARCHITECTURE_RUNNER.md), and [docs/ARCHITECTURE_BACKEND.md](C:/hethongspider/spider-windows/docs/ARCHITECTURE_BACKEND.md) first.

## Required Env

At minimum the Windows runner needs:

- `NODE_ID`
- `TEMPLATES_ROOT`
- `BACKEND_URL`
- `BACKEND_API_KEY`
- `REDIS_URL` or `BOT_COMMAND_QUEUE_REDIS_URL`

Recommended extras:

- `RUNNER_PROFILE_CLASS`
- `RUNNER_QUEUE_CONSUMERS`
- `RUNNER_COMMAND_EXECUTION_TIMEOUT_SEC`
- `MT5_MAX_INSTANCES`
- `MT5_INSTANCES_DIR`

Current live ops cap on this VPS:

- `MT5_MAX_INSTANCES=15`
- `MAX_SLOTS=15`
- treat this as `max 15 active users/accounts per VPS` because `1 account active = 1 slot`

## Preflight

Run the connectivity script before starting the node:

```powershell
cd C:\hethongspider\spider-windows
python runner\app\check_connectivity.py
```

If you want to verify the backend accepts runner writes too:

```powershell
python runner\app\check_connectivity.py --write-probe
```

The script checks:

- required environment variables
- `TEMPLATES_ROOT` exists
- TCP reachability to Linux backend and Redis
- Redis `PING`
- exact runner queue and stream keys
- backend route reachability for:
  - `GET /api/v2/runner/commands/{command_id}`
  - `GET /api/v2/runner/deployments/{deployment_id}/package`
  - `GET /api/v2/runner/accounts/{account_id}/bundle`
- backend auth using `X-Backend-Api-Key` and optional bearer auth

Important:

- `404` on `/api/v2/runner/*` is a real blocker, not a passing reachability result
- `401/403` means the route exists but auth is wrong or missing

## Bootstrap A New Runner Node

For a new Windows VPS, use the bootstrap tool before starting any runner service:

```powershell
cd C:\hethongspider\spider-windows
python -m runner.tools.bootstrap_node `
  --runner-id runner-win-02 `
  --runner-profile normal `
  --expected-bot XAU-60 `
  --slots 10 `
  --backend-url https://<linux-backend> `
  --templates-root C:\hethongspider\spider-windows\engineer\templates\exness `
  --register `
  --self-check `
  --pretty
```

Keep `BACKEND_API_KEY` and `REDIS_URL` or `BOT_COMMAND_QUEUE_REDIS_URL` in local env or `.env`; do not put secrets in handoff logs. The tool prints only redacted backend/Redis targets and writes a scrubbed artifact:

```text
runner/logs/bootstrap_node_YYYYMMDD_HHMMSS.json
```

The bootstrap flow is read-only except for the optional runner registration POST and the local artifact/slot inventory files. It does not send `START_BOT`, does not send `STOP_BOT`, does not clear Redis or DB state, and does not install/start/restart services.

Linux remains the final authority for whether the runner can receive users. After registration the tool calls:

```text
GET /api/v2/system/runner-readiness/{runner_id}?expected_bot=XAU-60
```

Use `ok`, `safe_to_accept_users`, `blockers`, `slots`, `queues`, and `bot_catalog` from that response as the go/no-go signal.

## Start The Runner

```powershell
cd C:\hethongspider\spider-windows
python -m runner.services.node_control --runner-profile normal
```

What starts:

- local command listener
- local TCP bridge
- per-account local queue
- slot manager
- backend queue consumers
- delivery callback flow
- heartbeat and event publisher

By default the Windows runner does not mirror directly into `mt5:execution:*`.
Those streams are owned by Linux control plane after it accepts runner HTTP callbacks.

## First Live Validation

After startup, verify these in order:

1. Linux backend pushes `START_BOT` into `mt5:runner:{runner_id}:commands`
2. Windows runner posts delivery `dispatched`
3. Windows runner fetches deployment package from Linux backend
4. Slot becomes `PREPARING -> READY -> ACTIVE`
5. Linux backend receives `BOT_STARTED`
6. Linux backend receives `HEARTBEAT`
7. A duplicate `command_id` does not run twice

## Logs And Artifacts

Look here when debugging:

- `runner/logs/`
- `runner/app/storage/slot_registry/`
- `runner/app/storage/active_jobs/`
- `runner/app/storage/execution_requests/`
- `runner/app/storage/execution_responses/`
- `runner/app/storage/execution_snapshots/`

## Safe Rollout Order

1. Start with one runner node.
2. Use one test account and one simple bot.
3. Verify `START_BOT`, `STOP_BOT`, `HEARTBEAT`, and `BOT_STARTED`.
4. Verify one `PLACE_ORDER` path.
5. On this VPS, do not exceed `15` concurrent active users/accounts until a new capacity pass says otherwise.
6. Only then expand to more accounts or heavier bots.

## Known Live Dependencies

- MT5 terminal must exist per slot.
- Broker-specific fill/reject behavior still needs soak testing with real terminals.
- If `BACKEND_API_KEY` is wrong, route reachability may still show `401/403`, which means network is alive but auth is not.
