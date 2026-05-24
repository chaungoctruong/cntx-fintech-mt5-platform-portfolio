# bot-runner

`bot-runner` is the Windows catalog registry root for runner heartbeat and
registration.

It is not a webhook server, not a place for trading secrets, and not the source
of truth for backend-owned TradingView strategy logic.

Backend-owned TradingView bots use safe Windows stubs:

- Linux backend receives and owns TradingView webhook signals.
- Windows runner reports catalog metadata for scheduling and inventory.
- `app/runner_impl.py` must stay a defensive stub unless the bot is explicitly
  changed to a Windows-owned Python runtime bot.

To add a backend-owned bot:

1. Copy `_templates/backend_webhook_bot` to a new direct child folder.
2. Rename `bot_manifest.template.json` to `bot_manifest.json`.
3. Fill `bot_id`, `bot_code`, `bot_name`, and `version`.
4. Keep secrets, account IDs, MT5 paths, and webhook handlers out of this tree.

Direct child folders starting with `_` or `.` are intentionally ignored by the
Windows catalog scanner.

For Windows-owned MT5 EA packages, use the separate `bot-ea` catalog lane. Do
not place direct-EA bot packages in `bot-runner`; this keeps backend-owned
TradingView signal bots and Windows-owned EA bots from drifting into the same
runtime contract.
