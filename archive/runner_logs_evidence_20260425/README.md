# Runner Logs Evidence Archive (2026-04-25)

Snapshot date: 2026-04-25 ~14:00 (UTC+7)
Origin: `runner/logs/` (168 evidence files, ~1.53 MB, moved here as part of
cleanup commit 1)

## Purpose

`runner/logs/` is the active runtime log surface for the Windows runner. It collects:

- watchdog/cluster stdout
- runner manager log
- interactive verification worker log
- one-off probe and reconcile evidence (JSON/JSONL/STDOUT/TRACE)
- per-slot canary outputs

Over the bring-up phase the directory accumulated ~150 stale evidence files
from the verification, parking, attach-probe, IPC repair, and start/stop canary
investigations. Those files are not read by any runtime path; they exist only
as point-in-time investigation evidence.

To keep the live runtime surface tight without losing operator history, the
non-live evidence was moved here. The four live runtime logs were kept in
place:

- `runner/logs/cluster_stdout.log`
- `runner/logs/runner_manager.log`
- `runner/logs/watchdog_cluster.log`
- `runner/logs/interactive_verification_worker.log`

## Contents

The subtree mirrors the original layout:

```text
archive/runner_logs_evidence_20260425/
  runner/
    logs/
      account_credential_*.{csv,json,trace.json,cmd,stdout.log}
      account_crosscheck_*.trace.json
      account_restore_*.trace.json
      cleanup_deleted_manifest_*.json
      full_attach_probe_10_slots.{out.log,done.txt}
      incoming_linux_command_observer_*.json
      job30_slot02_reconcile_*.json
      mt5_attach_probe_slot_*_*.{json,trace.json,stdout.log}
      mt5_parking_seed_slot_*.{json,trace.json}
      mt5_runtime_health_report_no_probe.json
      mt5_runtime_health_slot_*_probe.{cmd,json,stdout.log}
      mt5_runtime_soak_10_slots_*.{jsonl,summary.json}
      mt5_template_ipc_probe_templates*.{json,stdout.log}
      node_control_reload_*.json
      parking_seed_canary.log
      phase10_inventory_reconcile_*.json
      pre_template_cleanup_snapshot_*.json
      probe_slot02_slot03_ready.out.log
      safe_delete_cleanup_manifest_*.json
      slot_ipc_repair_probe_slot_03_*.{json,stdout.log}
      slot01_lean_ui_probe.out.log
      slot02_*_reconcile_*.json
      slot02_runtime_state_*.json
      slot02_start_handoff_patch_reconcile_*.json
      slot03_parking_restore_*.{cmd,trace.json,stdout.log}
      slot03_phase10_ready_reconcile_*.json
      start_canary_*.json
      start_stop_canary_watch_*.json
      start_stop_smoke_observer_*.json
      verification_latency_*.json
      verification_login_latency_windows_*.json
      warm_guard_phase10_relaunch_*.{ps1,json}
      warm_guard_reload_latency_patch_*.json
      warm_pool_report_after_verification_hotpath_patch.json
      windows_runner_phase10_guard_relaunch_postcheck_*.json
      windows_runner_unpause_*.json
```

## Git tracking

The folder is git-ignored via `.gitignore`:

```text
archive/runner_logs_evidence_*/
```

Only this README is tracked. The 149 evidence files stay on disk for operator
reference and post-mortem analysis but do not balloon the git history.

## Lifetime

Operator may delete this folder at any time after handoff is accepted. There
is no production code path that reads from this archive.
