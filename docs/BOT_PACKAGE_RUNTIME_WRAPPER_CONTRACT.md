# Bot Package And Runtime Wrapper Contract

Status: ACTIVE

Audience: Windows runner engineers, bot package maintainers, VPS deployment staff.

This document defines how many Python bot packages scale on the Windows runner without breaking START_BOT.

## One Sentence Rule

Bot strategy code lives in `C:\hatang\bot-trading\<BotName>`, while the Windows worker entrypoint lives in `C:\hatang\engineer\<bot_code>`.

Do not delete the `engineer\<bot_code>` wrapper unless the Windows worker loader contract is changed and tested end-to-end.

## Why This Exists

The Windows worker strategy loader currently resolves a START job like this:

```text
strategy_id / bot_code
  -> C:\hatang\engineer\<bot_code>\src\app\runner_impl.py
  -> run(ctx)
  -> actual bot runtime package
```

For GsAlgo:

```text
Linux/backend bot package: GsAlgo
Runner strategy_id:        gsalgo_mt5_bot
Wrapper entrypoint:        C:\hatang\engineer\gsalgo_mt5_bot\src\app\runner_impl.py
Real bot package:          C:\hatang\bot-trading\GsAlgo
```

If the wrapper is missing, MT5 can still log in and emit `bot_ready`, but the worker will stop with:

```text
strategy_load_failed
Khong tim thay code cho bot '<bot_code>'
```

## Directory Roles

### `bot-trading/<BotName>`

This is the bot package source.

It should contain:

```text
bot.py
deploy/worker.config.template.json
requirements.txt or requirements.prod.txt
VERSION
README.md
tests/
```

Rules:

- Strategy logic belongs here.
- Indicators, DCA, SMC, EMA, SL, TP, entry, exit, and state logic belong here.
- This folder may be replaced by a versioned bot package in the future.
- Do not store MT5 user passwords here.
- Do not depend on MT5 UI or chart state.

### `engineer/<bot_code>`

This is the runtime wrapper surface consumed by the Windows worker.

It should contain:

```text
src/app/bootstrap.py
src/app/runner_impl.py
README.md
```

Rules:

- Keep this wrapper small.
- The wrapper must expose `run(ctx)` in `runner_impl.py`.
- The wrapper may launch or import the real package from `bot-trading`.
- The wrapper must not contain strategy logic.
- The wrapper must not contain real credentials.
- The wrapper must not bypass worker START guards, slot locks, account match, risk guard, or event callbacks.

## Required Wrapper Contract

`bootstrap.py`:

```python
from __future__ import annotations

BOT_CODE = "<bot_code>"
```

`runner_impl.py`:

```python
from __future__ import annotations

def run(ctx):
    ...
```

The `ctx` object is provided by the worker. It carries:

```text
ctx.job
ctx.log
ctx.stop_event
ctx.cfg
```

For external packages, prefer reading `ctx.job["external_bot_runtime"]` instead of hardcoding paths.

## Adding A New Bot

1. Add the real bot package:

```text
C:\hatang\bot-trading\<BotName>
```

2. Add or confirm package metadata:

```text
bot.py
deploy/worker.config.template.json
VERSION
requirements.txt
```

3. Add the Windows worker wrapper:

```text
C:\hatang\engineer\<bot_code>\src\app\bootstrap.py
C:\hatang\engineer\<bot_code>\src\app\runner_impl.py
```

4. Make the wrapper call the real package through a config-driven path.

5. Add tests for:

```text
payload strategy_id == <bot_code>
engine_loader can resolve <bot_code>
runner_impl has run(ctx)
runtime config is written outside bot source
password is not logged
```

6. Run validation before go-live:

```powershell
cd C:\hatang
C:\hatang\.venv\Scripts\python.exe -m compileall C:\hatang\engineer\<bot_code>\src\app
C:\hatang\.venv\Scripts\python.exe -m unittest discover -s tests -p "test_*.py"
```

## Cleanup Rules

Safe cleanup candidates:

```text
__pycache__
.pytest_cache
old logs after backup
quarantined temp outputs after retention
```

Do not delete without a replacement and tests:

```text
engineer\<bot_code>\src\app\bootstrap.py
engineer\<bot_code>\src\app\runner_impl.py
bot-trading\<BotName>
deploy/worker.config.template.json
runner runtime launcher mapping
tests that protect bot package resolution
```

## Go-Live Gate For A Bot

A bot is not ready for users until all of these pass:

```text
bot package exists
worker wrapper exists
engine_loader resolves bot_code
START payload has login/password/server from backend bundle
MT5 account_info.login matches expected login
strategy wrapper loads
bot process stays alive past startup
events reach Linux
no plaintext secret in logs/reports
no unintended real order during smoke
```

## GsAlgo State Store Contract

GsAlgo needs durable runtime state, but the Windows runner must not connect
directly to PostgreSQL in product mode. Linux remains the control plane and the
PostgreSQL system of record; Windows sends state operations through the
runner-authenticated backend API. See
[GSALGO_BACKEND_STATE_API_CONTRACT.md](C:/hatang/docs/GSALGO_BACKEND_STATE_API_CONTRACT.md)
for the exact operation contract Linux must expose.

Product state config written by the Windows runtime launcher:

```text
state.mode=backend_api
state.backend_url=<RUNNER_CONTROL_PLANE_URL/BACKEND_URL>
state.api_prefix=/api/v2/runner/bot-state/gsalgo
state.api_key_env=BACKEND_API_KEY
state.runner_id / slot_id / account_id / deployment_id
```

Default product behavior:

```text
missing backend URL -> fail before START runtime launch
bot-source template state.dsn -> ignored in backend_api mode
Windows PostgreSQL password/DSN -> not required for product runtime
```

Legacy direct PostgreSQL can be used only for controlled development:

```text
RUNNER_GSALGO_STATE_MODE=postgres
RUNNER_GSALGO_ALLOW_DIRECT_POSTGRES_STATE=true
RUNNER_GSALGO_POSTGRES_DSN=<dev DSN>
RUNNER_GSALGO_ALLOW_LOCAL_POSTGRES_DSN=true
```

Do not enable direct PostgreSQL state on production Windows runners. New VPS
setup should configure backend URL/API key, not an SSH tunnel to Linux
PostgreSQL.

## Runtime Recovery Contract

Runtime credentials are one-shot handoff material. After the worker consumes the
credential ref, MT5 auto-recovery must not replay the old active job.

If a bot exits because of config, missing backend state API, missing credential,
strategy load, or another `fatal_*` runtime state, the product behavior is:

```text
mark failed/degraded
publish recovery_blocked
wait for a fresh START_BOT from Linux/backend
```

Fatal runtime auto-recovery is disabled by default:

```text
RUNNER_MT5_RECOVER_FATAL_RUNTIME_STATE=false
```

Only enable it for a tested MT5-terminal-specific failure class, never for
missing credentials or bot package/config errors.

## Current Active Bot Example

GsAlgo uses:

```text
Bot package:     C:\hatang\bot-trading\GsAlgo
Wrapper package: C:\hatang\engineer\gsalgo_mt5_bot
Strategy id:     gsalgo_mt5_bot
Symbol:          XAUUSD.G
Warmup bars:     5000
```

This wrapper is required for START_BOT. It is not a deprecated artifact.
