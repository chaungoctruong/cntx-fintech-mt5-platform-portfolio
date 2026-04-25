# Session Shards Operator Runbook

This runbook documents optional MT5 warm-pool partitioning by session shard.
It is an operator workflow layered on top of the primary cluster service entrypoint,
not the canonical product startup surface.

## Goal

Keep one interactive Windows session responsible for only a subset of runner-owned slots.

Example bundled manifest:

- `session-2-a` -> `slot_01..slot_05`
- `session-3-a` -> `slot_06..slot_10`
- `session-4-a` -> `slot_11..slot_15`

Manifest file:

- [session_shards.json](C:/hethongspider/spider-windows/runner/session_shards.json)

## Core Rule

- Do not run all 15 MT5 terminals from one Windows session if session density is unstable.
- Run one shard per interactive session.
- Each shard writes its own policy, report, guard status, and logs via `report_suffix`.

## Manual Session Commands

Inside the intended Windows session:

```powershell
cd C:\hethongspider\spider-windows
powershell -ExecutionPolicy Bypass -File .\runner\OPEN_15_SLOTS_INTERACTIVE.ps1 -ShardName session-2-a -SessionShardManifestPath C:\hethongspider\spider-windows\runner\session_shards.json
```

One-command shard stack:

```powershell
cd C:\hethongspider\spider-windows
powershell -ExecutionPolicy Bypass -File .\runner\START_SESSION_SHARD_STACK.ps1 -ShardName session-2-a -SessionShardManifestPath C:\hethongspider\spider-windows\runner\session_shards.json
```

Warm guard for the same shard:

```powershell
cd C:\hethongspider\spider-windows
powershell -ExecutionPolicy Bypass -File .\runner\LAUNCH_WARM_GUARD_15_SLOTS.ps1 -ShardName session-2-a -SessionShardManifestPath C:\hethongspider\spider-windows\runner\session_shards.json
```

Weekly recycle for the same shard:

```powershell
cd C:\hethongspider\spider-windows
powershell -ExecutionPolicy Bypass -File .\runner\WEEKLY_RECYCLE_15_SLOTS.ps1 -ShardName session-2-a -SessionShardManifestPath C:\hethongspider\spider-windows\runner\session_shards.json
```

Repeat with `session-3-a` and `session-4-a` in their own interactive sessions.

## Scheduled Tasks

To install per-shard scheduled tasks from the manifest:

```powershell
cd C:\hethongspider\spider-windows
powershell -ExecutionPolicy Bypass -File .\runner\support_install_session_shard_tasks.ps1 -ManifestPath C:\hethongspider\spider-windows\runner\session_shards.json
```

This registers one prewarm task, one warm-guard task, and one weekly-recycle task per shard.

Warm-guard scheduled tasks now run [WARM_GUARD_15_SLOTS.ps1](C:/hethongspider/spider-windows/runner/WARM_GUARD_15_SLOTS.ps1)
directly in the interactive session.
The detached launcher [LAUNCH_WARM_GUARD_15_SLOTS.ps1](C:/hethongspider/spider-windows/runner/LAUNCH_WARM_GUARD_15_SLOTS.ps1)
remains only for manual convenience from an already-open desktop session.

## Aggregated Status

To see whether the full product target is at `15/15` across all shards:

```powershell
cd C:\hethongspider\spider-windows
powershell -ExecutionPolicy Bypass -File .\runner\REPORT_SESSION_SHARDS.ps1 -SessionShardManifestPath C:\hethongspider\spider-windows\runner\session_shards.json
```

## Output Files

Each shard now writes separate files, for example:

- `logs\mt5_session_policy.session-2-a.json`
- `logs\warm_pool_report.session-2-a.json`
- `logs\interactive_prewarm_report.session-2-a.json`
- `logs\warm_slot_guard_status.session-2-a.json`
- `logs\warm_slot_guard_history.session-2-a.jsonl`
- `logs\warm_guard_launch.session-2-a.log`

This avoids cross-session overwrite when multiple shards run from the same repository.
