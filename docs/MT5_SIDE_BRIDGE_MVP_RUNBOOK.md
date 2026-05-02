# MT5-Side Bridge MVP Runbook

This runbook is the product path when Python `MetaTrader5.initialize()` is not reliable enough for runtime scale.

## Product Rule

The bridge path keeps the same isolation invariant:

```text
1 account -> 1 deployment -> 1 slot -> 1 terminal64.exe -> 1 worker owns the slot channel
```

The difference is the MT5 API boundary:

```text
Python worker
-> slot-local file queue
-> CNTxMT5Bridge EA inside MT5
-> MQL5 account/position/order APIs
```

Python does not need `MetaTrader5.initialize()` for bridge health or read-only state checks.

## MVP Scope

Allowed in MVP:

- `HEARTBEAT`
- `GET_ACCOUNT`
- `GET_POSITIONS`
- `GET_ORDERS`
- `VALIDATE_ORDER`

Rejected in MVP:

- `PLACE_ORDER`
- `MODIFY_ORDER`
- `CLOSE_ORDER`

Live order execution requires a later explicit live-trading gate.

## Per-Slot Folder

The bridge files live inside the slot terminal's MQL5 file sandbox:

```text
slot_xx\MQL5\Files\CNTxBridge\
  requests\
  processing\
  responses\
  deadletter\
  heartbeat.json
```

The EA and Python client use atomic write/rename semantics. No password, token, or secret is allowed in bridge payloads.

## Readiness Gate

A slot can be marked `bridge_ready=true` only after:

- MT5 terminal is open in the interactive Windows session
- `CNTxMT5Bridge` EA is loaded in that slot terminal
- `heartbeat.json` is fresh
- `GET_ACCOUNT` returns the expected login
- `GET_ACCOUNT` returns the expected server
- `GET_POSITIONS` returns successfully
- `GET_ORDERS` returns successfully
- no live order was placed

`ipc_ready=false` is acceptable only when:

```text
runtime_adapter = mt5_side_bridge
bridge_ready = true
bridge heartbeat is fresh
broker/server/login match
slot is not degraded/rejected/broken
```

## Start Policy

`START_BOT` may use a bridge slot only if the selected runtime adapter is `mt5_side_bridge`.

If no slot has either:

- `ipc_ready=true` for Python MT5 IPC, or
- `bridge_ready=true` for MT5-side bridge,

then:

```text
SAFE_TO_HANDOFF_LINUX = NO
SAFE_TO_SCALE_VPS = NO
```

