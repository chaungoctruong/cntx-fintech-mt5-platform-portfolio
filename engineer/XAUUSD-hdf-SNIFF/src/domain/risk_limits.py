# src/domain/risk_limits.py
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import List, Optional


@dataclass
class RateLimiter:
    """
    Chống spam:
    - giới hạn số lệnh mở / phút
    - giới hạn thời gian tối thiểu giữa 2 lần mở lệnh
    """
    max_orders_per_minute: int = 60
    min_seconds_between_orders: float = 0.2

    _open_timestamps: List[float] = field(default_factory=list)
    _last_open_ts: float = 0.0

    def _prune(self, now: float) -> None:
        cutoff = now - 60.0
        self._open_timestamps[:] = [t for t in self._open_timestamps if t >= cutoff]

    def can_open(self, now: Optional[float] = None) -> bool:
        ts = float(time.time() if now is None else now)
        self._prune(ts)

        if self.max_orders_per_minute > 0 and len(self._open_timestamps) >= int(self.max_orders_per_minute):
            return False

        if self.min_seconds_between_orders > 0 and (ts - self._last_open_ts) < float(self.min_seconds_between_orders):
            return False

        return True

    def mark_open(self, now: Optional[float] = None) -> None:
        ts = float(time.time() if now is None else now)
        self._prune(ts)
        self._open_timestamps.append(ts)
        self._last_open_ts = ts
