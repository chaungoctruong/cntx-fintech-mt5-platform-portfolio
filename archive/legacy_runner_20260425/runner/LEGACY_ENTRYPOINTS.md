# Legacy Entrypoints

These files are kept only for operator compatibility and should not be treated
as the product startup surface.

Preferred production entrypoint:

- `START_CLUSTER_WATCHDOG.bat`

Legacy compatibility wrappers:

- `01_BAT_CHINH_BAM_FILE_NAY.bat`
- `02_CHI_DUNG_KHI_FIX_GATEWAY.bat`
- `03_CHI_DUNG_KHI_FIX_ORCHESTRATOR.bat`
- `support_install_orchestrator_task.ps1`
- `legacy/*`

Rules:

- Do not point new docs or install flows at the legacy split-stack path.
- Keep legacy wrappers only as thin compatibility shims or break-glass tools.
- The default watchdog mode should remain `cluster`.
