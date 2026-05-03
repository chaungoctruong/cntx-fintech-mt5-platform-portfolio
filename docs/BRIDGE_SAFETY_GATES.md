# Bridge Safety Gates

Status: Proposed

Date: 2026-05-03

## Safety Principle

The MT5 Bridge Adapter is a terminal-local execution adapter only.

Python worker remains responsible for:

- strategy decisions
- risk model
- account/deployment ownership
- command creation
- idempotency key generation
- audit correlation

The Bridge EA must independently reject unsafe commands. Defense in depth is mandatory.

## Gate Matrix

| Gate | Applies To | Owner | Failure Result |
|---|---|---|---|
| account login match | all commands | Python and EA | reject |
| terminal connected | all commands | EA | reject |
| bridge ready | all commands | EA | reject |
| request schema valid | all commands | EA | reject |
| request not expired | all commands | EA | reject |
| duplicate command/idempotency | mutating commands | Python and EA | reject or replay original |
| dry-run respected | order commands | Python and EA | do not send order |
| symbol allowlist | order commands | Python and EA | reject |
| max lot | order commands | Python and EA | reject |
| live trading gate | real order commands | Python and EA | reject |
| command belongs to deployment | all runtime commands | Python and EA | reject |
| magic/comment correlation | order commands | Python and EA | reject |

## Account Gate

Every command must include:

```json
{
  "account_login_expected": 5205028,
  "server_expected": "DBGMarkets-Live"
}
```

The EA must compare with terminal-local state:

```text
AccountInfoInteger(ACCOUNT_LOGIN)
AccountInfoString(ACCOUNT_SERVER)
TerminalInfoInteger(TERMINAL_CONNECTED)
```

Reject when:

```text
actual_login != account_login_expected
terminal_connected != true
server mismatch when server is available and meaningful
```

Response reason:

```text
account_login_mismatch
terminal_not_connected
server_mismatch
```

## Dry-Run Gate

Default behavior is dry-run.

If `dry_run` is missing:

```text
dry_run=true
```

`PLACE_ORDER_DRY_RUN` must never call an MT5 trade function.

`PLACE_ORDER`, `MODIFY_ORDER`, and `CLOSE_ORDER` must reject unless:

```text
dry_run=false
bridge_live_trading_enabled=true
python_risk_approved=true
```

P0 and P1 must keep `bridge_live_trading_enabled=false`.

## Symbol Allowlist

Every order command must include a symbol.

Python sends:

```json
{
  "risk_policy": {
    "allowed_symbols": ["XAUUSD", "EURUSD"]
  }
}
```

EA rejects when:

```text
symbol not in allowed_symbols
symbol not selected/available in terminal
```

Response reason:

```text
symbol_not_allowed
symbol_unavailable
```

## Max Lot Gate

Every order command must include volume.

Python sends:

```json
{
  "risk_policy": {
    "max_lot": 0.01
  }
}
```

EA rejects when:

```text
volume <= 0
volume > max_lot
volume violates symbol volume min/max/step
```

Response reason:

```text
volume_invalid
volume_exceeds_max_lot
volume_step_invalid
```

## Idempotency Gate

Every mutating command must include:

```text
idempotency_key
command_id
deployment_id
```

The EA maintains a bounded cache:

```text
idempotency_key -> command hash -> response
```

Rules:

- Same key and same command hash: return duplicate/replayed response.
- Same key and different command hash: reject as idempotency conflict.
- Missing key on mutating command: reject.

Response reasons:

```text
duplicate_command
idempotency_conflict
missing_idempotency_key
```

## Deployment Ownership Gate

Every request must include `deployment_id`.

The EA should keep a current bridge context:

```text
slot_id
deployment_id
account_login_expected
bridge_session_id
```

Reject when:

```text
request.deployment_id != bridge_context.deployment_id
```

For warm idle bridge mode, read-only commands may be allowed before deployment binding, but mutating commands must not be allowed.

## Magic And Comment Gate

Order commands must carry traceable identifiers:

```json
{
  "magic": 880001,
  "comment": "dep_123:cmd_20260503_001"
}
```

EA rejects when:

```text
magic missing
comment missing deployment_id or command_id
```

This keeps fills and order events auditable by Python/Linux.

## Bridge Readiness Gate

Bridge-ready means:

```text
EA loaded
heartbeat fresh
protocol version supported
terminal connected
account login matches expected login
no stale fatal bridge error
```

Slot readiness should include:

```json
{
  "runtime_adapter": "mt5_bridge_ea",
  "bridge_ready": true,
  "bridge_heartbeat_fresh": true,
  "bridge_account_login_match": true,
  "terminal_connected": true
}
```

If these are false, `START_BOT` must not report strategy ready.

## Logging Policy

Allowed in logs/reports:

- command id
- trace id
- deployment id
- slot id
- masked login
- server
- symbol
- volume
- status/reason

Forbidden:

- password
- token
- API key
- DPAPI encrypted blob
- raw credential bundle

## P0/P1/P2 Safety Boundary

### P0

Allowed:

- HEARTBEAT
- GET_ACCOUNT
- bridge readiness inventory

Forbidden:

- order send
- order modify
- order close

### P1

Allowed:

- GET_POSITIONS
- GET_ORDERS
- PLACE_ORDER_DRY_RUN

Forbidden:

- real order send
- real modify
- real close

### P2

Allowed only after explicit approval:

- PLACE_ORDER
- MODIFY_ORDER
- CLOSE_ORDER

Required before P2:

- demo-only smoke pass
- risk guard pass
- idempotency tests pass
- duplicate command tests pass
- no secret leak
- STOP cleanup tests pass

## Final Verdict

```text
EA_STRATEGY_LOGIC_ALLOWED = NO
PYTHON_STRATEGY_OWNER = YES
BRIDGE_EXECUTION_ADAPTER_ONLY = YES
REAL_ORDER_IN_MVP = NO
SAFE_TO_PATCH_BRIDGE_P0 = YES
SAFE_TO_HANDOFF_LINUX = NO
SAFE_TO_SCALE_VPS = NO
```
