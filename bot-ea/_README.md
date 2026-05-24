# bot-ea

`bot-ea` is the Windows catalog lane for product MT5 EA bots.

This directory is intentionally separate from `bot-runner`:

- `bot-runner` = backend-owned TradingView signal bots. Windows only executes
  commands sent by Linux/backend.
- `bot-ea` = Windows MT5 EA bot packages. Backend can list them in the Mini App,
  then schedule them onto a runner slot when the direct-EA runtime contract is
  enabled.

Rules for this lane:

- Every real bot is a direct child folder of `bot-ea`.
- Every real bot must have `bot_manifest.json`.
- Direct child folders starting with `_` or `.` are ignored.
- Do not store account IDs, passwords, API keys, Redis URLs, DB URLs, or local
  MT5 terminal paths here.
- Catalog scan must never compile, launch MT5, or place orders.
- Runtime launch copies only the published `.ex5` and optional `.set` preset
  into the selected slot. Source `.mq5` stays in the package and is never
  compiled inside a live slot.
- Live runtime is guarded by `RUNNER_DIRECT_EA_RUNTIME_ENABLED=1` on Windows
  and the backend direct-EA runtime flag.
- Put templates under `_templates`.

This lane is separate from the live TradingView -> backend -> runner execution
lane, so adding EA packages does not change webhook bot behavior.
