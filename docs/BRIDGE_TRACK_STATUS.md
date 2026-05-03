# Bridge Track Status

Status: `LOCKED_FALLBACK`

Date: 2026-05-03

## Current Position

```text
PRIMARY_RUNTIME_PATH = PYTHON_WORKER
BRIDGE_STATUS = LOCKED_FALLBACK
BRIDGE_PRODUCTION_READY = NO
BRIDGE_GO_LIVE_READY = NO
SAFE_TO_HANDOFF_LINUX_FROM_BRIDGE = NO
SAFE_TO_SCALE_VPS_FROM_BRIDGE = NO
```

The MT5 Bridge Adapter remains a fallback/strategic adapter path. It is not the
primary runtime path and must not be treated as production-ready.

Python remains the strategy/runtime owner. The MQL5 Bridge Adapter, if resumed
later, remains a thin MT5-side adapter only. It must not contain strategy logic or
autonomous trading decisions.

## Promotion Gates

Bridge cannot be used for go-live until all of these pass:

```text
HEARTBEAT = PASS
GET_ACCOUNT = PASS
PLACE_ORDER_DRY_RUN = PASS
NO_REAL_ORDER = YES
SECRET_SCAN = PASS
START_STOP_SANDBOX = PASS
USER_APPROVAL_TO_PROMOTE = YES
```

## What Not To Do

- Do not delete Bridge code or docs as deprecated.
- Do not deploy Bridge to new runtime slots.
- Do not attach Bridge to live/user terminals.
- Do not START/STOP live users for Bridge testing.
- Do not place real orders.
- Do not use Python MT5 IPC failure as permission to promote Bridge.
- Do not claim Bridge production-ready from compile success alone.
- Do not move strategy logic into MQL5/EA.
- Do not modify Linux backend for Bridge handoff yet.

## When To Resume

Resume Bridge work only when explicitly approved by the user and only from the next
safe gate:

```text
bridge-enabled template
-> heartbeat proof
-> GET_ACCOUNT proof
-> PLACE_ORDER_DRY_RUN proof
-> no-order/start-stop sandbox
-> secret scan
-> user promotion approval
```

Until then, the safe next engineering path is primary Python worker validation and
smoke testing.
