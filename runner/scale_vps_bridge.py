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
        raise FileNotFoundError(f"scale_vps_policy_missing:{path}")
    spec = util.spec_from_file_location("runner_scale_vps_policy", str(path))
    if spec is None or spec.loader is None:
        raise RuntimeError(f"scale_vps_policy_load_failed:{path}")
    module = util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def evaluate_scale_vps(
    *,
    records: list[Any],
    runner_id: str,
    max_slots: int,
    soft_redirect_at: int,
    hard_limit: int,
    account_id: str = "",
) -> dict[str, Any]:
    module = _load_policy_module()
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
