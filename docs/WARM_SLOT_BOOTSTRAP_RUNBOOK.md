# Warm Slot Bootstrap Runbook

Clean broker packages are still required, but they are not enough for production runtime on every MT5 build. Some terminals need a warm runtime footprint before Python IPC becomes reliable.

The product flow is:

```text
clean broker package
-> warm slot bootstrap candidate
-> resident worker certification
-> ipc_ready=true
-> runtime pool
```

## Invariant

Every runtime slot must keep this ownership rule:

```text
1 account -> 1 deployment -> 1 slot -> 1 terminal64.exe -> 1 resident worker owns MT5
```

The worker receives login/password/server from the secure runtime command path. The source of truth remains PostgreSQL through the Linux control plane. Windows must not bake production passwords into slot folders.

## What Warm Bootstrap Does

Warm bootstrap audits known-good warm slots and captures their launch/config/cache pattern into a package under:

```text
engineer/runtime_bases/
```

It can keep broker/server cache and MT5 runtime footprint. By default it quarantines `accounts.dat` so account state is not silently copied into new runtime slots.

## What Warm Bootstrap Does Not Do

- It does not make a slot `IPC_READY`.
- It does not replace the resident worker.
- It does not place orders.
- It does not click MT5 UI.
- It does not log secrets.
- It does not let START use a slot without `ipc_ready=true`.

## Certification Gate

After cloning from a warm bootstrap, each slot must still pass resident-worker certification:

```text
resident worker owns slot
-> credential-first login
-> terminal_info OK
-> account_info OK
-> account_info.login == expected
-> mark ipc_ready=true
```

If the slot returns `IPC_10003` or `IPC_10005` twice, mark it `DEGRADED` or `REJECTED` and keep it out of the runtime pool.

## Tool

Use the Python tool for audit/build planning:

```powershell
python -m runner.tools.warm_slot_bootstrap --source-slots 1-9 --target-slots 10-15 --build-base --apply-base --pretty
```

The tool refuses to apply over running or degraded target slots. Stop/quarantine those slots intentionally before rebuilding them.
