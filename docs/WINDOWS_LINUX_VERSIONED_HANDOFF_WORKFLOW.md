# Windows/Linux Versioned Handoff Workflow

This workflow is mandatory for Windows runner debugging and fixes that touch or depend on the Linux control-plane contract.

## Scope

Windows runner repo:

- `https://github.com/chaungoctruong/hethongwindownsmt5`

Linux control-plane reference repo:

- `https://github.com/chaungoctruong/hethonglinuxbackend`

Local reference paths on the Windows runner host:

- Windows runtime repo: `C:\hethongspider\spider-windows`
- Linux read-only reference repo: `C:\hethongspider\reference-repos\hethonglinuxbackend`

Windows may read the Linux repo to understand API contracts, Redis payloads, runner heartbeat/event ingest, sticky binding, deployment package format, verification jobs, bot catalog, and ops summaries.

Windows must not edit, format, commit, or push Linux code from this workspace.
If a fix requires Linux backend changes, create a Markdown handoff or patch proposal in `spider-windows\docs\` and send it to the Linux team to apply in the real Linux project.

## Pre-Debug Checklist

Before every debug or fix:

1. Refresh and capture Windows source state first.

The Windows runner code being debugged must be the latest known Windows source, not an old local checkout. If another agent or engineer has pushed Windows changes, update/read those changes before making any conclusion.

```powershell
cd C:\hethongspider\spider-windows
git fetch origin
git status --short
git log --oneline -n 3
```

If the Windows worktree is clean:

```powershell
git pull --ff-only
git log --oneline -n 3
```

If the Windows worktree is dirty, do not pull over it blindly. Record the dirty state, compare against `origin/main`, and say `Windows local code chua sync` if the local checkout cannot be safely updated:

```powershell
git log --oneline HEAD..origin/main -n 10
git status --short
```

Record:

- `windows_commit_before`
- `windows_origin_commit_checked`
- `windows_worktree_clean: yes/no`

2. If the issue depends on Linux behavior, refresh and capture the Linux reference repo next.

The Linux control-plane contract being read must be the latest known Linux source, not an old local checkout. If another agent or engineer has pushed Linux changes, update/read those changes before making any conclusion.

```bash
cd C:\hethongspider\reference-repos\hethonglinuxbackend
git fetch origin
git status --short
git log --oneline -n 3
```

If the Linux worktree is clean:

```bash
git pull --ff-only
git log --oneline -n 3
```

If the Linux worktree is dirty, do not pull over it blindly. Record the dirty state, compare against `origin/main`, and say `Linux local code chua sync` if the local checkout cannot be safely updated:

```bash
git log --oneline HEAD..origin/main -n 10
git status --short
```

Record:

- `linux_commit_checked`
- `linux_origin_commit_checked`
- `linux_worktree_clean: yes/no`

3. Read relevant Linux contract files before reasoning about contract behavior:

- `AGENTS.md`
- `docs/WINDOWS_RUNNER_DEBUG_WORKFLOW.md`
- `docs/linux-backend-control-plane-mt5-directive.md`
- runner internal API routes
- deployment package endpoint
- verification job and result callback code
- command delivery lifecycle
- heartbeat/event ingest code
- bot catalog/register/heartbeat code
- sticky binding and ops-summary code

4. If there is a runtime failure, record every known correlation field:

- `account_id`
- `verification_job_id`
- `deployment_id`
- `command_id`
- `runner_id`
- `slot_id`
- failure time in `+07`

## Investigation Rules

- Do not log MT5 passwords.
- Do not log GitHub tokens, backend API keys, Redis passwords, or other secrets.
- Do not clear Redis or DB.
- Do not run `START_BOT` or `STOP_BOT` canaries unless explicitly approved.
- Do not restart `node_control`, `warm_guard`, Windows services, backend service, or Telegram webhook unless explicitly approved.
- Start with read-only evidence:
  - scrubbed logs
  - runner heartbeat
  - Redis queue length
  - slot registry state
  - active/pending runtime state
  - deployment/verification/command ids

UI symptoms are not source of truth. Source of truth is Linux DB, Redis queue state, Windows runtime state, and event/callback evidence.

## Contract Rules

Keep these contracts unless a user-approved cross-repo change says otherwise:

- verification queue: `mt5:runner:{runner_id}:verification`
- command queue: `mt5:runner:{runner_id}:commands`
- `START_BOT` hydrates via `GET /api/v2/runner/deployments/{deployment_id}/package`
- `BOT_STARTED` and `BOT_STOPPED` include `deployment_id`, `account_id`, `runner_id`, `slot_id`, and `command_id`
- bot metadata priority: `bot.bot_name` -> `deployment.bot_name` -> `deployment.bot_code`
- plaintext credentials must not be placed in Redis command queue
- if credentials are needed, the runner fetches them from a Linux internal secure endpoint

If a fix requires Linux contract changes, do not patch around it blindly in Windows. Report:

- changed field
- endpoint
- whether it is backward-compatible or breaking
- likely Linux file/module owner

Set `needs_linux_change: yes` in the handoff report.

## Windows Fix Rules

When the root cause is Windows:

1. Keep the patch scoped to Windows runner.
2. Do not change Linux contract without explicit approval.
3. Run relevant tests.
4. Run a minimal secret scan before commit:

```powershell
rg -n --hidden -g '!/.git' -g '!venv/**' -g '!.venv/**' -g '!__pycache__/**' -g '!logs/**' -g '!runner/logs/**' -g '!engineer/slots/**' "github_pat_|BOT_TOKEN|TELEGRAM|BACKEND_API_KEY|DATABASE_URL|REDIS_URL|PASSWORD=|password=|MT5_PASSWORD|ENCRYPTION_KEY|api_key|secret" .
```

5. Do not commit:
   - `.env`
   - logs
   - runtime storage
   - MT5 passwords
   - backend API keys
   - Redis passwords
   - GitHub tokens

6. Commit and push only after tests and scan are acceptable.

If code has not been pushed, say: `Windows code chua push`.

## Required Report Format

Use this format after every debug/fix:

```text
linux_commit_checked:
linux_origin_commit_checked:
linux_worktree_clean:
windows_commit_before:
windows_origin_commit_checked:
windows_worktree_clean:
windows_commit_after:
bug:
account_id:
verification_job_id:
deployment_id:
command_id:
runner_id:
slot_id:
queue_state:
slot_state:
runtime_state:
root_cause:
fix_owner: Windows/Linux/Frontend/Ops
files_changed:
tests:
needs_linux_change: yes/no
linux_contract_notes:
canary_needed: yes/no
notes:
```

## Product Goals

- MT5 account verification returns in a few seconds when the warm slot is healthy.
- Bot start/stop is visible to the Mini App in a few seconds.
- Linux remains the control plane.
- Windows remains the execution plane.
- Sticky binding must not drift between Linux and Windows.
- Mini App bot catalog must match the bot catalog sent by Windows to Linux.
