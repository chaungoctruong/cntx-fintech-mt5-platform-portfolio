from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any


ACTIVE_STATES = {"PREPARING", "READY", "ACTIVE", "DEGRADED", "STOPPING"}


def _state_value(record: Any) -> str:
    state = getattr(record, "state", "")
    return str(getattr(state, "value", state) or "").strip().upper()


def _binding_account_id(record: Any) -> str:
    binding = getattr(record, "binding", None)
    if binding is not None:
        account_id = str(getattr(binding, "account_id", "") or "").strip()
        if account_id:
            return account_id
    return ""


def _sticky_account_id(record: Any) -> str:
    return str(getattr(record, "sticky_account_id", "") or "").strip()


def count_active_users(records: list[Any]) -> int:
    accounts: set[str] = set()
    for record in records or []:
        if _state_value(record) not in ACTIVE_STATES:
            continue
        account_id = _binding_account_id(record)
        if account_id:
            accounts.add(account_id)
    return len(accounts)


def has_sticky_slot(records: list[Any], account_id: str) -> bool:
    target = str(account_id or "").strip()
    if not target:
        return False
    for record in records or []:
        if _sticky_account_id(record) == target:
            return True
    return False


@dataclass(frozen=True, slots=True)
class ScaleVpsDecision:
    policy_version: int
    policy_source: str
    runner_id: str
    max_slots: int
    active_users: int
    soft_redirect_at: int
    hard_limit: int
    shift_to_other_vps: bool
    accepting_new_accounts: bool
    sticky_reuse_only: bool
    account_has_sticky_slot: bool
    allow_start_on_this_runner: bool
    available_soft_slots: int
    available_hard_slots: int
    reason: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def evaluate_scale_vps(
    *,
    records: list[Any],
    runner_id: str,
    max_slots: int,
    soft_redirect_at: int,
    hard_limit: int,
    account_id: str = "",
) -> dict[str, Any]:
    cap = max(1, int(max_slots or 1))
    soft_limit = max(1, min(cap, int(soft_redirect_at or cap)))
    hard_cap = max(soft_limit, min(cap, int(hard_limit or cap)))
    active_users = count_active_users(records)
    sticky = has_sticky_slot(records, account_id)

    shift = active_users >= soft_limit
    hard_full = active_users >= hard_cap
    sticky_reuse_only = shift and not hard_full
    accepting_new_accounts = active_users < soft_limit
    allow_start = (active_users < hard_cap) and (accepting_new_accounts or sticky)

    if hard_full:
        reason = "scale_vps_hard_limit_reached"
    elif shift and sticky:
        reason = "scale_vps_sticky_reuse_allowed"
    elif shift:
        reason = "scale_vps_redirect_required"
    else:
        reason = "scale_vps_capacity_available"

    return ScaleVpsDecision(
        policy_version=1,
        policy_source="scale-vps/policy.py",
        runner_id=str(runner_id or "").strip(),
        max_slots=cap,
        active_users=active_users,
        soft_redirect_at=soft_limit,
        hard_limit=hard_cap,
        shift_to_other_vps=shift,
        accepting_new_accounts=accepting_new_accounts,
        sticky_reuse_only=sticky_reuse_only,
        account_has_sticky_slot=sticky,
        allow_start_on_this_runner=allow_start,
        available_soft_slots=max(0, soft_limit - active_users),
        available_hard_slots=max(0, hard_cap - active_users),
        reason=reason,
    ).to_dict()
