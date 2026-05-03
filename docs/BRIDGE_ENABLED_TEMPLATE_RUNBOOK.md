# Bridge-Enabled Template Runbook

Status: Draft

Date: 2026-05-03

## Goal

Create a sanitized MT5 template that already has `SpiderBridgeAdapter` compiled and attached to a chart, so a cloned slot can start MT5 and produce a bridge heartbeat without manual UI work.

This is required for automated go-live. If the bridge still needs manual attach, the runner must report:

```text
NEEDS_BRIDGE_ENABLED_TEMPLATE=YES
GO_LIVE_READY=NO
```

## Boundaries

- Python remains the strategy/runtime owner.
- The MQL5 EA is a thin Bridge Adapter only.
- The template must not contain real user credentials.
- The template must not contain `Config\accounts.dat`.
- The template must not place real orders.
- Do not use AutoHotkey or UI click automation.
- Do not use Python `MetaTrader5.initialize()` as the runtime bridge gate.

## Template Build Steps

1. Start from a sanitized broker package, for example:

```text
C:\hatang\ops\mt5_product_package\releases\mt5-runtime-template-dbgmarkets-v20260502_083527\template
```

The automated builder covers steps 2 through 4 and creates a timestamped workspace:

```powershell
powershell -ExecutionPolicy Bypass -File .\runner\tools\build_bridge_enabled_template.ps1 -Broker DBGMarkets
```

The builder must end with:

```text
BRIDGE_TEMPLATE_CREATED=YES
BRIDGE_SOURCE_DURABLE=YES
BRIDGE_COMPILED=YES
BRIDGE_ATTACHED_RUNNING=MANUAL_REQUIRED
SAFE_TO_GO_LIVE=NO
```

`MANUAL_REQUIRED` is expected at this stage because the builder must not click MT5 UI or attach the EA automatically.

2. Clone it into a dedicated bridge-template workspace, not into live slots:

```text
C:\hatang\engineer\bridge_templates\dbgmarkets_bridge_enabled_v<timestamp>
```

3. Copy the bridge source:

```text
mt5_bridge\MQL5\Experts\SpiderBridgeAdapter\SpiderBridgeAdapter.mq5
```

to:

```text
<template>\MQL5\Experts\SpiderBridgeAdapter\SpiderBridgeAdapter.mq5
```

4. Compile with that template's `MetaEditor64.exe`.

Expected output:

```text
<template>\MQL5\Experts\SpiderBridgeAdapter\SpiderBridgeAdapter.ex5
```

5. Launch the template terminal in portable mode:

```powershell
<template>\terminal64.exe /portable /nobanner
```

6. Manually attach `SpiderBridgeAdapter` to one chart.

Recommended inputs:

```text
InpSlotId=template_bridge
InpBridgeRoot=bridge
InpAllowedSymbols=XAUUSD
InpMaxLot=0.01
InpTimerSec=1
```

7. Save the chart/profile/template state using MT5's native profile/template features.

8. Confirm heartbeat appears:

```text
<template>\MQL5\Files\bridge\heartbeat\bridge_status.json
```

9. Close the template terminal cleanly by human action.

10. Sanitize the template before cloning:

- remove `Config\accounts.dat`
- remove account-numbered cache folders
- remove logs that contain account evidence
- keep broker server cache only if needed
- keep `SpiderBridgeAdapter.ex5`
- keep the chart/profile needed to auto-load the Bridge EA

## Clone Verification

For every cloned slot:

1. Check `terminal64.exe` exists.
2. Check `SpiderBridgeAdapter.ex5` exists.
3. Check bridge folders exist:

```text
MQL5\Files\bridge\inbox
MQL5\Files\bridge\outbox
MQL5\Files\bridge\heartbeat
MQL5\Files\bridge\processed
MQL5\Files\bridge\failed
```

4. Launch the cloned terminal in portable mode.
5. Do not click or attach manually.
6. Wait for heartbeat.
7. Run `runner\tools\go_live_preflight.ps1`.

## Acceptance

A bridge-enabled template is accepted only when a fresh clone can produce:

```text
BRIDGE_HEARTBEAT=PASS
GET_ACCOUNT=PASS
PLACE_ORDER_DRY_RUN=PASS
REAL_ORDER_PLACED=NO
PYTHON_MT5_IPC_USED=NO
```

If a human still has to attach the EA after clone launch:

```text
BRIDGE_ATTACHED_RUNNING=MANUAL_REQUIRED
NEEDS_BRIDGE_ENABLED_TEMPLATE=YES
GO_LIVE_READY=NO
```
