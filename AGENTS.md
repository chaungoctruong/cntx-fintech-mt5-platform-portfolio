# Mandatory Blueprint For All Future Work

Read this file before changing code, designing architecture, or running automation in this repository.
After reading this file, also read `WINDOWS_RUNNER_CLUSTER_SPEC.md` before touching the Windows runner architecture, slot runtime, MT5 execution flow, or bot execution lifecycle.
After those two files, read `ARCHITECTURE_RUNNER.md` before modifying the implemented execution-plane modules under `runner/`.
For Linux control-plane, Redis queue, Windows runner, slot, sticky, or parking behavior, also read `docs/RUNNER_CONTROL_PLANE_SLOT_ARCHITECTURE.md`.
For any Windows runner debug/fix that may depend on Linux control-plane behavior, also follow `docs/WINDOWS_LINUX_VERSIONED_HANDOFF_WORKFLOW.md`.

## Workspace Safety Boundary

This repository may be hosted on a Windows machine that is running other important background systems.

- Only operate inside `C:\hethongspider`.
- Do not inspect or modify processes, services, tasks, applications, or folders outside this workspace.
- Do not run broad system-wide commands unless the user explicitly asks for that exact action.
- If any requested step would go outside `C:\hethongspider`, stop and ask the user first.

## Source Of Truth

This project follows the user-provided blueprint: `Codex - SaaS Bot MT5`.
If any local code conflicts with that blueprint, follow the blueprint first.
For Windows execution-plane work, `WINDOWS_RUNNER_CLUSTER_SPEC.md` is a mandatory companion source of truth.
`ARCHITECTURE_RUNNER.md` documents the concrete module layout, start/stop flow, sticky slot behavior, state machine, and test commands that the repo currently implements.
`docs/RUNNER_CONTROL_PLANE_SLOT_ARCHITECTURE.md` defines the target product contract across Linux control plane, Redis queues, Windows runner nodes, MT5 slots, sticky ownership, and parking semantics.

## Linux Backend Reference Is Read-Only

The local checkout at `C:\hethongspider\reference-repos\hethonglinuxbackend` is only for reading Linux control-plane contracts.
Agents working from this Windows workspace must not modify Linux backend files, even when a fix appears to belong on Linux.
When a Linux backend change is needed, write a Markdown handoff or patch proposal under `spider-windows\docs\` and ask the Linux team to apply it in the real Linux project.
Do not continue or expand the accidental local Linux backend edits that were made on 2026-04-27 unless the user explicitly changes this rule.

## Non-Negotiable Rules

1. Linux backend is the control plane only.
It handles API, auth, billing, bot deployment, account registry, scheduling, routing, risk, audit, config, queue, metrics, and secrets.
It must not contain direct broker execution logic.

2. Bot logic lives in Python or C++ worker runtime inside the Windows runner slot.
Trading strategy, indicators, DCA, SMC, EMA, SL, TP, and bot runtime decisions belong there.

3. MT5 is only the execution adapter layer.
MT5 sends orders to broker, receives fills and position updates, and should not own business logic.

4. Queue and execution are isolated by account.
One active account maps to one slot.
One slot maps to one dedicated MT5 instance.
Failure in one slot must not take down the whole node.

5. When user presses start, runner must start the bot quickly on the assigned runner and slot.
Backend validates, stores config, fetches the selected bot package, then scheduler binds account to runner and slot.

6. Bot packages come from the bot repository, not from ad hoc logic mixed into backend.
Each bot package should keep bot code, metadata, config, version, and profile information.

7. Prefer bot runtime profiles such as `Light`, `Normal`, and `Heavy` when designing scheduling or resource usage.

8. MT5 should be minimized for RAM efficiency.
UI, chart, and extra bars are not required for bot logic.
Bot logic must not depend on MT5 UI state.

9. Scale by adding runner nodes, not by breaking slot isolation.

10. Final architecture goal:
Do not let the system collapse when scaling to many users and many different bots.
Bot logic stays in Python/C++.
MT5 stays as the execution layer.

11. Always use PostgreSQL for persistent system-of-record data.
Control-plane relational data such as accounts, bot deployment metadata, slot bindings, audit history, runtime state snapshots, and durable business records should use PostgreSQL.
Do not introduce SQLite or another relational database as the primary persistent store for this project.

## Required Pre-Work Checklist

Before any implementation, refactor, debugging, or AI automation:

- Read this file fully.
- Read `WINDOWS_RUNNER_CLUSTER_SPEC.md` fully before editing runner execution-plane code.
- Read `ARCHITECTURE_RUNNER.md` before changing the implemented runner modules or tests.
- Read `docs/RUNNER_CONTROL_PLANE_SLOT_ARCHITECTURE.md` before changing scheduler integration, verification, START/STOP, sticky slot selection, runner queues, or parking behavior.
- Confirm the change keeps backend as control plane only.
- Confirm bot logic stays in worker runtime, not in MT5 or Linux orchestration.
- Confirm account, queue, slot, and MT5 isolation are preserved.
- Confirm event, status, heartbeat, and logs still flow back to the control plane and Mini App.
- Confirm the change does not weaken scale-out design.
- Do not declare the Windows runner work complete until the acceptance criteria in `WINDOWS_RUNNER_CLUSTER_SPEC.md` are satisfied.

## Safe Default Decision

If there is uncertainty, choose the option that preserves:

- backend orchestration only
- worker-owned bot logic
- MT5 as adapter only
- one-account-per-slot isolation
- scale by runner nodes
