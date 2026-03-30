from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from domain.models import Side


@dataclass(frozen=True)
class SymbolMeta:
    symbol: str
    point: float
    digits: int
    tick_size: float
    tick_value: float
    volume_min: float
    volume_max: float
    volume_step: float


@dataclass(frozen=True)
class PriceBar:
    time: int
    open: float
    high: float
    low: float
    close: float


@dataclass(frozen=True)
class SignalEvent:
    side: Side
    bar_time: int


@dataclass(frozen=True)
class SignalDiagnostics:
    source: str
    reason: str
    bars_requested: int
    bars_valid: int
    bars_needed: int
    last_bar_time: int
    last_close: float
    fast_ema: float
    slow_ema: float
    ema_gap: float


@dataclass(frozen=True)
class BasketSnapshot:
    symbol: str
    side: Side
    positions: list[Any]
    total_lot: float
    wap: float
    anchor_ticket: int
    anchor_lot: float
    first_entry_price: float
    last_entry_price: float
    opened_at: int

    @property
    def order_count(self) -> int:
        return len(self.positions)

    @property
    def dca_count(self) -> int:
        return max(0, self.order_count - 1)


@dataclass
class RuntimeState:
    symbol: str
    pending_until: dict[str, float] = field(default_factory=dict)
    last_modify_mono: float = 0.0
    last_status_mono: float = 0.0
    last_consumed_signal_time: int = 0

    def is_pending(self, key: str, now_mono: float) -> bool:
        expiry = float(self.pending_until.get(key, 0.0) or 0.0)
        if expiry <= 0.0:
            return False
        if now_mono < expiry:
            return True
        self.pending_until.pop(key, None)
        return False

    def mark_pending(self, key: str, now_mono: float, ttl_sec: float) -> None:
        self.pending_until[key] = float(now_mono) + max(0.0, float(ttl_sec))
