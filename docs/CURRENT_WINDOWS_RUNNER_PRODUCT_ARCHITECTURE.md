# Current Windows Runner Product Architecture

Status date: 2026-05-03

This document is the current source of truth for the Windows MT5 runner product path. It does not replace `AGENTS.md`, `WINDOWS_RUNNER_CLUSTER_SPEC.md`, `ARCHITECTURE_RUNNER.md`, or `docs/RUNNER_CONTROL_PLANE_SLOT_ARCHITECTURE.md`; read those first for implementation work.

## Product Boundary

1. Linux is the control plane.
   - Linux owns auth, billing, bot catalog, scheduler, account registry, audit, metrics, and durable PostgreSQL records.
   - Linux must not contain direct broker execution logic and must not drive MT5 directly.

2. Windows is the execution plane.
   - Windows receives verification jobs and runtime commands.
   - Windows owns MT5 slot process lifecycle, bot runtime workers, execution adapter state, heartbeat, and local evidence.

3. MT5 is the execution adapter.
   - MT5 sends broker orders and reads broker/account state.
   - Strategy logic stays in Python or C++ worker runtime, not in MT5 UI or Linux orchestration.

4. Slot isolation is mandatory.
   - One active account maps to one deployment.
   - One deployment maps to one slot.
   - One slot maps to one `terminal64.exe`.
   - One worker owns MT5 IPC for that slot while the bot is active.

## Verification Path

Verify-worker is for account verification only.

- DBGMarkets routes to the DBGMarkets verification worker mapping, currently `verify-dbgmarkets-01` unless config says otherwise.
- Exness/global verification keeps using the existing global verification path.
- Verification proves account credentials can log in through the configured verification lane.
- Verification does not allocate a runtime slot.
- Verification workers must not be cloned as golden runtime templates.

## Runtime START Path

Runtime START must use the real worker-owned path:

```text
SlotManager.start_bot
-> RuntimeLauncher.launch_start
-> worker.bootstrap
-> slot_terminal_ipc_lock
-> run_bot
-> credential-first MT5 attach/login
-> terminal_info OK
-> account_info OK
-> account_info.login == expected login
-> strategy ready
```

Mandatory START guards:

- Reject slots where `ipc_ready` is not true.
- Reject `DEGRADED`, `BROKEN`, `REJECTED`, or rebuilding slots.
- Reject broker/server mismatch.
- Reject dirty MT5 credential state.
- Do not bypass the guard with raw shell probes, `prepare_account`, or report artifacts.

The dirty credential pattern is:

```text
Login nonzero + Server present + Password empty + AutoConnect=1
```

That state means MT5 may show a password-empty login layer and Python IPC may block.

## Bot Package And Wrapper Contract

Bot packages and worker wrappers are separate runtime surfaces.

```text
real bot source:  C:\hatang\bot-trading\<BotName>
worker wrapper:   C:\hatang\engineer\<bot_code>
loader contract:  engineer\<bot_code>\src\app\runner_impl.py exposes run(ctx)
```

The `engineer\<bot_code>` wrapper is not cleanup residue. It is how START_BOT
resolves the strategy id before launching the real bot package.

For the detailed technician runbook, read:

```text
C:\hatang\docs\BOT_PACKAGE_RUNTIME_WRAPPER_CONTRACT.md
C:\hatang\engineer\README.md
```

Current active example:

```text
bot package:      C:\hatang\bot-trading\GsAlgo
worker wrapper:   C:\hatang\engineer\gsalgo_mt5_bot
strategy_id:      gsalgo_mt5_bot
```

GsAlgo product state now goes through the Linux backend API. PostgreSQL remains
the durable system of record on Linux, but Windows runners must not be given a
direct PostgreSQL DSN or SSH tunnel for product runtime state.

```text
RUNNER_GSALGO_STATE_MODE=backend_api
RUNNER_CONTROL_PLANE_URL=<Linux backend URL>
BACKEND_API_KEY=<runner API key from secure env>
RUNNER_MT5_RECOVER_FATAL_RUNTIME_STATE=false
```

Do not rely on `deploy/worker.config.template.json` for production state.
The runtime launcher injects account/deployment/slot context and backend API
settings at START time. Direct PostgreSQL mode is legacy/dev only and requires
an explicit opt-in flag.

Backend state API contract:

```text
C:\hatang\docs\GSALGO_BACKEND_STATE_API_CONTRACT.md
```

## Current DBGMarkets State

Clean/cold DBGMarkets runtime slot auto-provisioning has not passed Python MT5 IPC.

Known evidence as of this date:

- 15 unique runtime slots recorded `IPC_HEALTH_TIMEOUT` across worker login probe and retry artifacts.
- `slot_01` through `slot_15` have terminal processes, but their manifests remain `DEGRADED` and `ipc_ready=false`.
- There is no runtime slot currently proven ready for scheduler assignment.

Therefore:

```text
SAFE_TO_HANDOFF_LINUX = NO
SAFE_TO_SCALE_PRODUCTION = NO
```

## Bridge Track Removed From Active Tree

The current primary runtime path is still the Python worker runtime. The MT5 Bridge
Adapter EA track was experimental and has been removed from the active tree by
moving its source, tools, tests, and generated demo templates into cleanup
quarantine. This keeps future agents from deploying or promoting the bridge path
by mistake while preserving rollback evidence.

```text
PRIMARY_RUNTIME_PATH = PYTHON_WORKER
BRIDGE_STATUS = REMOVED_FROM_ACTIVE_TREE
BRIDGE_PRODUCTION_READY = NO
BRIDGE_GO_LIVE_READY = NO
```

Bridge artifacts must not be recreated, deployed to slots, attached to live/user
terminals, used as go-live evidence, or promoted as the primary runtime path
without explicit user approval and a new design review.

Any future bridge revival would require restoring from quarantine and proving:

```text
HEARTBEAT = PASS
GET_ACCOUNT = PASS
PLACE_ORDER_DRY_RUN = PASS
NO_REAL_ORDER = YES
SECRET_SCAN = PASS
START_STOP_SANDBOX = PASS
USER_APPROVAL_TO_PROMOTE = YES
```

## Limited Product Path

Manual bootstrap limited production is the temporary operating model if the user approves it.

The allowed model is:

```text
admin manually opens/bootstrap one MT5 slot in the interactive Windows session
-> worker-owned START smoke logs into that warm slot
-> terminal_info OK
-> account_info OK
-> account_info.login == expected login
-> STOP keeps terminal warm
```

This is not fully automated autoscale. It can only be considered for controlled limited product after an actual warm-slot START/STOP smoke passes.

## Blocked Autoscale Path

Fully automated VPS autoscale remains blocked until at least one of these is true:

- Clean/cold runtime provisioning can produce worker-proven `IPC_READY` slots reliably.
- A different bridge architecture replaces fragile Python MT5 IPC attach behavior.
- A manual bootstrap process is explicitly documented, repeated, and accepted as an operational setup step per VPS.

Until then, 15-slot or 30-slot parallel MT5 auto-spawn is not a product readiness test.

## Deprecated As Product Gates

Do not use these as product gates:

- raw shell `mt5.initialize` tests
- `prepare_account`
- clean slot provisioning CLI
- 15-worker auto-spawn provisioning
- failed IPC-ready runtime base attempts
- failed resident worker sandboxes
- old `provisioning_login.ini` artifacts

They may remain as evidence, maintenance tooling, or deprecated experiments, but they must not mark a slot ready for a user.

## Secret Safety

- Do not print passwords, tokens, API keys, or DPAPI secret values.
- `.env` is an active local runtime file and must not be modified without backup and explicit user approval.
- DPAPI secret paths are operational secret storage and must not be modified by cleanup agents.
- Reports/logs with secret markers must be reviewed or redacted before quarantine/delete.

## Current Verdict

```text
CODE_PORTABILITY = PASS
CONFIG_PORTABILITY = PASS
SETUP_KIT_FOR_NEW_VPS = YES_FOR_SETUP_ONLY
LIMITED_PRODUCT = BLOCKED_UNTIL_WARM_SLOT_SMOKE_PASS
FULL_AUTOSCALE = BLOCKED
LINUX_HANDOFF = NO
PRODUCTION_SCALE = NO
```
