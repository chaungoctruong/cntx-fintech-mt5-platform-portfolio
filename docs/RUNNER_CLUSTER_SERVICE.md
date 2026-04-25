# Runner Cluster NSSM Service

This service recipe is the production-minded Windows entrypoint for the execution plane.
It runs:

```powershell
python runner\watchdog.py --mode cluster
```

The watchdog then keeps `runner.services.node_control` alive and restarts the cluster child if it exits.

This service is for the Windows runner cluster only.
Do not use it to manage unrelated systems such as bot-test terminals, leaderboard terminals, or other MT5 runtimes on the same VPS.

## Files

- [install_cluster_watchdog_nssm.ps1](C:/hethongspider/spider-windows/runner/install_cluster_watchdog_nssm.ps1)
- [START_CLUSTER_WATCHDOG.bat](C:/hethongspider/spider-windows/runner/START_CLUSTER_WATCHDOG.bat)

## Default Behavior

- default service name: `SpiderRunnerCluster`
- default watchdog mode: `cluster`
- default runner profile: `normal`
- default API port: `8811`
- default bridge port: `18811`
- working directory: repo root `C:\hethongspider\spider-windows`
- NSSM stdout/stderr logs:
  - `runner\logs\service\cluster_watchdog_out.log`
  - `runner\logs\service\cluster_watchdog_err.log`
- watchdog application logs:
  - `runner\logs\watchdog_cluster.log`

The installer is idempotent.
Running it again updates the existing NSSM service settings instead of creating duplicates.

## Quick Start

Install and start the service:

```powershell
cd C:\hethongspider\spider-windows\runner
.\START_CLUSTER_WATCHDOG.bat install
```

Check service status:

```powershell
.\START_CLUSTER_WATCHDOG.bat status
```

Read live runner status safely without touching foreign MT5 systems:

```powershell
cd C:\hethongspider\spider-windows
python runner\app\runner_live_status.py --pretty --include-slots
```

Restart the service:

```powershell
.\START_CLUSTER_WATCHDOG.bat restart
```

Remove the service:

```powershell
.\START_CLUSTER_WATCHDOG.bat remove
```

## PowerShell Installer

You can also call the installer directly:

```powershell
cd C:\hethongspider\spider-windows\runner
.\install_cluster_watchdog_nssm.ps1 -StartNow
```

Useful options:

- `-ServiceName SpiderRunnerCluster`
- `-RunnerProfile normal`
- `-ApiPort 8811`
- `-BridgePort 18811`
- `-NoAutoStart`
- `-Remove`

## Environment Overrides

The installer resolves repo-relative defaults first and supports env overrides:

- `SPIDER_NSSM`
- `SPIDER_PYTHON`
- `SPIDER_WATCHDOG`
- `SPIDER_CLUSTER_SERVICE`
- `RUNNER_PROFILE_CLASS`
- `RUNNER_API_PORT`
- `RUNNER_BRIDGE_PORT`
- `RUNNER_VERSION`     (defaults to repo-root `VERSION` file content)
- `RUNNER_GIT_SHA`     (defaults to `git rev-parse --short HEAD` if git is available)
- `RUNNER_BUILD_TIME`  (defaults to current UTC ISO8601 at install time)

The 3 `RUNNER_*` build identity vars are stamped into the NSSM service
environment so `node_control` reports them in the heartbeat / runner
registration payload (`payload.version` and `payload.capabilities.runner_*`).
This lets the Linux control plane canary deploy by version per runner node
and block routing to runners running stale code.

To verify the current runner build identity:

```powershell
cd C:\hethongspider\spider-windows
python -m runner.tools.print_version --pretty
```

Typical override example:

```powershell
$env:SPIDER_PYTHON = 'C:\hethongspider\spider-windows\.venv\Scripts\python.exe'
$env:SPIDER_CLUSTER_SERVICE = 'SpiderRunnerCluster'
$env:RUNNER_PROFILE_CLASS = 'normal'
.\install_cluster_watchdog_nssm.ps1 -StartNow
```

## How It Works

1. NSSM launches `python runner\watchdog.py --mode cluster`.
2. The watchdog supervises the `cluster` component only.
3. In `cluster` mode, watchdog starts:

```text
python -m runner.services.node_control --runner-profile <profile> --api-port <port> --bridge-port <port>
```

4. If `node_control` exits, the watchdog restarts it with backoff.
5. NSSM keeps the watchdog itself alive across Windows logoff, reboot, or process crash.

This gives two layers of protection:

- `NSSM` keeps the top-level watchdog service alive
- `watchdog.py --mode cluster` keeps `node_control` alive

## Operational Notes

- Keep the repo `.env` valid before starting the service.
- Run [runner/app/check_connectivity.py](C:/hethongspider/spider-windows/runner/app/check_connectivity.py) before first bring-up.
- This service complements per-slot MT5 recovery logic; NSSM keeps the watchdog alive, the watchdog keeps `node_control` alive, and cluster reconciliation handles per-slot MT5 liveness and recycle.
- If you run multiple Windows-side systems on the same machine, keep service names and ports isolated.

## Recommended Bring-Up Order

1. Verify `.env` and `TEMPLATES_ROOT`
2. Verify backend and Redis reachability
3. Install NSSM cluster watchdog service
4. Confirm `status` is `SERVICE_RUNNING`
5. Confirm `127.0.0.1:8811` and `127.0.0.1:18811` are listening
6. Tail:
   - `runner\logs\service\cluster_watchdog_out.log`
   - `runner\logs\watchdog_cluster.log`
7. Enqueue one verification job and one `START_BOT`

## Troubleshooting

If the service does not start:

1. Check `cluster_watchdog_err.log`
2. Check `watchdog_cluster.log`
3. Confirm `python.exe` path is valid
4. Confirm `nssm.exe` path is valid
5. Confirm repo root still contains `runner\watchdog.py`
6. Confirm no other service is binding `8811` or `18811`
7. Use [runner_live_status.py](C:/hethongspider/spider-windows/runner/app/runner_live_status.py) to confirm runner-owned terminals vs foreign terminals before any destructive MT5 debugging
