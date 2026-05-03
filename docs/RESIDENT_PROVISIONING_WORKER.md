# Resident Provisioning Worker

The resident provisioning worker replaces one-shot provisioning CLI as the IPC_READY authority.

## Responsibilities

- Own exactly one MT5 slot.
- Acquire `slot_terminal_ipc_lock` before touching MT5.
- Launch terminal from the slot directory in portable mode.
- Use demo/parking credential only from DPAPI/env/in-memory job payload.
- Never persist plaintext password into package, golden template, manifest, or logs.
- Check `terminal_info()`.
- Check `account_info()`.
- Require `account_info.login == expected_login`.
- Mark `ipc_ready=true` only after the check passes.
- Keep terminal warm.
- Recheck health periodically.
- Mark slot `DEGRADED` after two repeated `IPC_10003` or `IPC_10005`.

## Current Skeleton

- `runner/app/worker/resident_slot_worker.py`
- `runner/services/resident_slot_supervisor.py`
- `runner/tools/start_resident_slot_workers.py`

The tool defaults to dry-run. Use `--execute` only in a maintenance/sandbox window after DPAPI demo credential is loaded.

## Product Fail-Fast Timing

The production readiness path must feel smooth and must not wait indefinitely:

- default IPC attempts: 1
- hard max IPC attempts: 2
- default IPC timeout: 45 seconds
- hard max IPC timeout: 60 seconds
- total gate target: stop within about 1-2 minutes

If readiness is not proven inside that window, the worker marks the slot `DEGRADED` or `REJECTED`. The scheduler must pick another slot or return a clear capacity/status response.

CLI wrappers are maintenance tools only. Production readiness is the Python worker-owned path.

## Secret Policy

Credential may exist only in:

- DPAPI secret store
- environment of the current worker process
- temporary MT5 boot config while MT5 consumes it

Temporary config must be removed or overwritten after the healthcheck attempt.
