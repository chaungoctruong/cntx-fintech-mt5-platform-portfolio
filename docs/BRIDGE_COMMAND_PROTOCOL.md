# Bridge Command Protocol

Status: Proposed

Date: 2026-05-03

## Purpose

This protocol defines the local command contract between the Windows Python worker and the minimal MQL5 Bridge EA running inside a specific MT5 slot terminal.

Python remains the strategy and risk owner. The Bridge EA is only an execution adapter.

## Transport

MVP transport: file queue JSON.

Canonical P0 per-slot folders:

```text
C:\hatang\engineer\slots\<slot_id>\bridge\
  inbox/
  outbox/
  heartbeat/
  processed/
  failed/
```

File names should include enough correlation:

```text
inbox/<created_ms>_<command_id>.json
outbox/<command_id>.json
heartbeat/bridge_status.json
processed/<created_ms>_<command_id>.json
failed/<created_ms>_<command_id>.json
```

Writers must use atomic write and rename:

```text
write *.tmp
fsync or flush when practical
rename to *.json
```

If a standard MT5 build restricts EA file access to the terminal file sandbox, use:

```text
C:\hatang\engineer\slots\<slot_id>\MQL5\Files\bridge\
  inbox/
  outbox/
  heartbeat/
  processed/
  failed/
```

In that mode the EA input remains `InpBridgeRoot=bridge`, and the Python dry-run tool must be pointed at the same physical path with `--bridge-root`.

## Common Request Envelope

```json
{
  "schema_version": 1,
  "command_id": "cmd_20260503_001",
  "trace_id": "trace_abc",
  "deployment_id": "dep_123",
  "account_id": "acct_115",
  "slot_id": "slot_01",
  "command_type": "GET_ACCOUNT",
  "idempotency_key": "dep_123:cmd_20260503_001",
  "account_login_expected": 12345678,
  "server_expected": "DBGMarkets-Live",
  "dry_run": true,
  "created_at": "2026-05-03T00:00:00Z",
  "expires_at": "2026-05-03T00:00:05Z",
  "timeout_ms": 5000,
  "risk_policy": {
    "allowed_symbols": ["XAUUSD"],
    "max_lot": 0.01,
    "allow_live_trading": false
  },
  "payload": {}
}
```

Rules:

- `command_id` is globally unique enough for local slot audit.
- `idempotency_key` is mandatory for every mutating command.
- `dry_run` is mandatory and defaults to true if missing.
- Passwords, tokens, API keys, and DPAPI material are forbidden.
- `account_login_expected` is mandatory for all commands.
- `deployment_id` is mandatory for START-owned runtime commands.
- `timeout_ms` must be bounded by the Python worker.

## Common Response Envelope

```json
{
  "schema_version": 1,
  "command_id": "cmd_20260503_001",
  "trace_id": "trace_abc",
  "deployment_id": "dep_123",
  "slot_id": "slot_01",
  "command_type": "GET_ACCOUNT",
  "accepted": true,
  "status": "OK",
  "reason": "",
  "processed_at": "2026-05-03T00:00:01Z",
  "account_login": 12345678,
  "server": "DBGMarkets-Live",
  "terminal_connected": true,
  "bridge_ready": true,
  "payload": {}
}
```

Error responses must be structured:

```json
{
  "accepted": false,
  "status": "REJECTED",
  "reason": "account_login_mismatch",
  "payload": {
    "expected_login_present": true,
    "actual_login_present": true
  }
}
```

Reports may mask login, but bridge files can carry numeric login for local validation. They must not carry passwords.

## Commands

### HEARTBEAT

Direction: EA to Python through heartbeat file.

Purpose: advertise bridge liveness.

Heartbeat payload:

```json
{
  "schema_version": 1,
  "slot_id": "slot_01",
  "bridge_id": "mt5_bridge_slot_01",
  "bridge_version": "0.1.0",
  "protocol_version": 1,
  "terminal_connected": true,
  "trade_allowed": false,
  "account_login": 12345678,
  "server": "DBGMarkets-Live",
  "last_seen_at": "2026-05-03T00:00:00Z"
}
```

### GET_ACCOUNT

Purpose: prove active terminal account and connection state.

Request payload:

```json
{}
```

Response payload:

```json
{
  "account_login": 12345678,
  "server": "DBGMarkets-Live",
  "company": "DBGMarkets",
  "currency": "USD",
  "balance": 10000.0,
  "equity": 10000.0,
  "margin": 0.0,
  "terminal_connected": true,
  "trade_allowed": false
}
```

### GET_POSITIONS

Purpose: read open positions.

Response payload:

```json
{
  "positions": [
    {
      "ticket": 123456,
      "symbol": "XAUUSD",
      "type": "BUY",
      "volume": 0.01,
      "price_open": 2300.0,
      "sl": 0.0,
      "tp": 0.0,
      "profit": 0.0,
      "magic": 880001,
      "comment": "dep_123"
    }
  ]
}
```

### GET_ORDERS

Purpose: read pending orders.

Response payload:

```json
{
  "orders": []
}
```

### PLACE_ORDER_DRY_RUN

Purpose: validate command shape and bridge safety gates without sending an MT5 order.

Request payload:

```json
{
  "symbol": "XAUUSD",
  "side": "BUY",
  "order_type": "MARKET",
  "volume": 0.01,
  "price": 0.0,
  "sl": 0.0,
  "tp": 0.0,
  "magic": 880001,
  "comment": "dep_123:cmd_20260503_001"
}
```

Response payload:

```json
{
  "would_send": true,
  "validated_symbol": "XAUUSD",
  "validated_volume": 0.01,
  "risk_gate": "PASS"
}
```

### PLACE_ORDER

Purpose: send an explicit Python-approved order.

Required:

- `dry_run=false`
- Python risk guard approval attached
- account login match
- symbol allowlist pass
- max lot pass
- duplicate command reject pass
- bridge live-trading gate enabled

This command is not in P0.

### MODIFY_ORDER

Purpose: modify an existing position/order by ticket.

Required payload:

```json
{
  "ticket": 123456,
  "sl": 2290.0,
  "tp": 2320.0
}
```

This command is not in P0.

### CLOSE_ORDER

Purpose: close an existing position by ticket.

Required payload:

```json
{
  "ticket": 123456,
  "volume": 0.01
}
```

This command is not in P0.

## Status Codes

| Status | Meaning |
|---|---|
| `OK` | command processed successfully |
| `REJECTED` | command understood but blocked by a safety gate |
| `DUPLICATE` | idempotency key already processed |
| `TIMEOUT` | request expired or response missed deadline |
| `BAD_REQUEST` | missing required fields or unsupported schema |
| `BRIDGE_NOT_READY` | EA is loaded but not ready for commands |
| `TERMINAL_NOT_CONNECTED` | terminal is offline/disconnected |
| `ACCOUNT_MISMATCH` | actual login does not match expected login |
| `UNSUPPORTED_COMMAND` | command type is not implemented |

## Idempotency

The Bridge EA must maintain a bounded local idempotency cache:

```text
idempotency_key -> response summary
```

For duplicate mutating commands:

- return `DUPLICATE`
- do not execute again
- replay the original response when possible

For read commands:

- duplicate handling may return fresh state
- response must still include the original `command_id`

## Timeout And Cleanup

Python worker owns command timeout policy.

The EA must reject expired requests:

```text
now > expires_at -> REJECTED reason=request_expired
```

Cleanup policy:

- `processed/` kept for short local audit TTL.
- `failed/` kept for debugging TTL.
- heartbeat file overwritten in place or atomically replaced.
- no file may contain password/token/secret material.

## MVP Acceptance

P0 protocol is accepted when:

- Python can write `GET_ACCOUNT` and receive a valid response.
- EA heartbeat is fresh.
- account login matches expected login.
- malformed request returns `BAD_REQUEST`.
- duplicate dry-run command is deterministic.
- no secret appears in bridge folders.
