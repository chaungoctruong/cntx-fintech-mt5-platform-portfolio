from __future__ import annotations

import time
from typing import Any

from runner.app.shared.terminal_process import terminal_pids_for_path
from runner.models.slot_runtime import SlotFailureCategory, SlotRuntimeRecord, SlotState


def _slot_number(slot_id: Any) -> int | None:
    raw = str(slot_id or "").strip().lower()
    if not raw:
        return None
    digits = ""
    if raw.startswith(("slot-", "slot_")):
        digits = raw[5:]
    elif raw.startswith("slot"):
        digits = raw[4:]
    elif raw.isdigit():
        digits = raw
    digits = "".join(ch for ch in digits if ch.isdigit())
    if not digits:
        return None
    try:
        return int(digits)
    except Exception:
        return None


def slot_storage_id(slot_id: Any) -> str:
    raw = str(slot_id or "").strip()
    if not raw:
        return ""
    number = _slot_number(raw)
    if number is not None:
        return f"slot_{number:02d}"
    return raw.replace("-", "_")


def slot_contract_id(slot_id: Any) -> str:
    raw = str(slot_id or "").strip()
    if not raw:
        return ""
    number = _slot_number(raw)
    if number is not None:
        return f"slot-{number:02d}"
    return raw.replace("_", "-")


def slot_control_plane_state(state: SlotState | str | None) -> str:
    raw = str(state.value if isinstance(state, SlotState) else state or "").strip().upper()
    if raw in {
        SlotState.EMPTY.value,
        SlotState.CREATED.value,
        SlotState.SEEDED.value,
        SlotState.IPC_READY.value,
        SlotState.WARM_IDLE.value,
        SlotState.READY.value,
        SlotState.STOPPED.value,
    }:
        return "ready"
    if raw in {
        SlotState.PROVISIONING.value,
        SlotState.RESIDENT_STARTING.value,
        SlotState.TERMINAL_LAUNCHED.value,
        SlotState.IPC_CHECKING.value,
        SlotState.RESERVED.value,
        SlotState.PREPARING.value,
        SlotState.VERIFYING.value,
        SlotState.ACTIVE.value,
        SlotState.RUNNING.value,
        SlotState.STOPPING.value,
        SlotState.EXECUTOR_PREPARING.value,
        SlotState.EXECUTOR_READY.value,
        SlotState.LISTENING.value,
        SlotState.EXECUTOR_STOPPING.value,
    }:
        return "allocated"
    if raw in {SlotState.DEGRADED.value, SlotState.REBUILDING.value}:
        return "degraded"
    if raw in {SlotState.BROKEN.value, SlotState.REJECTED.value, SlotState.EXECUTOR_BROKEN.value}:
        return "broken"
    return raw.lower() or "unknown"


def _safe_float(value: Any) -> float:
    try:
        return float(value or 0.0)
    except Exception:
        return 0.0


def _truthy(value: Any) -> bool:
    return str(value or "").strip().lower() in {"1", "true", "yes", "on"}


def _terminal_preserved(record: SlotRuntimeRecord) -> bool:
    return _truthy(record.metadata.get("terminal_preserved")) or _safe_float(
        record.metadata.get("terminal_preserved_at")
    ) > 0.0


def _terminal_pid(record: SlotRuntimeRecord) -> int:
    try:
        metadata_pid = int(record.metadata.get("terminal_pid") or 0)
    except Exception:
        metadata_pid = 0
    if metadata_pid > 0:
        return metadata_pid
    terminal_path = str(record.terminal_path or "").strip()
    if not terminal_path:
        return 0
    try:
        pids = terminal_pids_for_path(terminal_path)
    except Exception:
        return 0
    return int(pids[0]) if pids else 0


def _legacy_standby_ready(record: SlotRuntimeRecord) -> bool:
    prefix = "park" + "ing_"
    state = str(record.metadata.get(prefix + "state") or "").strip().lower()
    if state not in {"logged_in", "ready", "warm", "idle"}:
        return False
    if _truthy(record.metadata.get(prefix + "is_sticky_owner")):
        return False
    if _truthy(record.metadata.get(prefix + "allow_trading")):
        return False
    return True


def _reusable_ready_without_ipc(record: SlotRuntimeRecord) -> bool:
    if _legacy_standby_ready(record):
        return True
    if _safe_float(record.metadata.get("sticky_released_at")) > 0.0:
        return True
    return False


def _resident_worker_block_reason(
    record: SlotRuntimeRecord,
    *,
    now: float,
    require_resident_worker_for_start: bool = True,
    resident_worker_freshness_sec: float = 120.0,
) -> str:
    if not bool(record.metadata.get("ipc_ready", False)):
        return ""
    if not require_resident_worker_for_start:
        return ""
    if not bool(record.metadata.get("resident_worker_owner", False)):
        return "slot_resident_worker_missing"
    if int(record.metadata.get("resident_worker_pid") or 0) <= 0:
        return "slot_resident_worker_missing"
    freshness_sec = max(0.0, float(resident_worker_freshness_sec or 0.0))
    if freshness_sec > 0.0:
        heartbeat_at = _safe_float(record.metadata.get("resident_worker_heartbeat_at"))
        if heartbeat_at <= 0.0 or (float(now) - heartbeat_at) > freshness_sec:
            return "slot_resident_worker_stale"
    return ""


def _available_for_new_account(
    record: SlotRuntimeRecord,
    *,
    now: float | None = None,
    require_resident_worker_for_start: bool = True,
    resident_worker_freshness_sec: float = 120.0,
    clean_slot_start_allowed: bool = False,
) -> bool:
    observed_at = float(now if now is not None else time.time())
    if slot_control_plane_state(record.state) != "ready":
        return False
    if record.binding:
        return False
    if _terminal_preserved(record):
        return False
    # PRODUCT LOCK: sticky_account_id is only historical affinity. A new
    # customer may replace the previous customer on the same warm MT5 slot as
    # long as there is no active binding.
    if "ipc_ready" in record.metadata and not bool(record.metadata.get("ipc_ready", False)):
        return False
    if _resident_worker_block_reason(
        record,
        now=observed_at,
        require_resident_worker_for_start=require_resident_worker_for_start,
        resident_worker_freshness_sec=resident_worker_freshness_sec,
    ):
        return False
    if bool(clean_slot_start_allowed):
        return True
    # PRODUCT LOCK: a Windows MT5 runtime slot is not available just because
    # the folder exists or MT5 can be opened. START_BOT for Python/MT5 runtimes
    # requires a slot that has already passed the worker-owned IPC_READY gate.
    return bool(record.metadata.get("ipc_ready", False)) or _reusable_ready_without_ipc(record)


def _supported_runtime_adapters(record: SlotRuntimeRecord) -> list[str]:
    supported: list[str] = []
    if bool(record.metadata.get("ipc_ready", False)):
        supported.append("python_mt5_ipc")
    return supported


def _login_slot_reserved(record: SlotRuntimeRecord) -> bool:
    return bool(record.metadata.get("prepare_account_pending")) or (
        record.binding is not None
        and str(record.binding.bot_name or "").strip().lower() == "prepare_account"
    )


def _login_slot_ttl_sec(record: SlotRuntimeRecord) -> int:
    try:
        return max(1, int(float(record.metadata.get("login_slot_ttl_sec") or 300)))
    except Exception:
        return 300


def _login_slot_prepared_at(record: SlotRuntimeRecord) -> float:
    return max(
        _safe_float(record.metadata.get("login_slot_prepared_at")),
        _safe_float(record.metadata.get("prepared_at")),
    )


def _login_slot_expires_at(record: SlotRuntimeRecord) -> float:
    explicit = max(
        _safe_float(record.metadata.get("login_slot_expires_at")),
        _safe_float(record.metadata.get("prepared_expires_at")),
    )
    if explicit > 0.0:
        return explicit
    prepared_at = _login_slot_prepared_at(record)
    if prepared_at > 0.0:
        return prepared_at + float(_login_slot_ttl_sec(record))
    return 0.0


def _login_slot_claimable(record: SlotRuntimeRecord, *, now: float) -> bool:
    if not _login_slot_reserved(record):
        return False
    if not (record.binding and str(record.binding.account_id or "").strip()):
        return False
    expires_at = _login_slot_expires_at(record)
    if expires_at > 0.0 and float(now) >= expires_at:
        return False
    status = str(record.metadata.get("login_slot_status") or "").strip().lower()
    return (
        _truthy(record.metadata.get("login_slot_claimable"))
        or _truthy(record.metadata.get("login_slot_ready_for_start"))
        or status in {"prepared", "verified", "claimable"}
        or _login_slot_prepared_at(record) > 0.0
        or _safe_float(record.metadata.get("login_slot_verified_at")) > 0.0
    )


def _login_slot_status(record: SlotRuntimeRecord, *, now: float) -> str:
    if not _login_slot_reserved(record):
        return ""
    expires_at = _login_slot_expires_at(record)
    if expires_at > 0.0 and float(now) >= expires_at:
        return "expired"
    if _login_slot_claimable(record, now=now):
        return "prepared"
    if _safe_float(record.metadata.get("prepare_account_worker_started_at")) > 0.0 or int(record.worker_pid or 0) > 0:
        return "preparing"
    return "reserved"


def _start_block_reason(
    record: SlotRuntimeRecord,
    *,
    now: float | None = None,
    require_resident_worker_for_start: bool = True,
    resident_worker_freshness_sec: float = 120.0,
    clean_slot_start_allowed: bool = False,
) -> str:
    observed_at = float(now if now is not None else time.time())
    if slot_control_plane_state(record.state) != "ready":
        return f"slot_unavailable_state:{record.state.value}"
    if record.binding:
        return "slot_has_active_binding"
    resident_reason = _resident_worker_block_reason(
        record,
        now=observed_at,
        require_resident_worker_for_start=require_resident_worker_for_start,
        resident_worker_freshness_sec=resident_worker_freshness_sec,
    )
    if resident_reason:
        return resident_reason
    if bool(record.metadata.get("ipc_ready", False)) or _reusable_ready_without_ipc(record):
        return ""
    if bool(clean_slot_start_allowed):
        return ""
    return "slot_not_ipc_ready"


def slot_inventory_entry(
    record: SlotRuntimeRecord,
    *,
    now: float | None = None,
    recent_recovery_window_sec: float = 180.0,
    require_resident_worker_for_start: bool = True,
    resident_worker_freshness_sec: float = 120.0,
    clean_slot_start_allowed: bool = False,
) -> dict[str, Any]:
    observed_at = float(now if now is not None else time.time())
    liveness = dict(record.metadata.get("mt5_liveness") or {})
    liveness_state = str(liveness.get("state") or "").strip().lower()
    liveness_reason = str(liveness.get("reason") or "").strip()
    recycle = dict(liveness.get("recycle") or {})
    recovery_status = str(record.metadata.get("mt5_recovery_status") or "").strip().lower()
    recovery_attempts = int(record.metadata.get("mt5_recovery_attempts") or 0)
    retry_after = _safe_float(record.metadata.get("mt5_recovery_retry_after"))
    last_attempt_at = _safe_float(record.metadata.get("mt5_recovery_last_attempt_at"))
    last_failed_at = _safe_float(record.metadata.get("mt5_recovery_last_failed_at"))
    last_recovered_at = _safe_float(record.metadata.get("mt5_recovery_last_recovered_at"))
    last_healthy_at = _safe_float(record.metadata.get("mt5_last_healthy_at"))
    bound_account_id = record.binding.account_id if record.binding else ""
    bound_deployment_id = record.binding.deployment_id if record.binding else ""
    active_account_id = bound_account_id if record.binding and record.state == SlotState.ACTIVE else ""
    account_id = bound_account_id
    login_slot_reserved = _login_slot_reserved(record)
    login_slot_claimable = _login_slot_claimable(record, now=observed_at)
    login_slot_status = _login_slot_status(record, now=observed_at)
    login_slot_ttl_sec = _login_slot_ttl_sec(record) if login_slot_reserved else 0
    login_slot_prepared_at = _login_slot_prepared_at(record) if login_slot_reserved else 0.0
    login_slot_expires_at = _login_slot_expires_at(record) if login_slot_reserved else 0.0
    if not liveness_state and record.failure_category == SlotFailureCategory.MT5:
        liveness_state = "broken" if record.state == SlotState.BROKEN else "degraded"
    if not liveness_reason and record.failure_category == SlotFailureCategory.MT5:
        liveness_reason = str(record.last_reason or "").strip()
    raw_liveness_state = liveness_state
    raw_liveness_reason = liveness_reason
    bootstrap_liveness_reason = liveness_reason in {"", "runtime_bootstrap_in_progress"}
    if login_slot_reserved and liveness_state == "degraded" and bootstrap_liveness_reason:
        if login_slot_claimable:
            liveness_state = "healthy"
            liveness_reason = "login_slot_prepared"
        else:
            liveness_state = "preparing"
            liveness_reason = "login_slot_preparing"
    elif login_slot_claimable and not liveness_state:
        liveness_state = "healthy"
        liveness_reason = "login_slot_prepared"
    retry_pending = retry_after > observed_at
    recently_recovered = last_recovered_at > 0.0 and (observed_at - last_recovered_at) <= max(30.0, float(recent_recovery_window_sec))
    terminal_preserved = _terminal_preserved(record)
    terminal_pid = _terminal_pid(record)
    mt5_observed = bool(
        record.binding
        or terminal_preserved
        or terminal_pid
        or liveness
        or recovery_status
        or retry_after
        or last_recovered_at
        or record.failure_category == SlotFailureCategory.MT5
    )
    ipc_ready = bool(record.metadata.get("ipc_ready", False))
    ipc_health_at = _safe_float(record.metadata.get("last_ipc_healthcheck_at"))
    ipc_health_result = str(record.metadata.get("last_ipc_healthcheck_result") or "").strip()
    resident_worker_owner = bool(record.metadata.get("resident_worker_owner", False))
    resident_worker_pid = int(record.metadata.get("resident_worker_pid") or 0)
    resident_worker_heartbeat_at = _safe_float(record.metadata.get("resident_worker_heartbeat_at"))
    supported_runtime_adapters = _supported_runtime_adapters(record)
    start_block_reason = _start_block_reason(
        record,
        now=observed_at,
        require_resident_worker_for_start=require_resident_worker_for_start,
        resident_worker_freshness_sec=resident_worker_freshness_sec,
        clean_slot_start_allowed=clean_slot_start_allowed,
    )
    raw_start_block_reason = start_block_reason
    available_for_new_account = _available_for_new_account(
        record,
        now=observed_at,
        require_resident_worker_for_start=require_resident_worker_for_start,
        resident_worker_freshness_sec=resident_worker_freshness_sec,
        clean_slot_start_allowed=clean_slot_start_allowed,
    )
    sticky_account_id = str(record.sticky_account_id or "").strip()
    if available_for_new_account and not record.binding:
        sticky_account_id = ""
    if login_slot_claimable:
        start_eligible = True
        start_eligible_scope = "bound_account"
        start_block_reason = ""
    elif available_for_new_account:
        start_eligible = True
        start_eligible_scope = "new_account"
    else:
        start_eligible = False
        start_eligible_scope = "none"
        if login_slot_reserved:
            start_block_reason = f"login_slot_{login_slot_status or 'reserved'}"
    raw_control_plane_state = slot_control_plane_state(record.state)
    control_plane_state = "ready" if login_slot_claimable else raw_control_plane_state
    if clean_slot_start_allowed and "python_mt5_clean_start" not in supported_runtime_adapters:
        supported_runtime_adapters.append("python_mt5_clean_start")
    if login_slot_claimable and "python_mt5_prepared_login_slot" not in supported_runtime_adapters:
        supported_runtime_adapters.append("python_mt5_prepared_login_slot")
    login_reservation_id = str(
        record.metadata.get("login_reservation_id")
        or record.metadata.get("reservation_id")
        or record.metadata.get("binding_id")
        or ""
    ).strip()
    return {
        "slot_id": slot_contract_id(record.slot_id),
        "storage_slot_id": slot_storage_id(record.slot_id),
        "runner_state": record.state.value,
        "control_plane_state": control_plane_state,
        "raw_control_plane_state": raw_control_plane_state,
        "state_version": int(record.state_version or 0),
        "account_id": account_id,
        "active_account_id": active_account_id,
        "deployment_id": bound_deployment_id,
        "sticky_account_id": sticky_account_id,
        "terminal_path": record.terminal_path,
        "worker_pid": record.worker_pid,
        "last_reason": record.last_reason,
        "last_error": record.last_error,
        "failure_category": record.failure_category,
        "updated_at": record.updated_at,
        "has_binding": bool(record.binding),
        "available_for_new_account": available_for_new_account,
        "start_eligible": start_eligible,
        "start_eligible_scope": start_eligible_scope,
        "start_eligible_account_id": bound_account_id if login_slot_claimable else "",
        "start_eligible_deployment_id": bound_deployment_id if login_slot_claimable else "",
        "start_block_reason": start_block_reason,
        "raw_start_block_reason": raw_start_block_reason,
        "supported_runtime_adapters": supported_runtime_adapters,
        "requires_ipc_ready_before_start": not (bool(clean_slot_start_allowed) or login_slot_claimable),
        "ipc_ready": ipc_ready,
        "login_slot_reserved": login_slot_reserved,
        "login_slot_status": login_slot_status,
        "login_slot_claimable": login_slot_claimable,
        "login_slot_account_id": bound_account_id if login_slot_reserved else "",
        "login_slot_deployment_id": bound_deployment_id if login_slot_reserved else "",
        "login_slot_ttl_sec": login_slot_ttl_sec,
        "login_slot_prepared_at": login_slot_prepared_at,
        "login_slot_expires_at": login_slot_expires_at,
        "login_reservation_id": login_reservation_id,
        "reservation_id": str(record.metadata.get("reservation_id") or login_reservation_id).strip(),
        "binding_id": str(record.metadata.get("binding_id") or "").strip(),
        "broker": str(record.metadata.get("broker") or "").strip(),
        "server": str(record.metadata.get("server") or "").strip(),
        "last_ipc_healthcheck_at": ipc_health_at,
        "last_ipc_healthcheck_result": ipc_health_result,
        "ipc_ready_reason": str(record.metadata.get("ipc_ready_reason") or "").strip(),
        "degraded_reason": str(record.metadata.get("degraded_reason") or "").strip(),
        "provisioned_at": _safe_float(record.metadata.get("provisioned_at")),
        "provision_attempts": int(record.metadata.get("provision_attempts") or 0),
        "resident_worker_owner": resident_worker_owner,
        "resident_worker_pid": resident_worker_pid,
        "resident_worker_status": str(record.metadata.get("resident_worker_status") or "").strip(),
        "resident_worker_heartbeat_at": resident_worker_heartbeat_at,
        "terminal_pid": terminal_pid,
        "terminal_preserved": terminal_preserved,
        "terminal_preserved_account_id": str(record.metadata.get("terminal_preserved_account_id") or "").strip(),
        "terminal_preserved_deployment_id": str(record.metadata.get("terminal_preserved_deployment_id") or "").strip(),
        "mt5_observed": mt5_observed,
        "mt5_liveness_state": liveness_state,
        "mt5_liveness_reason": liveness_reason,
        "mt5_liveness_original_state": raw_liveness_state,
        "mt5_liveness_original_reason": raw_liveness_reason,
        "mt5_recycle_required": bool(recycle.get("required")),
        "mt5_recycle_scope": str(recycle.get("scope") or "").strip().lower(),
        "mt5_recovery_status": recovery_status,
        "mt5_recovery_attempts": recovery_attempts,
        "mt5_recovery_retry_after": retry_after,
        "mt5_recovery_retry_pending": retry_pending,
        "mt5_recovery_last_attempt_at": last_attempt_at,
        "mt5_recovery_last_failed_at": last_failed_at,
        "mt5_recovery_last_recovered_at": last_recovered_at,
        "mt5_last_healthy_at": last_healthy_at,
        "mt5_last_recovery_reason": str(record.metadata.get("last_mt5_recovery_reason") or "").strip(),
        "mt5_last_recovery_error": str(record.metadata.get("last_mt5_recovery_error") or "").strip(),
        "mt5_recently_recovered": recently_recovered,
    }


def summarize_mt5_recovery(
    records: list[SlotRuntimeRecord],
    *,
    now: float | None = None,
    recent_recovery_window_sec: float = 180.0,
) -> dict[str, Any]:
    observed_at = float(now if now is not None else time.time())
    summary = {
        "observed_slots": 0,
        "healthy_slots": 0,
        "degraded_slots": 0,
        "broken_slots": 0,
        "recovering_slots": 0,
        "failed_slots": 0,
        "retry_pending_slots": 0,
        "recently_recovered_slots": 0,
        "problem_slots": [],
    }
    for record in records:
        entry = slot_inventory_entry(
            record,
            now=observed_at,
            recent_recovery_window_sec=recent_recovery_window_sec,
        )
        if not bool(entry.get("mt5_observed")):
            continue
        summary["observed_slots"] += 1
        state = str(entry.get("mt5_liveness_state") or "").strip().lower()
        if state == "healthy":
            summary["healthy_slots"] += 1
        elif state == "degraded":
            summary["degraded_slots"] += 1
        elif state == "broken":
            summary["broken_slots"] += 1

        status = str(entry.get("mt5_recovery_status") or "").strip().lower()
        if status == "recovering":
            summary["recovering_slots"] += 1
        if status == "failed":
            summary["failed_slots"] += 1
        if bool(entry.get("mt5_recovery_retry_pending")):
            summary["retry_pending_slots"] += 1
        if bool(entry.get("mt5_recently_recovered")):
            summary["recently_recovered_slots"] += 1

        if (
            state in {"degraded", "broken"}
            or status in {"recovering", "failed"}
            or bool(entry.get("mt5_recovery_retry_pending"))
        ):
            summary["problem_slots"].append(
                {
                    "slot_id": entry["slot_id"],
                    "storage_slot_id": entry["storage_slot_id"],
                    "account_id": entry["account_id"],
                    "deployment_id": entry["deployment_id"],
                    "control_plane_state": entry["control_plane_state"],
                    "mt5_liveness_state": entry["mt5_liveness_state"],
                    "mt5_liveness_reason": entry["mt5_liveness_reason"],
                    "mt5_recovery_status": entry["mt5_recovery_status"],
                    "mt5_recovery_retry_pending": entry["mt5_recovery_retry_pending"],
                    "mt5_last_recovery_error": entry["mt5_last_recovery_error"],
                }
            )
    return summary
