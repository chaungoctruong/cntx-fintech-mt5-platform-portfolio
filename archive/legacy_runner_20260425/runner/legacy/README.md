# Runner Legacy Compatibility

This directory holds compatibility wrappers for the old split-stack startup
model.

These files are not part of the product startup surface:

- `02_CHI_DUNG_KHI_FIX_GATEWAY.bat`
- `03_CHI_DUNG_KHI_FIX_ORCHESTRATOR.bat`
- `support_install_orchestrator_task.ps1`

Preferred production entrypoint:

- `../START_CLUSTER_WATCHDOG.bat`

Keep these files only to avoid breaking old manual operator flows.
