# Linux Backend Read-Only Rule And Sticky Slot Release Handoff

Date: 2026-04-27
Workspace: `C:\hethongspider`

## Rule For Future Agents

`C:\hethongspider\reference-repos\hethonglinuxbackend` is a read-only Linux backend reference repo for Windows-side work.

Do not edit, format, commit, push, delete, or create Linux backend files from this Windows workspace.
The real Linux backend source of truth lives on the Linux side, so Windows-local edits can drift from the deployed system.

When a Windows-side investigation finds that Linux backend code needs a change, create a Markdown handoff under `spider-windows\docs\` and send it to the Linux team.
The Linux team should apply the change in the real Linux project, run Linux tests there, and push from that environment.

Existing accidental local Linux backend edits made on 2026-04-27 are intentionally not reverted here.
Future agents must not expand those Linux edits.

## Prompt Gui Team Linux

Copy prompt duoi day vao task/project cua team Linux.

~~~text
Team Linux, vui long implement logic release sticky slot sau 00:00 ngay hom sau trong repo Linux backend that.

Boi canh san pham:
- Khi user tat bot, MT5/account/slot van o do trong ngay, bot khong trade nua.
- Slot do dang sticky voi account de user co the start lai nhanh trong cung ngay.
- Sau 00:00 theo timezone `Asia/Ho_Chi_Minh`, neu slot van idle/stopped va khong con deployment active, backend tu release sticky binding de slot nhuong cho user khac khi full slot.

Yeu cau an toan:
- Linux van chi la control plane. Khong them logic trade, khong goi broker/MT5 truc tiep.
- Khong dong lenh, khong dong position, khong kill MT5, khong xoa runner physical slot.
- Chi release binding/reservation trong DB khi slot that su idle.
- Khong release neu account dang co deployment active/running/starting.
- Khong release neu account hoac slot dang co verification job `pending` hoac `dispatched`.
- Co config bat/tat, timezone, batch size.
- Co log so luong release.
- Co test repository/reconciler/schema.

Config can them trong `backend_ai/backend/app/settings.py`:

```python
CONTROL_PLANE_RUNNER_STALE_SEC: int = 180
CONTROL_PLANE_DEPLOYMENT_STALE_SEC: int = 180
STICKY_SLOT_MIDNIGHT_RELEASE_ENABLED: bool = True
STICKY_SLOT_MIDNIGHT_RELEASE_TIMEZONE: str = "Asia/Ho_Chi_Minh"
STICKY_SLOT_MIDNIGHT_RELEASE_BATCH_SIZE: int = 500
CONTROL_PLANE_EVENT_CONSUMER_ENABLED: bool = True
```

Schema/index can them trong `backend_ai/backend/init_pg_schema.py`:

```python
(
    "idx_account_slot_bindings_sticky_release",
    "ON account_slot_bindings(last_used_at, updated_at, id) "
    "WHERE is_current = TRUE AND is_sticky = TRUE AND binding_state = 'sticky'",
),
```

Va trong SQL bootstrap table/index:

```sql
CREATE INDEX IF NOT EXISTS idx_account_slot_bindings_sticky_release
    ON account_slot_bindings(last_used_at, updated_at, id)
    WHERE is_current = TRUE AND is_sticky = TRUE AND binding_state = 'sticky';
```

Repository method can them vao `backend_ai/backend/app/repositories/control_plane_repository.py`.
Method nay dung cac helper/constant hien co trong file nhu `_norm`, `_safe_int`, `_ACTIVE_RUNNER_DEPLOYMENT_STATUSES`, va `self._store._with_retry_locked`.

```python
def release_expired_sticky_slot_bindings(
    self,
    *,
    timezone_name: str,
    batch_size: int = 500,
) -> dict[str, int]:
    tz_name = _norm(timezone_name) or "Asia/Ho_Chi_Minh"
    try:
        batch_i = int(batch_size)
    except Exception:
        batch_i = 500
    batch_i = max(1, min(batch_i, 5000))

    def _do(con: Any, cur: Any) -> dict[str, int]:
        cur.execute(
            """
            WITH cutoff AS (
                SELECT (date_trunc('day', NOW() AT TIME ZONE %s) AT TIME ZONE %s) AS ts
            ),
            expired AS (
                SELECT b.id, b.account_id, b.runner_id, b.slot_id
                FROM account_slot_bindings b
                JOIN runner_slots s
                  ON s.runner_id = b.runner_id
                 AND s.slot_id = b.slot_id
                CROSS JOIN cutoff
                WHERE b.is_current = TRUE
                  AND b.is_sticky = TRUE
                  AND b.binding_state = 'sticky'
                  AND COALESCE(b.last_used_at, b.updated_at, b.created_at) < cutoff.ts
                  AND s.current_account_id IS NULL
                  AND NOT EXISTS (
                      SELECT 1
                      FROM bot_deployments d
                      WHERE d.account_id = b.account_id
                        AND d.status = ANY(%s)
                  )
                  AND NOT EXISTS (
                      SELECT 1
                      FROM account_verification_jobs v
                      WHERE v.status IN ('pending', 'dispatched')
                        AND (
                            v.account_id = b.account_id
                            OR (v.runner_id = b.runner_id AND v.slot_id = b.slot_id)
                        )
                  )
                ORDER BY COALESCE(b.last_used_at, b.updated_at, b.created_at) ASC, b.id ASC
                LIMIT %s
                FOR UPDATE OF b SKIP LOCKED
            ),
            released AS (
                UPDATE account_slot_bindings b
                SET binding_state = 'released',
                    is_sticky = FALSE,
                    is_current = FALSE,
                    updated_at = NOW()
                FROM expired e
                WHERE b.id = e.id
                RETURNING b.account_id, b.runner_id, b.slot_id
            ),
            released_slots AS (
                UPDATE runner_slots s
                SET current_account_id = NULL,
                    status = CASE
                        WHEN s.status = 'allocated' THEN 'ready'
                        ELSE s.status
                    END,
                    metadata_json = jsonb_strip_nulls(
                        (
                            COALESCE(s.metadata_json, '{}'::jsonb)
                                - 'sticky_account_id'
                                - 'reserved_account_id'
                                - 'account_id'
                                - 'active_account_id'
                                - 'deployment_id'
                        ) || jsonb_build_object(
                            'available_for_new_account', TRUE,
                            'sticky_release_reason', 'midnight_idle_expiry',
                            'sticky_released_account_id', r.account_id::TEXT,
                            'sticky_released_at', NOW()
                        )
                    ),
                    updated_at = NOW()
                FROM released r
                WHERE s.runner_id = r.runner_id
                  AND s.slot_id = r.slot_id
                  AND s.current_account_id IS NULL
                RETURNING s.runner_id, s.slot_id
            )
            SELECT
                (SELECT COUNT(*) FROM released) AS released_bindings,
                (SELECT COUNT(*) FROM released_slots) AS released_slots
            """,
            (
                tz_name,
                tz_name,
                list(_ACTIVE_RUNNER_DEPLOYMENT_STATUSES),
                batch_i,
            ),
        )
        row = dict(cur.fetchone() or {})
        return {
            "expired_sticky_bindings": _safe_int(row.get("released_bindings"), 0),
            "expired_sticky_slots": _safe_int(row.get("released_slots"), 0),
        }

    return self._store._with_retry_locked(_do)
```

Reconciler can goi method tren trong `backend_ai/backend/app/monitoring/control_plane_reconciler.py`.
Them helper:

```python
def _sticky_midnight_release_enabled() -> bool:
    return bool(getattr(settings, "STICKY_SLOT_MIDNIGHT_RELEASE_ENABLED", True))
```

Trong `reconcile_once()`, sau `reconcile_runtime_health(...)`, them:

```python
if _sticky_midnight_release_enabled() and hasattr(self._repo, "release_expired_sticky_slot_bindings"):
    release_result = self._repo.release_expired_sticky_slot_bindings(
        timezone_name=str(
            getattr(settings, "STICKY_SLOT_MIDNIGHT_RELEASE_TIMEZONE", "Asia/Ho_Chi_Minh")
            or "Asia/Ho_Chi_Minh"
        ),
        batch_size=int(getattr(settings, "STICKY_SLOT_MIDNIGHT_RELEASE_BATCH_SIZE", 500) or 500),
    )
    result = {**dict(result), **dict(release_result or {})}
    if int(result.get("expired_sticky_bindings") or 0) > 0:
        log.info("Released expired sticky slot bindings: %s", release_result)
```

Tests can co:
- Repository test: release sticky binding cu hon cutoff khi slot idle.
- Repository test: khong release neu `runner_slots.current_account_id` con account active.
- Repository test: khong release neu co active deployment.
- Repository test: khong release neu co verification job `pending` hoac `dispatched`.
- Reconciler test: khi config enabled, `reconcile_once()` goi `release_expired_sticky_slot_bindings()` va merge keys `expired_sticky_bindings`, `expired_sticky_slots`.
- Reconciler test: khi config disabled, khong goi release method.
- Schema/bootstrap test: co index `idx_account_slot_bindings_sticky_release`.

Verification commands de xuat trong Linux repo:

```bash
python -m unittest \
  backend_ai.backend.tests.test_control_plane_reconciler \
  backend_ai.backend.tests.test_control_plane_repository_sticky_release \
  backend_ai.backend.tests.test_schema_bootstrap_logging -v

python -m compileall \
  backend_ai/backend/app/monitoring/control_plane_reconciler.py \
  backend_ai/backend/app/repositories/control_plane_repository.py \
  backend_ai/backend/app/settings.py \
  backend_ai/backend/init_pg_schema.py
```

Expected behavior sau khi deploy:
- Truoc 00:00: stopped bot van giu sticky slot/account, bot khong trade.
- Sau 00:00: neu slot idle, khong active deployment, khong pending verification, binding chuyen `released`, slot metadata xoa sticky/account reservation va set `available_for_new_account=true`.
- Neu slot/account dang chay bot hoac dang verify, khong release.
- Windows runner van la execution plane; Linux chi cap nhat control-plane binding.
~~~

## Windows Coordination Note

Windows runner side has matching local logic names:

- `runner/app/shared/config.py`: `STICKY_SLOT_MIDNIGHT_RELEASE_ENABLED`, `STICKY_SLOT_MIDNIGHT_RELEASE_TIMEZONE`
- `runner/slot_manager/manager.py`: `release_expired_sticky_slots(...)`
- `runner/models/slot_runtime.py`: `release_sticky_reservation(...)`

After Linux applies the backend change, verify that Linux DB sticky binding and Windows slot metadata agree after the first post-midnight reconcile cycle.
