from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any

from runner.models.slot_runtime import RunnerProfileClass


@dataclass(frozen=True, slots=True)
class RunnerResourcePolicy:
    profile_class: str
    max_slots_hint: int
    max_bars: int
    max_visible_charts: int
    warm_pool_enabled: bool
    cpu_budget_percent: int
    ram_budget_mb: int
    notes: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


DEFAULT_RESOURCE_POLICIES: dict[str, RunnerResourcePolicy] = {
    RunnerProfileClass.LIGHT.value: RunnerResourcePolicy(
        profile_class=RunnerProfileClass.LIGHT.value,
        max_slots_hint=12,
        max_bars=1500,
        max_visible_charts=1,
        warm_pool_enabled=False,
        cpu_budget_percent=35,
        ram_budget_mb=2048,
        notes="Light runner cho bot nhe, it indicator, it modify, khong DCA day dac.",
    ),
    RunnerProfileClass.NORMAL.value: RunnerResourcePolicy(
        profile_class=RunnerProfileClass.NORMAL.value,
        max_slots_hint=32,
        max_bars=3000,
        max_visible_charts=1,
        warm_pool_enabled=True,
        cpu_budget_percent=60,
        ram_budget_mb=4096,
        notes="Normal runner cho phan lon bot Python/C++ co indicator va modify muc vua.",
    ),
    RunnerProfileClass.HEAVY.value: RunnerResourcePolicy(
        profile_class=RunnerProfileClass.HEAVY.value,
        max_slots_hint=10,
        max_bars=7000,
        max_visible_charts=2,
        warm_pool_enabled=True,
        cpu_budget_percent=85,
        ram_budget_mb=8192,
        notes="Heavy runner danh cho bot DCA, basket lon, nhieu indicator/lookback sau.",
    ),
}


def resolve_runner_resource_policy(runner_profile: str, max_slots: int) -> RunnerResourcePolicy:
    base = DEFAULT_RESOURCE_POLICIES.get(
        str(runner_profile or RunnerProfileClass.NORMAL).lower(),
        DEFAULT_RESOURCE_POLICIES[RunnerProfileClass.NORMAL.value],
    )
    return RunnerResourcePolicy(
        profile_class=base.profile_class,
        max_slots_hint=min(int(max_slots), int(base.max_slots_hint)),
        max_bars=base.max_bars,
        max_visible_charts=base.max_visible_charts,
        warm_pool_enabled=base.warm_pool_enabled,
        cpu_budget_percent=base.cpu_budget_percent,
        ram_budget_mb=base.ram_budget_mb,
        notes=base.notes,
    )
