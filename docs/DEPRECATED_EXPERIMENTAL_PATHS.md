# Deprecated Experimental Windows Runner Paths

Status date: 2026-05-03

This document lists experimental paths that may still exist in code, reports, scripts, or storage artifacts. They are retained for audit and debugging unless a later approved cleanup moves them to quarantine.

None of these paths may be used as a product readiness gate.

## Bridge Track Removed From Active Tree

The MT5 Bridge Adapter EA track is no longer retained as an active fallback in
the repository tree. It was experimental and has been moved to cleanup
quarantine, along with its source, tools, tests, docs, and generated demo
templates, so it cannot be deployed accidentally by future agents.

```text
BRIDGE_STATUS = REMOVED_FROM_ACTIVE_TREE
PRIMARY_RUNTIME_PATH = PYTHON_WORKER
BRIDGE_DEPRECATED = YES_AS_ACTIVE_RUNTIME_PATH
BRIDGE_PRODUCTION_READY = NO
```

Bridge work must not resume unless the user explicitly approves restoring it from
quarantine and promotion still requires:

```text
HEARTBEAT = PASS
GET_ACCOUNT = PASS
PLACE_ORDER_DRY_RUN = PASS
NO_REAL_ORDER = YES
SECRET_SCAN = PASS
```

## Deprecated Product Gates

| Path or Logic | Status | Why Deprecated | Allowed Use |
|---|---|---|---|
| raw shell `mt5.initialize` probes | DEPRECATED | A shell attach can succeed or fail outside the worker ownership model and does not prove runtime START readiness. | Debug evidence only. |
| `prepare_account` as START gate | DEPRECATED | It can prepare or warm MT5 state but does not prove worker-owned `terminal_info` and `account_info.login` match. | Internal helper only, never readiness gate. |
| clean slot provisioning CLI | DEPRECATED AS PRODUCT GATE | The DBGMarkets clean/cold path has not produced proven IPC-ready runtime slots. | Maintenance experiment only. |
| 15-worker auto-spawn provisioning | DEPRECATED | Historical probe/retry artifacts show 15 unique slots hitting `IPC_HEALTH_TIMEOUT`. | Failure evidence only. |
| failed IPC-ready runtime base attempts | DEPRECATED | Runtime base reports record failed bootstrap/IPC evidence, including blocked IPC readiness. | Audit evidence only. |
| failed resident worker sandbox | DEPRECATED AS EVIDENCE | Resident/IPC sandbox artifacts did not establish scheduler-ready slots. | Review before quarantine. |
| `provisioning_login.ini` residue | DEPRECATED | Runtime credentials must not live as durable product gate files. | Quarantine candidate if inactive and reviewed. |

## Keep But Do Not Treat As Product Gate

| Component | Recommendation | Notes |
|---|---|---|
| `runner/app/worker/runtime_provisioning_worker.py` | DEPRECATE_BUT_KEEP | Keep for reference/controlled one-slot maintenance only until a product path proves clean provisioning. |
| `runner/app/worker/resident_slot_worker.py` | KEEP_CORE_WITH_CAUTION | Keep the worker ownership model, but do not claim production readiness until warm-slot START/STOP smoke passes. |
| `runner/tools/warm_slot_bootstrap.py` | KEEP_DOC_ONLY/MAINTENANCE | Useful to document sanitized warm bootstrap package work; not a START gate. |
| `docs/RESIDENT_PROVISIONING_WORKER.md` | KEEP_DOC_ONLY | Historical design context; current source of truth is `CURRENT_WINDOWS_RUNNER_PRODUCT_ARCHITECTURE.md`. |
| `docs/WARM_SLOT_BOOTSTRAP_RUNBOOK.md` | KEEP_DOC_ONLY | Keep as runbook, but runtime readiness still requires worker proof. |

## Removed From Active Tree

| Component | Removed In | Why Removed | Replacement |
|---|---|---|---|
| `runner/tools/provision_ipc_ready_slots.py` | 2026-05-03 old-logic cleanup | Leaf CLI for clean/cold IPC_READY provisioning could be confused with a product gate. The core worker module remains for controlled reference. | `runner/app/worker/runtime_provisioning_worker.py` for reviewed maintenance experiments only; runtime START still requires worker-owned evidence. |
| `runner/tools/probe_copy_rates_from.py` | 2026-05-03 old-logic cleanup | Standalone raw MT5 attach/rates probe hardcoded `slot_01` and lived outside the runtime START path. | `runner/tools/mt5_runtime_health.py` and `runner/tools/mt5_attach_probe.py` for bounded diagnostics, never product readiness gates. |
| MT5 Bridge Adapter EA track | 2026-05-03 bridge cleanup | Experimental bridge code/docs/tools/templates could be mistaken for a go-live path even though heartbeat/get-account/dry-run never passed. | Primary runtime remains Python worker with worker-owned MT5 IPC until a separately approved replacement is proven. |

## Quarantine Candidates After User Approval

The following categories should be quarantined only after explicit user approval and secret review:

- `runner/app/storage/worker_login_probe_*`
- old runtime sandbox test runs under `ops/mt5_product_package/runtime_sandboxes/`
- failed runtime base reports under `ops/mt5_product_package/runtime_base_reports/`
- resident worker sandbox/certification artifacts under `ops/resident_worker_*`
- old warm slot bootstrap reports under `ops/warm_slot_bootstrap_reports/`
- old active job copies inside test/sandbox folders
- inactive `provisioning_login.ini` files, if any are found outside active slots

Quarantine destination:

```text
C:\hatang\ops\cleanup_quarantine\<timestamp>\
```

## Do Not Touch

- `.env`
- DPAPI secret storage
- `engineer/slots/slot_01` through `slot_15`
- active verify workers
- broker packages and source templates
- Linux/backend configuration
- fresh production logs needed for evidence
