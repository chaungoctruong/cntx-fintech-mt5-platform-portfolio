from __future__ import annotations

import collections
import time
from dataclasses import dataclass
from typing import Any

from runner.schemas.commands import RiskPolicy


@dataclass(slots=True)
class GuardDecision:
    allowed: bool
    reason: str = ""


class LocalRiskGuard:
    def __init__(self, policy: RiskPolicy) -> None:
        self._policy = policy
        self._order_ts: collections.deque[float] = collections.deque()
        self._modify_ts: collections.deque[float] = collections.deque()

    def _trim(self, bucket: collections.deque[float], now: float) -> None:
        while bucket and (now - bucket[0]) > 60.0:
            bucket.popleft()

    def validate_order_intent(self, basket_count: int) -> GuardDecision:
        now = time.time()
        self._trim(self._order_ts, now)
        if basket_count >= self._policy.max_basket:
            return GuardDecision(False, "basket_limit_exceeded")
        if len(self._order_ts) >= self._policy.max_order_per_minute:
            return GuardDecision(False, "order_rate_limit_exceeded")
        self._order_ts.append(now)
        return GuardDecision(True)

    def validate_modify_intent(self) -> GuardDecision:
        now = time.time()
        self._trim(self._modify_ts, now)
        if len(self._modify_ts) >= self._policy.max_modify_per_minute:
            return GuardDecision(False, "modify_rate_limit_exceeded")
        self._modify_ts.append(now)
        return GuardDecision(True)

    def validate_command(self, command_type: str, *, basket_count: int = 0) -> GuardDecision:
        upper = str(command_type or "").upper()
        if upper == "PLACE_ORDER":
            return self.validate_order_intent(basket_count)
        if upper == "MODIFY_ORDER":
            return self.validate_modify_intent()
        return GuardDecision(True)
