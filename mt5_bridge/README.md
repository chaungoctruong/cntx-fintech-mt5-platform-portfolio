# MT5 Bridge Adapter

Status: `LOCKED_FALLBACK`

This folder contains the MT5-side Bridge Adapter P0 artifacts.

The Bridge Adapter is:

- a technical adapter only
- not a strategy EA
- not the active production runtime path
- not approved for broad deployment
- not approved for live/user slots

Python remains the primary strategy/runtime owner. MQL5 must not own entries,
exits, DCA, SMC, EMA, basket logic, or autonomous trade decisions.

Do not deploy or attach this bridge broadly until these gates pass and the user
explicitly approves promotion:

```text
HEARTBEAT = PASS
GET_ACCOUNT = PASS
PLACE_ORDER_DRY_RUN = PASS
NO_REAL_ORDER = YES
SECRET_SCAN = PASS
START_STOP_SANDBOX = PASS
USER_APPROVAL_TO_PROMOTE = YES
```

Current verdict:

```text
PRIMARY_RUNTIME_PATH = PYTHON_WORKER
BRIDGE_STATUS = LOCKED_FALLBACK
BRIDGE_PRODUCTION_READY = NO
SAFE_TO_HANDOFF_LINUX = NO
SAFE_TO_SCALE_VPS = NO
```
