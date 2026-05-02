# MT5-Side Execution Bridge Design

## Goal

Provide a production-grade fallback or replacement for Python `MetaTrader5` IPC when `mt5.initialize()` is not reliable enough for runtime scale.

The bridge moves the MT5 API boundary into the terminal:

```text
Python runtime worker
-> per-slot local bridge channel
-> MT5 EA/bridge running inside the same terminal
-> MT5 account/order/position API
```

The Python worker no longer needs `MetaTrader5.initialize()` to operate the terminal in the bridge path.

## Non-Goals

- no Linux backend work in MVP
- no real order placement in MVP
- no UI clicking or AutoHotkey
- no shared bridge across slots
- no password/token/secret in bridge payloads
- no weakening of `1 account = 1 slot = 1 terminal = 1 worker owns MT5`

## Slot Ownership

Each runtime slot owns:

- one MT5 terminal
- one bridge EA instance
- one Python worker
- one local request channel
- one local response channel
- one heartbeat file or stream

The slot manifest gets new evidence:

```json
{
  "bridge_ready": true,
  "bridge_type": "mt5_ea_file_queue",
  "bridge_heartbeat_at": 0,
  "bridge_account_login_match": true,
  "bridge_server": "DBGMarkets-Live",
  "ipc_ready": false,
  "runtime_adapter": "mt5_side_bridge"
}
```

`ipc_ready=false` may be acceptable only if the selected runtime adapter is the MT5-side bridge and the bridge readiness gate passes.

## Command Schema

Every command must include:

- `schema_version`
- `slot_id`
- `command_id`
- `idempotency_key`
- `command_type`
- `created_at`
- `expires_at`
- `dry_run`
- `account_login_expected`
- `server_expected`
- `payload`

Command types:

- `HEARTBEAT`
- `GET_ACCOUNT`
- `GET_POSITIONS`
- `GET_ORDERS`
- `VALIDATE_ORDER`
- `PLACE_ORDER`
- `MODIFY_ORDER`
- `CLOSE_ORDER`

MVP allows only:

- `HEARTBEAT`
- `GET_ACCOUNT`
- `GET_POSITIONS`
- `GET_ORDERS`
- `VALIDATE_ORDER`

`PLACE_ORDER`, `MODIFY_ORDER`, and `CLOSE_ORDER` must reject unless an explicit later live-trading gate enables them.

## Response Schema

Every response must include:

- `schema_version`
- `slot_id`
- `command_id`
- `idempotency_key`
- `accepted`
- `reason`
- `account_login`
- `server`
- `created_at`
- `processed_at`
- `latency_ms`
- `payload`
- `error_code`

Sensitive fields are not allowed.

## Channel Options

### File Queue MVP

Use per-slot folders:

```text
slot_xx\\bridge\\requests\\
slot_xx\\bridge\\processing\\
slot_xx\\bridge\\responses\\
slot_xx\\bridge\\heartbeat.json
slot_xx\\bridge\\deadletter\\
```

Pros:

- simple to audit
- no new service port
- easy to quarantine
- works with current file-bridge patterns

Cons:

- higher latency than socket
- requires careful atomic rename and expiry handling

### Named Pipe

Pros:

- local-only
- lower latency
- good ownership semantics

Cons:

- more complex MQL5 implementation and recovery

### Localhost TCP/WebSocket

Pros:

- easier external tooling
- better streaming heartbeat

Cons:

- requires port management and firewall policy

## Safety Gates

Bridge MVP must enforce:

- expected account login match
- expected server match
- symbol allowlist
- max volume
- no live order in dry-run
- idempotency key replay protection
- command expiry
- per-slot lock
- command result audit
- no secret fields

## Observability

Record per slot:

- bridge heartbeat age
- command latency p50/p95
- accepted/rejected count
- last error code
- account login match
- terminal trade allowed
- EA loaded status
- deadletter count

## Risk Comparison

| Area | Python MetaTrader5 IPC | MT5-Side Bridge |
|---|---|---|
| Attach risk | High on affected slots | Lower because code runs inside terminal |
| First-run layer | Can block IPC | Bridge starts after terminal loads EA |
| Account check | Python `account_info()` | MQL5 account API |
| Runtime latency | Low when attached | File queue moderate, socket lower |
| Complexity | Lower | Higher |
| Scale confidence | Only after IPC_READY | After bridge_ready and soak |
| Operational recovery | Recycle terminal/slot | Restart EA/terminal/slot |

## MVP Patch Plan

P0 Design and Guard:

- add `bridge_ready` metadata and slot inventory fields
- add runtime adapter enum: `python_mt5_ipc`, `mt5_side_bridge`
- keep START rejecting unless selected adapter readiness is proven
- document that Python IPC remains disabled for DBGMarkets runtime until IPC_READY exists

P1 File Queue Bridge Prototype:

- add shared JSON schema docs
- add Python file-queue client
- add MQL5 EA bridge skeleton under a package folder
- implement `HEARTBEAT`, `GET_ACCOUNT`, `GET_POSITIONS`, `GET_ORDERS`, `VALIDATE_ORDER`
- add dry-run tests with fixture responses

P2 Sandbox Terminal Test:

- install EA bridge into one sandbox slot
- no live orders
- verify heartbeat
- verify expected login/server
- verify `GET_ACCOUNT` and `GET_POSITIONS`
- mark `bridge_ready=true`

P3 Runtime START Sandbox:

- START with adapter `mt5_side_bridge`
- strategy reads state through bridge
- order commands remain dry-run rejected/simulated
- STOP leaves terminal warm if healthy

## Acceptance Gates

- `bridge_ready=true`
- account login match
- server match
- heartbeat fresh
- dry-run `GET_ACCOUNT` PASS
- dry-run `GET_POSITIONS` PASS
- dry-run order validation PASS without real order
- no secret leak
- no process leak
- START sandbox PASS
- STOP sandbox PASS
- soak PASS

Until these pass:

```text
SAFE_TO_HANDOFF_LINUX = NO
SAFE_TO_SCALE_VPS = NO
```
