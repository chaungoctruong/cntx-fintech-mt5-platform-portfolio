# Runner Bridge Package

Status: `LOCKED_FALLBACK`

This package contains Python file-queue helpers for the MT5 Bridge Adapter track.
It is not the active production runtime path.

Primary runtime path:

```text
PYTHON_WORKER
```

Bridge status:

```text
LOCKED_FALLBACK
```

Rules for future agents:

- Do not treat this package as production-active.
- Do not bypass the primary Python worker runtime.
- Do not add strategy logic here.
- Do not carry passwords in bridge files.
- Do not use Python MT5 IPC in this bridge client.
- Do not add real-order commands without a separately approved promotion phase.
- Do not deploy or attach Bridge broadly from this package.

Promotion still requires:

```text
HEARTBEAT = PASS
GET_ACCOUNT = PASS
PLACE_ORDER_DRY_RUN = PASS
NO_REAL_ORDER = YES
SECRET_SCAN = PASS
START_STOP_SANDBOX = PASS
USER_APPROVAL_TO_PROMOTE = YES
```
