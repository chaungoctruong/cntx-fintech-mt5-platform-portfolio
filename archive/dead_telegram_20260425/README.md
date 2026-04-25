# Dead Telegram + node_watchdog Archive (2026-04-25)

Snapshot date: 2026-04-25 ~14:05 (UTC+7)
Origin: `runner/utils/` and `runner/app/orchestrator/`
Driver: cleanup commit 3 (LEGACY_READONLY archival, no runtime caller)

## What is in here

```text
archive/dead_telegram_20260425/
  runner/
    utils/
      telegram_alert.py        # 166 LOC, defines TelegramReporter class
      telegram_report.py       #  83 LOC, env loader + send helper
      telegram_offset.txt      #   1 line, last-known Telegram update_id
    app/
      orchestrator/
        node_watchdog.py       # 128 LOC, standalone Telegram-alert daemon
                               # for MT5 zombie cleanup, never wired to
                               # production watchdog.py modes
```

## Why these were archived

A repo-wide grep on 2026-04-25 confirmed:

- `runner/utils/telegram_alert.py`
  - referenced only by `archive/debug_tools_20260425/runner/engineer_monitor.py`
    (already archived earlier)
  - no production runtime under `runner/` imports it
- `runner/utils/telegram_report.py`
  - zero callers anywhere in the workspace
- `runner/utils/telegram_offset.txt`
  - state file owned solely by `telegram_alert.py`
- `runner/app/orchestrator/node_watchdog.py`
  - zero callers in the workspace
  - never spawned by `runner/watchdog.py`
    (catalog is `gateway`, `orchestrator`, `cluster`; orchestrator routes to
    `orchestrator.job_watcher`, not `node_watchdog`)
  - no test references it
  - defines a self-contained Telegram alerting + MT5 RAM-limit + log-cleanup
    loop that has never been part of the cluster mode runtime path

The Windows runner cluster path (NSSM -> `python runner\watchdog.py --mode cluster`
-> `python -m runner.services.node_control`) does not touch any of these modules.

## What still lives in production

Runtime alerting/notification is currently NOT routed through the archived
Telegram helpers. If the product needs operator notifications later, build a
new helper inside `runner/services/` or `runner/monitoring/` against the
current control-plane event contract instead of resurrecting these files.

The empty `runner/utils/` package was removed in the same commit because it
no longer hosted anything after the moves.

## Restore instructions (only if a regression appears)

```powershell
git mv archive/dead_telegram_20260425/runner/utils/telegram_alert.py runner/utils/telegram_alert.py
git mv archive/dead_telegram_20260425/runner/utils/telegram_report.py runner/utils/telegram_report.py
git mv archive/dead_telegram_20260425/runner/utils/telegram_offset.txt runner/utils/telegram_offset.txt
git mv archive/dead_telegram_20260425/runner/app/orchestrator/node_watchdog.py runner/app/orchestrator/node_watchdog.py
# Re-create runner/utils/__init__.py if needed.
```

## Lifetime

Operator may delete this folder after product handoff is accepted and no
operator workflow surfaced a need for the Telegram daemon path.
