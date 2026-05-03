# GsAlgo MT5 Bot Runtime Wrapper

Status: ACTIVE

This directory is required by Windows START_BOT for GsAlgo.

It is not test residue.

## Runtime Mapping

```text
strategy_id:      gsalgo_mt5_bot
wrapper:          C:\hatang\engineer\gsalgo_mt5_bot
real bot package: C:\hatang\bot-trading\GsAlgo
entrypoint:       C:\hatang\bot-trading\GsAlgo\bot.py
```

## Why This Wrapper Exists

The Windows worker strategy loader loads:

```text
C:\hatang\engineer\gsalgo_mt5_bot\src\app\runner_impl.py
```

Then `runner_impl.run(ctx)` launches the real GsAlgo package using the `external_bot_runtime` payload built by the runtime launcher.

If this folder is deleted, START_BOT can log into MT5 but then stops with:

```text
strategy_load_failed
Khong tim thay code cho bot 'gsalgo_mt5_bot'
```

## Safety Boundary

This wrapper must not:

- contain strategy logic
- place orders itself
- store passwords
- read stale MT5 slot credentials
- bypass account login match
- bypass slot isolation
- bypass Linux callback/event reporting

## Validation

Run:

```powershell
cd C:\hatang
C:\hatang\.venv\Scripts\python.exe -m compileall C:\hatang\engineer\gsalgo_mt5_bot\src\app
```

Check loader visibility:

```powershell
@'
from runner.app.engine_loader import get_available_bot_codes, get_engine_src_path
print("gsalgo_mt5_bot" in get_available_bot_codes())
print(get_engine_src_path("gsalgo_mt5_bot"))
'@ | C:\hatang\.venv\Scripts\python.exe -
```
