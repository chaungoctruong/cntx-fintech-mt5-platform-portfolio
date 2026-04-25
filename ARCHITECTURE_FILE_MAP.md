# Spider Windows Architecture File Map

Tai lieu nay la ban nho nhanh theo file/path thuc te trong `C:\hethongspider\spider-windows`.
Muc tieu la nho dung kien truc va tim dung file khi debug, patch, handoff.

## 1. Blueprint / Source Of Truth

Phai doc truoc khi sua runner:

- `AGENTS.md`
- `WINDOWS_RUNNER_CLUSTER_SPEC.md`
- `ARCHITECTURE_RUNNER.md`
- `docs/RUNNER_CONTROL_PLANE_SLOT_ARCHITECTURE.md`
- `LINUX_BACKEND_RUNNER_HANDOFF.md`
- `BACKEND_LINUX_AGENT_PROMPT.md`
- `docs/ARCHITECTURE_BACKEND.md`
- `docs/RUNNER_LIVE_BRINGUP.md`
- `PRODUCT_HANDOFF_CLEANUP_TRACKER.md`

## 2. Top-Level Workspace Shape

Core folders:

- `runner/`
- `tests/`
- `docs/`
- `scale-vps/`
- `engineer/`
- `logs/`
- `nssm-2.24/`

Core package manifest:

- `requirements.txt`

## 3. Windows Runner Runtime Entry

Main runtime entrypoints:

- `runner/watchdog.py`
- `runner/watchdog_native.cpp`
- `runner/services/node_control.py`
- `runner/services/runner_manager.py`
- `runner/services/mt5_recovery_coordinator.py`

Operational launchers / installers:

- `runner/install_cluster_watchdog_nssm.ps1`
- `runner/support_install_warm_guard_task.ps1`
- `runner/support_install_prewarm_task.ps1`
- `runner/support_install_session_shard_tasks.ps1`
- `runner/support_install_weekly_recycle_task.ps1`
- `runner/START_CLUSTER_WATCHDOG.bat`
- `runner/START_SESSION_SHARD_STACK.ps1`

Archived legacy/manual helpers:

- `archive/legacy_runner_20260425/runner/01_BAT_CHINH_BAM_FILE_NAY.bat`
- `archive/legacy_runner_20260425/runner/02_CHI_DUNG_KHI_FIX_GATEWAY.bat`
- `archive/legacy_runner_20260425/runner/03_CHI_DUNG_KHI_FIX_ORCHESTRATOR.bat`
- `archive/legacy_runner_20260425/runner/04_CAP_NHAT_CODE_KHONG_RESTART.bat`
- `archive/legacy_runner_20260425/runner/LEGACY_ENTRYPOINTS.md`
- `archive/legacy_runner_20260425/runner/support_install_orchestrator_task.ps1`
- `archive/legacy_runner_20260425/runner/legacy/README.md`
- `archive/legacy_runner_20260425/runner/legacy/support_install_orchestrator_task.ps1`

## 4. Control Plane Integration Layer

Windows receives queue jobs and callbacks Linux through these files:

### API / backend client

- `runner/control_plane/client.py`
- `runner/control_plane/service.py`
- `runner/control_plane/verification.py`
- `runner/control_plane/registration.py`
- `runner/control_plane/idempotency.py`

### Schemas / contracts

- `runner/schemas/commands.py`
- `runner/schemas/events.py`
- `runner/schemas/examples.py`

### Queue + listener ingress

- `runner/command_channel/listener_api.py`
- `runner/command_channel/message_bridge.py`
- `runner/command_channel/local_queue.py`

### Event publish

- `runner/event_publisher/publisher.py`

## 5. Slot Runtime / State Machine

Day la lop quan trong nhat cho allocation, sticky, verification gate, ACTIVE/READY/DEGRADED:

- `runner/slot_manager/manager.py`
- `runner/slot_manager/state_store.py`
- `runner/models/slot_runtime.py`
- `runner/models/slot_contract.py`
- `runner/models/resource_policy.py`
- `runner/scale_vps_bridge.py`
- `scale-vps/policy.py`
- `scale-vps/diagnose.py`

File state local:

- `runner/app/storage/slot_registry/slot_01.json` ... `slot_15.json`

## 6. Runtime Launcher / Active Job / Snapshot

Launch bot runtime va active-job persistence:

- `runner/runtime_launcher/launcher.py`
- `runner/runtime_launcher/snapshot_store.py`

## 7. MT5 Adapter Layer

MT5 la execution adapter, khong phai bot logic:

- `runner/mt5_adapter/base.py`
- `runner/mt5_adapter/file_bridge.py`
- `runner/mt5_adapter/worker_managed.py`
- `runner/app/worker/slot_adapter_worker.py`

## 8. Worker / Bot Execution Layer

Shared worker runtime:

- `runner/app/worker/__init__.py`
- `runner/app/worker/_mt5_warm_hot_swap_helpers.py`
- `runner/app/worker/parking_policy.py`
- `runner/app/worker/mt5_parking.py`
- `runner/app/worker/mt5_surgeon.py`

Bot runner subpackage:

- `runner/app/worker/bot_runner/__init__.py`
- `runner/app/worker/bot_runner/bootstrap.py`
- `runner/app/worker/bot_runner/execution_bridge.py`
- `runner/app/worker/bot_runner/lifecycle.py`
- `runner/app/worker/bot_runner/mt5_core.py`
- `runner/app/worker/bot_runner/slot_health.py`
- `runner/app/worker/bot_runner/strategy.py`
- `runner/app/worker/bot_runner/warm_pool.py`

## 9. Interactive Session 2 Flow

Files lien quan truc tiep Session 2:

- `runner/app/interactive_verification_worker.py`
- `runner/app/interactive_verification_handoff.py`
- `runner/app/interactive_mt5_handoff.py`
- `runner/app/interactive_prewarm.py`
- `runner/app/warm_pool_report.py`
- `runner/app/runner_live_status.py`

Warm guard / interactive launch:

- `runner/WARM_GUARD_15_SLOTS.ps1`
- `runner/LAUNCH_WARM_GUARD_15_SLOTS.ps1`
- `runner/OPEN_15_SLOTS_INTERACTIVE.ps1`
- `runner/WEEKLY_RECYCLE_15_SLOTS.ps1`
- `archive/legacy_runner_20260425/runner/OPEN_15_SLOTS_INTERACTIVE.bat`
- `archive/legacy_runner_20260425/runner/WEEKLY_RECYCLE_15_SLOTS.bat`

## 10. Warm Pool / Recovery / Monitoring

Warm pool health:

- `runner/monitoring/heartbeat.py`
- `runner/monitoring/log_metrics.py`
- `runner/monitoring/mt5_liveness.py`
- `runner/state_sync/service.py`

Recovery / orchestrator:

- `runner/app/orchestrator/process_manager.py` (still ACTIVE: imported by `runtime_launcher.launcher` and `services.runner_manager`)
- `runner/app/orchestrator/job_watcher.py` (LEGACY split-stack daemon, only spawned by `watchdog.py --mode all|orchestrator`)
- `runner/app/orchestrator/recovery.py` (LEGACY: only imported by `job_watcher.py`)
- `runner/app/mt5_recovery_probe.py`

Note: `node_watchdog.py` was archived on 2026-04-25 to
`archive/dead_telegram_20260425/runner/app/orchestrator/node_watchdog.py`
because no runtime path imported it.

Auxiliary app scripts (runtime-adjacent helpers, not operator tooling):

- `runner/app/check_connectivity.py`
- `runner/app/engine_loader.py` (now also owns `get_base_dir`, formerly in
  `runner/app/slot_discovery.py`; merged on 2026-04-25 by cleanup commit 4)
- `runner/app/gateway/command_normalize.py` (LEGACY split-stack)
- `runner/app/gateway/redis_listener.py` (LEGACY split-stack)
- `runner/app/recycle_slots.py`
- `runner/app/session_shards.py`
- `runner/app/session_shard_report.py`

Operator entrypoints now live exclusively under `runner/tools/`. The legacy
`runner/app/*.py` re-export shims (`register_runner`, `seed_slots`,
`stress_watch`, `sandbox_recovery_flow`, `verification_probe`,
`verification_stress`) were removed on 2026-04-25 by cleanup commit 4. Use
`python -m runner.tools.<name>` instead.

## 11. Shared Runtime Utilities

- `runner/app/shared/config.py`
- `runner/app/shared/logger.py`
- `runner/app/shared/slot_health.py`
- `runner/app/shared/redis_master.py`
- `runner/app/shared/mt5_bootstrap_contract.py`
- `runner/app/shared/execution_bridge_files.py`
- `runner/app/shared/execution_bridge_logic.py`
- `runner/app/shared/execution_artifacts.py`
- `runner/app/shared/event_contract.py`

## 12. Tools / Probes / Operator Utilities

Day la nhom tool dung de inspect, probe, reconcile, parking, soak:

- `runner/tools/README.md`
- `runner/tools/register_runner.py`
- `runner/tools/mt5_attach_probe.py`
- `runner/tools/mt5_runtime_health.py`
- `runner/tools/mt5_parking_seed.py`
- `runner/tools/launch_runtime_health_probe_session.py`
- `runner/tools/launch_parking_seed_session.py`
- `runner/tools/run_mt5_runtime_soak.ps1`
- `runner/tools/run_parking_seed_canary.ps1`
- `runner/tools/run_session2_operator_bridge.ps1`
- `runner/tools/session2_operator_bridge.py`
- `runner/tools/session2_operator_request.py`
- `runner/tools/seed_slots.py`
- `runner/tools/sandbox_recovery_flow.py`
- `runner/tools/stress_watch.py`
- `runner/tools/verification_probe.py`
- `runner/tools/verification_stress.py`

## 13. Templates / Slots / MT5 Assets

### Live slots

- `engineer/slots/slot_01/` ... `engineer/slots/slot_15/`

Moi slot thuong co:

- `terminal64.exe`
- `Config/config.ini`
- `Config/common.ini`
- `Config/terminal.ini`
- `Profiles/`
- `MQL5/`
- `bases/`
- `logs/`

### Templates

- `engineer/templates/templates/`
- `engineer/templates/exness_parking_template/`

Key config files trong template:

- `engineer/templates/templates/Config/config.ini`
- `engineer/templates/templates/Config/common.ini`
- `engineer/templates/templates/Config/terminal.ini`
- `engineer/templates/exness_parking_template/Config/config.ini`
- `engineer/templates/exness_parking_template/Config/common.ini`
- `engineer/templates/exness_parking_template/Config/terminal.ini`

## 14. Persistent Local Storage / Evidence

Main storage root:

- `runner/app/storage/`

Important subfolders:

- `runner/app/storage/slot_registry/`
- `runner/app/storage/slot_ipc_backups/`
- `runner/app/storage/control_plane/commands/`
- `runner/app/storage/control_plane/events/`
- `runner/app/storage/control_plane/verifications/`
- `runner/app/storage/interactive_verification_requests/`
- `runner/app/storage/interactive_verification_responses/`
- `runner/app/storage/verification_probe/`
- `runner/app/storage/verification_subprocess/`
- `runner/app/storage/verification_stress/`
- `runner/app/storage/slot_unhealthy/`

## 15. Live Reports / Logs

Top-level reports:

- `logs/warm_pool_report.json`
- `logs/warm_slot_guard_status.json`
- `logs/warm_slot_guard_history.jsonl`
- `logs/interactive_prewarm_report.json`
- `logs/weekly_recycle_report.json`
- `logs/mt5_session_policy.json`

Runner log output / evidence:

- `runner/logs/`

Typical important files in `runner/logs/`:

- attach probe reports
- runtime health reports
- reconcile reports
- soak reports
- cleanup manifests
- one-off session launch stdout/stderr

## 16. Tests By Surface

### Control plane / verification

- `tests/test_control_plane_integration.py`
- `tests/test_verification_surface.py`
- `tests/test_verification_stress.py`
- `tests/test_interactive_verification_handoff.py`

### Slot manager / state machine / runtime

- `tests/test_slot_manager.py`
- `tests/test_slot_state_machine.py`
- `tests/test_runtime_launcher.py`
- `tests/test_runner_manager.py`
- `tests/test_runner_live_status.py`
- `tests/test_snapshot_store.py`

### MT5 / recovery / warm pool

- `tests/test_mt5_core.py`
- `tests/test_mt5_liveness.py`
- `tests/test_mt5_recovery_coordinator.py`
- `tests/test_mt5_recovery_probe.py`
- `tests/test_mt5_surgeon.py`
- `tests/test_warm_pool.py`
- `tests/test_warm_pool_report.py`
- `tests/test_warm_slot_guard.py`

### Workers / bridge / adapter

- `tests/test_adapter_bridge.py`
- `tests/test_slot_adapter_worker.py`
- `tests/test_worker_bootstrap.py`
- `tests/test_worker_execution_bridge.py`

### Session / tooling / infra

- `tests/test_session_shards.py`
- `tests/test_session_shard_report.py`
- `tests/test_tooling_surface.py`
- `tests/test_watchdog.py`
- `tests/test_startup_contracts.py`
- `tests/test_channels_and_monitoring.py`
- `tests/test_cleanup_paths.py`
- `tests/test_contract_examples.py`
- `tests/test_support.py`

## 17. NSSM / Service Bundle

Third-party service wrapper bundle:

- `nssm-2.24/win64/nssm.exe`
- `nssm-2.24/win32/nssm.exe`
- `nssm-2.24/src/*`

Chi dung cho watchdog / node_control / orchestration service boundary, khong dung de launch MT5 terminal truc tiep.

## 18. Utility / Notifications

Khong con runtime telegram caller; cac module duoi day da bi archive on
2026-04-25 boi cleanup commit 3:

- `archive/dead_telegram_20260425/runner/utils/telegram_alert.py`
- `archive/dead_telegram_20260425/runner/utils/telegram_report.py`
- `archive/dead_telegram_20260425/runner/utils/telegram_offset.txt`
- `archive/dead_telegram_20260425/runner/app/orchestrator/node_watchdog.py`
- `archive/debug_tools_20260425/runner/engineer_monitor.py`

## 19. File Map Theo Luong Nghiep Vu

### A. Linux queue -> Windows verification

1. `runner/control_plane/service.py`
2. `runner/slot_manager/manager.py`
3. `runner/control_plane/verification.py`
4. `runner/app/interactive_verification_handoff.py`
5. `runner/app/interactive_verification_worker.py`
6. `runner/app/worker/bot_runner/mt5_core.py`
7. `runner/control_plane/client.py`

### B. Linux START_BOT -> slot runtime

1. `runner/control_plane/service.py`
2. `runner/services/runner_manager.py`
3. `runner/slot_manager/manager.py`
4. `runner/runtime_launcher/launcher.py`
5. `runner/app/worker/bot_runner/*`
6. `runner/mt5_adapter/*`
7. `runner/state_sync/service.py`

### C. Warm pool / parking / probe

1. `runner/WARM_GUARD_15_SLOTS.ps1`
2. `runner/app/warm_pool_report.py`
3. `runner/tools/mt5_parking_seed.py`
4. `runner/tools/mt5_attach_probe.py`
5. `runner/tools/mt5_runtime_health.py`
6. `runner/monitoring/mt5_liveness.py`

### D. Sticky / capacity / scheduler contract

1. `runner/models/slot_contract.py`
2. `runner/models/slot_runtime.py`
3. `runner/slot_manager/manager.py`
4. `runner/scale_vps_bridge.py`
5. `scale-vps/policy.py`

## 20. Minimal Remember Set

Neu chi nho 15 file quan trong nhat, nho nhom nay:

- `AGENTS.md`
- `WINDOWS_RUNNER_CLUSTER_SPEC.md`
- `ARCHITECTURE_RUNNER.md`
- `docs/RUNNER_CONTROL_PLANE_SLOT_ARCHITECTURE.md`
- `runner/services/node_control.py`
- `runner/services/runner_manager.py`
- `runner/control_plane/service.py`
- `runner/control_plane/client.py`
- `runner/slot_manager/manager.py`
- `runner/slot_manager/state_store.py`
- `runner/runtime_launcher/launcher.py`
- `runner/app/interactive_verification_worker.py`
- `runner/app/worker/bot_runner/mt5_core.py`
- `runner/tools/mt5_attach_probe.py`
- `PRODUCT_HANDOFF_CLEANUP_TRACKER.md`

## 21. Current Phase-10 Operational Memory

Current practical operating shape:

- active phase uses `slot_01` -> `slot_10`
- `slot_11` -> `slot_15` are out of current phase
- MT5 terminals must run in Session `2`
- `node_control` / watchdog run in Session `0`
- verification goes through Linux -> Redis -> Windows queue -> Session 2 worker
- parking account is warm metadata only, not sticky owner
- warm pool and control-plane evidence live in:
  - `logs/warm_pool_report.json`
  - `logs/warm_slot_guard_status.json`
  - `runner/app/storage/control_plane/verifications/`
  - `runner/app/storage/control_plane/events/`
