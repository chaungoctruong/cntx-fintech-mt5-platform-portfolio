# GsAlgo Backend State API Contract

Status: product contract for Windows runner GsAlgo state.

## Boundary

Windows runner and the GsAlgo bot runtime must not connect directly to
PostgreSQL in product mode. Linux backend remains the control plane and the
PostgreSQL system of record.

GsAlgo strategy logic still runs in Python on Windows. This API stores and
loads strategy state; it does not place broker orders and does not contain
strategy decision logic.

## Endpoint

```text
POST /api/v2/runner/bot-state/gsalgo
```

Authentication uses the existing runner backend API key contract:

```text
X-Backend-Api-Key: <runner key>
Authorization: Bearer <runner key>   # when bearer mode is enabled
```

No MT5 account password, token, or database password may be sent in this API.

## Request Shape

```json
{
  "operation": "store_order_intent",
  "context": {
    "runner_id": "runner-win-01",
    "slot_id": "slot_15",
    "account_id": "143",
    "deployment_id": "93",
    "bot_id": "gsalgo_mt5_bot",
    "schema": "gs_acc_143_dep_93"
  },
  "payload": {}
}
```

The backend should scope all reads/writes by at least:

```text
account_id
deployment_id
bot_id
```

`schema` is a compatibility namespace from the old direct PostgreSQL mode. Linux
may map it to tables, JSONB state, or normalized rows, but Windows must treat
the backend as the only durable state owner.

## Operations

Required P0 operations:

```text
store_candle
has_candle
store_event
has_order_intent
store_order_intent
store_execution
store_pending_entry
close_pending_entry
load_active_pending_entry
store_trade
daily_realized_pnl
consecutive_losses
store_health
```

Boolean operations return:

```json
{ "ok": true, "exists": true }
```

Data operations return:

```json
{ "ok": true, "data": {} }
```

`load_active_pending_entry` should return:

```json
{
  "ok": true,
  "data": {
    "pending_entry": {
      "id": "intent-id",
      "symbol": "XAUUSD.G",
      "side": "BUY",
      "volume": 0.03,
      "signal_time": "2026-05-03T00:00:00+00:00",
      "entry": 4615.0,
      "sl": 4611.0,
      "tp": 4621.0,
      "reason": "entry_retry",
      "max_chase_points": 0.7,
      "created_market_price": 4615.2,
      "status": "WAITING"
    }
  }
}
```

If there is no active pending entry:

```json
{ "ok": true, "data": { "pending_entry": null } }
```

## Failure Contract

Backend should return a non-2xx response or:

```json
{ "ok": false, "error": "backend_state_rejected" }
```

Windows treats backend state failures as runtime failures, not as MT5 failures.
MT5 recovery must not recycle terminals just because backend state API is
missing or unreachable.

## Go-Live Gate

GsAlgo product START is allowed only when:

```text
Windows runtime config has state.mode=backend_api
backend_url is configured
BACKEND_API_KEY is present in environment
Linux implements all P0 operations above
START smoke runs without direct PostgreSQL DSN on Windows
no secret value appears in config/log/report
```
