# MT5 EA Bot Template

Use this template for a Windows-owned MT5 EA bot package.

Copy this directory to:

```powershell
bot-ea\<bot_code>
```

Then rename:

```text
bot_manifest.template.json -> bot_manifest.json
```

Fill `bot_id`, `bot_code`, `bot_name`, `version`, and the `ea` block.

Important:

- Keep `runtime_language` as `adapter`.
- Keep `execution_owner=windows_runner`.
- Keep `windows_role=mt5_ea_runtime`.
- Keep `requires_executor_slot=true`.
- Store only source/artifact metadata here. The platform/backend owns user,
  account, broker, risk policy, slot allocation, and secret injection.
- Catalog discovery does not compile or launch the EA.
- Runtime launch copies only the published `.ex5` and optional `.set` preset
  into the selected MT5 slot. It does not copy or compile `.mq5` inside slots.
- Windows requires `RUNNER_DIRECT_EA_RUNTIME_ENABLED=1` before a bot from this
  lane can start. Backend must also enable the direct-EA runtime contract.

Expected package shape:

```text
bot-ea\<bot_code>\
  bot_manifest.json
  VERSION
  config\default.json
  config\schema.json
  mql5\Experts\CNTX\<expert_name>.mq5
  mql5\Experts\CNTX\<expert_name>.ex5
  presets\default.set
```

After adding a real bot package, request runner code reload so registration and
heartbeat report the updated catalog to Linux/backend:

```powershell
.\tools\request_runner_code_reload.ps1 -Reason add_bot_ea -Wait
```
