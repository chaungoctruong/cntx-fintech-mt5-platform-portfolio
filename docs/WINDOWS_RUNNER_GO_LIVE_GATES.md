# Windows Runner Go-Live Gates

Status: Draft gate contract

Date: 2026-05-03

## Purpose

This document defines the required Windows runner preflight gates before a VPS, runner node, or MT5 slot can accept users in limited go-live mode.

The rule is intentionally strict:

```text
Any failed gate => GO_LIVE_READY=NO
Any manual attach required => GO_LIVE_READY=NO
Any secret leak => GO_LIVE_READY=NO
Any real order during dry-run => CRITICAL FAIL
```

Linux remains the control plane. Python remains the strategy/runtime owner. MT5 and the MQL5 Bridge Adapter are execution adapter layers only.

## Gate 1 - Host Health

Required checks:

- current Windows user/session is the expected runner user/session
- Python `.venv` is present and runnable
- terminal can run in the interactive Windows session
- runner/NSSM service status is acceptable when an exact service name is configured
- firewall/defender posture is not weakened by the preflight
- disk/RAM/CPU are acceptable for the target slot count

The preflight must not run broad system-wide service/task scans unless an exact service or task is explicitly configured.

## Gate 2 - Broker Package / Slot Health

Required checks:

- broker package or slot folder exists
- `terminal64.exe` exists
- `MetaEditor64.exe` exists when bridge compile validation is required
- no `Config/accounts.dat` in sanitized templates
- no dirty credential pattern:

```text
Login nonzero + Server present + Password empty + AutoConnect=1
```

- no active `provisioning_login.ini`
- no active job for this slot
- no verify-worker marker on runtime bridge slots
- no plaintext secret in bridge folders or active job artifacts

## Gate 3 - Bridge Deployment

Required checks:

- `SpiderBridgeAdapter.mq5` exists in the target slot/template
- `SpiderBridgeAdapter.ex5` exists for runtime execution
- source checksum is known or source file hash matches the expected master source
- bridge folders exist:

```text
MQL5\Files\bridge\inbox
MQL5\Files\bridge\outbox
MQL5\Files\bridge\heartbeat
MQL5\Files\bridge\processed
MQL5\Files\bridge\failed
```

## Gate 4 - Bridge Runtime

Required checks:

- MT5 terminal for the exact slot is running, or is launched by a bounded preflight path
- Bridge EA heartbeat file exists
- heartbeat file is fresh

If heartbeat is missing:

```text
BRIDGE_HEARTBEAT=FAIL
BLOCKER=BRIDGE_NOT_ATTACHED
GO_LIVE_READY=NO
```

No UI click automation is allowed.

## Gate 5 - Bridge Account

Required checks:

- `GET_ACCOUNT` returns a structured response
- `account_login_expected` matches if an expected login is provided
- server/broker matches when available

If no expected login is provided, account match is `SKIPPED`, but go-live must remain `NO` because the slot has not proven it is attached to the intended account.

## Gate 6 - Bridge Dry-Run Order

Required checks:

- `PLACE_ORDER_DRY_RUN` returns a simulated result
- `REAL_ORDER_PLACED=NO`
- no real-order API is used in the P0 bridge test path

P0 bridge preflight must not implement or call `PLACE_ORDER`.

## Gate 7 - Verify Worker Smoke

Required checks before real limited go-live:

- broker-specific verify route is available
- verification worker can validate a demo account through the approved verify lane
- no password/token/secret appears in logs or reports

This gate must not call production API/DB/Redis from the Windows preflight unless the user explicitly switches to a controlled integration run.

## Gate 8 - Runtime Start/Stop Smoke

Required checks before real limited go-live:

- dry-run/no-order runtime mode
- Python worker remains strategy/runtime owner
- bridge readiness/account match is used instead of Python MT5 IPC for DBGMarkets bridge slots
- START succeeds in sandbox
- STOP succeeds
- terminal remains warm when policy requires it
- no real order

If START/STOP smoke is skipped, go-live remains `NO`.

## Gate 9 - Secret Scan

Required checks:

- no plaintext password/token/secret in active job artifacts
- no plaintext secret in bridge request/response/heartbeat folders
- runtime active job uses `credential_ref` when credentials are needed
- temp secret cleanup has passed in prior P1 validation

Reports must never print secret values.

## Gate 10 - Final Inventory

Required exported fields:

```text
runner_id
broker
slot_path
runtime_adapter
bridge_ready_slots
degraded_slots
verify_worker_paths
accepting_users=false by default
```

Only a full pass may produce:

```text
GO_LIVE_READY=YES
```

Even then, `ACCEPTING_USERS` remains `false` until a human explicitly enables the runner in the control plane.

## Minimal Limited Go-Live Pass

The minimum bridge-based limited go-live evidence is:

```text
HOST_HEALTH=PASS
SLOT_HEALTH=PASS
BRIDGE_DEPLOYED=PASS
BRIDGE_HEARTBEAT=PASS
GET_ACCOUNT=PASS
ACCOUNT_LOGIN_MATCH=PASS
PLACE_ORDER_DRY_RUN=PASS
VERIFY_WORKER_SMOKE=PASS
START_STOP_SMOKE=PASS
SECRET_SCAN=PASS
REAL_ORDER_PLACED=NO
PYTHON_MT5_IPC_USED=NO
GO_LIVE_READY=YES
ACCEPTING_USERS=false
```
