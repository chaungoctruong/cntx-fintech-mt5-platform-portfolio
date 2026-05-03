# Engineer Runtime Wrappers

Status: ACTIVE RUNTIME SURFACE

This folder is consumed directly by the Windows worker strategy loader.

Do not treat every folder here as disposable test residue.

## What Belongs Here

Each production bot needs a small wrapper:

```text
engineer\<bot_code>\src\app\bootstrap.py
engineer\<bot_code>\src\app\runner_impl.py
```

The wrapper lets START_BOT resolve `strategy_id` or `bot_code`.

The real strategy package should live under:

```text
C:\hatang\bot-trading\<BotName>
```

## What Must Not Happen

Do not delete these wrapper files during cleanup:

```text
src/app/bootstrap.py
src/app/runner_impl.py
```

Do not put real strategy logic directly into wrappers.

Do not put passwords, tokens, API keys, `.env`, or DPAPI material here.

Do not clone `templates\verify-*` as runtime bot wrappers.

Do not use this folder to bypass slot locks, account login match, or START guards.

## Current Wrapper Inventory

```text
gsalgo_mt5_bot
  real bot package: C:\hatang\bot-trading\GsAlgo
  required by: START_BOT for GsAlgo
```

## Technician Checklist

Before deleting or moving anything here:

```powershell
cd C:\hatang
@'
from runner.app.engine_loader import get_available_bot_codes
print(get_available_bot_codes())
'@ | C:\hatang\.venv\Scripts\python.exe -
```

If a bot is used by Linux/backend, its `bot_code` must remain visible in that list.

Read:

```text
C:\hatang\docs\BOT_PACKAGE_RUNTIME_WRAPPER_CONTRACT.md
C:\hatang\docs\CURRENT_WINDOWS_RUNNER_PRODUCT_ARCHITECTURE.md
```
