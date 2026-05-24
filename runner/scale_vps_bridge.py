from __future__ import annotations

import sys
from functools import lru_cache
from importlib import util
from pathlib import Path
from typing import Any


def _policy_path() -> Path:
    return Path(__file__).resolve().parents[1] / "scale-vps" / "policy.py"


@lru_cache(maxsize=1)
def _load_policy_module():
    path = _policy_path()
    if not path.is_file():
        return None
    spec = util.spec_from_file_location("runner_scale_vps_policy", str(path))
    if spec is None or spec.loader is None:
        raise RuntimeError(f"scale_vps_policy_load_failed:{path}")
    module = util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _state_value(record: Any) -> str:
    state = getattr(record, "state", "")
    return str(getattr(state, "value", state) or "").strip().upper()


def _binding_account_id(record: Any) -> str:
    binding = getattr(record, "binding", None)
    if binding is None:
        return ""
    return str(getattr(binding, "account_id", "") or "").strip()


def _sticky_account_id(record: Any) -> str:
    return str(getattr(record, "sticky_account_id", "") or "").strip()


def _fallback_evaluate_scale_vps(
    *,
    records: list[Any],
    runner_id: str,
    max_slots: int,
    soft_redirect_at: int,
    hard_limit: int,
    account_id: str = "",
    policy_load_error: str = "",
) -> dict[str, Any]:
    active_states = {"PREPARING", "READY", "ACTIVE", "DEGRADED", "STOPPING"}
    accounts: set[str] = set()
    for record in records or []:
        if _state_value(record) not in active_states:
            continue
        account = _binding_account_id(record)
        if account:
            accounts.add(account)

    cap = max(1, int(max_slots or 1))
    soft_limit = max(1, min(cap, int(soft_redirect_at or cap)))
    hard_cap = max(soft_limit, min(cap, int(hard_limit or cap)))
    active_users = len(accounts)
    sticky = bool(str(account_id or "").strip()) and any(
        _sticky_account_id(record) == str(account_id or "").strip() for record in records or []
    )

    shift = active_users >= soft_limit
    hard_full = active_users >= hard_cap
    accepting_new_accounts = active_users < soft_limit
    sticky_reuse_only = shift and not hard_full
    allow_start = (active_users < hard_cap) and (accepting_new_accounts or sticky)

    if hard_full:
        reason = "scale_vps_hard_limit_reached"
    elif shift and sticky:
        reason = "scale_vps_sticky_reuse_allowed"
    elif shift:
        reason = "scale_vps_redirect_required"
    else:
        reason = "scale_vps_capacity_available"

    payload = {
        "policy_version": 1,
        "policy_source": "runner.scale_vps_bridge:fallback",
        "runner_id": str(runner_id or "").strip(),
        "max_slots": cap,
        "active_users": active_users,
        "soft_redirect_at": soft_limit,
        "hard_limit": hard_cap,
        "active_limit": hard_cap,
        "shift_to_other_vps": shift,
        "accepting_new_accounts": accepting_new_accounts,
        "sticky_reuse_only": sticky_reuse_only,
        "account_has_sticky_slot": sticky,
        "allow_start_on_this_runner": allow_start,
        "available_soft_slots": max(0, soft_limit - active_users),
        "available_hard_slots": max(0, hard_cap - active_users),
        "reason": reason,
    }
    if policy_load_error:
        payload["policy_load_error"] = policy_load_error
    return payload


def evaluate_scale_vps(
    *,
    records: list[Any],
    runner_id: str,
    max_slots: int,
    soft_redirect_at: int,
    hard_limit: int,
    account_id: str = "",
) -> dict[str, Any]:
    try:
        module = _load_policy_module()
        if module is not None:
            return dict(
                module.evaluate_scale_vps(
                    records=list(records or []),
                    runner_id=runner_id,
                    max_slots=max_slots,
                    soft_redirect_at=soft_redirect_at,
                    hard_limit=hard_limit,
                    account_id=account_id,
                )
            )
    except Exception as exc:
        return _fallback_evaluate_scale_vps(
            records=list(records or []),
            runner_id=runner_id,
            max_slots=max_slots,
            soft_redirect_at=soft_redirect_at,
            hard_limit=hard_limit,
            account_id=account_id,
            policy_load_error=f"{type(exc).__name__}:{exc}",
        )

    return _fallback_evaluate_scale_vps(
        records=list(records or []),
        runner_id=runner_id,
        max_slots=max_slots,
        soft_redirect_at=soft_redirect_at,
        hard_limit=hard_limit,
        account_id=account_id,
        policy_load_error=f"scale_vps_policy_missing:{_policy_path()}",
    )
