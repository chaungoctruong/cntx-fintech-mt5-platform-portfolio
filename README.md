# CNTx labs Windows runner

Windows snapshot of the CNTx labs runner project for backup and source preservation.

Before changing Windows runner architecture, MT5 slot runtime, verification,
START/STOP flow, or cleanup paths, read:

- `AGENTS.md`
- `WINDOWS_RUNNER_CLUSTER_SPEC.md`
- `ARCHITECTURE_RUNNER.md`
- `docs/RUNNER_CONTROL_PLANE_SLOT_ARCHITECTURE.md`
- `docs/CURRENT_WINDOWS_RUNNER_PRODUCT_ARCHITECTURE.md`
- `docs/DEPRECATED_EXPERIMENTAL_PATHS.md`

Included:
- `runner/`
- `engineer/templates/`
- `nssm-2.24/`
- project scripts and requirements

Excluded from this backup:
- `engineer/slots/` runtime MT5 data
- `runner/logs/` logs
- local env / secret files
- transient cache files
