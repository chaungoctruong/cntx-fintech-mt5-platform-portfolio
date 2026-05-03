# MT5 Auto-Recovery Sandbox

This guide is only for the Windows runner cluster under `C:\hatang`.

Do not use it against:

- the separate bot-test system
- the leaderboard system
- any MT5 terminal that is not owned by `C:\hatang\engineer\slots\slot_*`

## Purpose

Safely validate that the cluster path can:

1. detect MT5 terminal failure
2. recycle terminal + adapter + worker for the same deployment
3. return the slot to a healthy running state

## Safety Rules

- use a dedicated sandbox account/deployment only
- choose one slot that belongs to the runner cluster
- verify the terminal path is under `C:\hatang\engineer\slots\slot_*`
- never kill a terminal outside the runner-owned slot root

The helper script enforces the last rule.

## Probe Script

Use:

- [mt5_recovery_probe.py](C:/hatang/runner/app/mt5_recovery_probe.py)
- [sandbox_recovery_flow.py](C:/hatang/runner/tools/sandbox_recovery_flow.py)

### Inspect Only

```powershell
cd C:\hatang
python runner\app\mt5_recovery_probe.py --slot-id slot-01 --inspect-only --pretty
```

This prints:

- slot registry state
- active job metadata for that slot
- MT5 liveness report

## Recommended Sandbox Flow

1. Start one sandbox deployment on a known slot.
2. Wait until the slot is `ACTIVE` and heartbeat/state sync are normal.
3. Inspect first:

```powershell
python runner\app\mt5_recovery_probe.py --slot-id slot-01 --inspect-only --pretty
```

4. If the slot is really the sandbox slot, run the destructive probe:

```powershell
python runner\app\mt5_recovery_probe.py --slot-id slot-01 --kill-terminal --require-active --wait-sec 90 --pretty
```

5. Confirm the final JSON shows:
   - `recovered: true`
   - slot state back to `ACTIVE`
   - liveness back to `healthy`

## One-Command Orchestration

If backend has already sent a sandbox deployment to the runner, use:

```powershell
cd C:\hatang
python runner\tools\sandbox_recovery_flow.py --slot-id slot-01 --account-id 101 --deployment-id 9001 --wait-active-sec 180 --pretty
```

This waits until the slot is:

- bound to the expected sandbox account/deployment
- `ACTIVE`
- MT5 liveness = `healthy`

Then, if you want the same script to run the destructive MT5 recovery test:

```powershell
python runner\tools\sandbox_recovery_flow.py --slot-id slot-01 --account-id 101 --deployment-id 9001 --wait-active-sec 180 --kill-terminal --probe-wait-sec 90 --pretty
```

This still only kills terminals under the runner-owned slot root and will refuse foreign terminals.

## What The Probe Does

- loads slot registry and active job state
- verifies the terminal path belongs to the runner-owned slot root
- kills only that slot terminal
- polls slot state + MT5 liveness until recovery completes or times out

## Current Safe Read

If `active_jobs` is empty, do not run the destructive probe yet.
Use `--inspect-only` and wait until a sandbox deployment is active.
