# src/domain/state.py
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Optional


class BotMode(str, Enum):
    IDLE = "IDLE"
    ACTIVE = "ACTIVE"


@dataclass
class CycleState:
    """
    State chạy theo 1 basket (1 chu kỳ).
    """
    mode: BotMode = BotMode.IDLE

    symbol: str = ""
    anchor_ticket: Optional[int] = None
    cycle_key: str = ""

    last_dca_price: Optional[float] = None

    last_tp_common: Optional[float] = None
    last_modify_ts: float = 0.0

    hedge1_opened: bool = False
    hedge2_opened: bool = False

    # --- orchestrator / tick cache (per symbol state) ---
    last_basket_n: int = 0
    last_tp_set_n: int = 0
    last_dbg_ts: float = 0.0
    last_rsi_calc_ts: float = 0.0
    cached_r1: Optional[float] = None
    cached_r5: Optional[float] = None
    last_missing_point_log_ts: float = 0.0
    last_rsi_kill_ts: float = 0.0

    # --- DCA cross-level guard (chống leo level dồn dập giữa các tick) ---
    cycle_arm_mono_ts: float = 0.0
    last_dca_fill_mono_ts: float = 0.0
    last_dca_filled_level: int = 0
    last_dca_filled_price: float = 0.0
    dca_guard_cycle_key: str = ""

    def reset(self) -> None:
        self.mode = BotMode.IDLE
        self.symbol = ""
        self.anchor_ticket = None
        self.cycle_key = ""
        self.last_dca_price = None
        self.last_tp_common = None
        self.last_modify_ts = 0.0
        self.hedge1_opened = False
        self.hedge2_opened = False
        self.last_basket_n = 0
        self.last_tp_set_n = 0
        self.last_dbg_ts = 0.0
        self.last_rsi_calc_ts = 0.0
        self.cached_r1 = None
        self.cached_r5 = None
        self.last_missing_point_log_ts = 0.0
        self.last_rsi_kill_ts = 0.0
        self.cycle_arm_mono_ts = 0.0
        self.last_dca_fill_mono_ts = 0.0
        self.last_dca_filled_level = 0
        self.last_dca_filled_price = 0.0
        self.dca_guard_cycle_key = ""

    def arm_active(self, symbol: str, anchor_ticket: int, anchor_price: float) -> None:
        import time as _time

        self.mode = BotMode.ACTIVE
        self.symbol = symbol
        self.anchor_ticket = anchor_ticket
        self.cycle_key = f"{symbol}:{int(anchor_ticket)}" if int(anchor_ticket) > 0 else f"{symbol}:NO_ANCHOR"
        self.last_dca_price = float(anchor_price)
        self.last_tp_common = None
        self.last_modify_ts = 0.0
        self.hedge1_opened = False
        self.hedge2_opened = False
        now = float(_time.time())
        self.cycle_arm_mono_ts = now
        self.last_dca_fill_mono_ts = now
        self.dca_guard_cycle_key = str(self.cycle_key or "")
        self.last_dca_filled_level = 1
        self.last_dca_filled_price = float(anchor_price)

    def can_modify(self, now_ts: float, cooldown_sec: float) -> bool:
        return (float(now_ts) - float(self.last_modify_ts)) >= float(cooldown_sec)

    def mark_modified(self, now_ts: float) -> None:
        self.last_modify_ts = float(now_ts)

    def should_update_tp(self, new_tp: float, min_delta_points: int, point: float) -> bool:
        """
        Anti-spam modify TP:
        - nếu chưa có last_tp_common => update
        - nếu chênh lệch nhỏ hơn min_delta_points => skip
        """
        if self.last_tp_common is None:
            return True
        if point <= 0:
            return True
        delta = abs(float(new_tp) - float(self.last_tp_common))
        return delta >= (float(min_delta_points) * float(point))

    def mark_tp(self, tp: float) -> None:
        self.last_tp_common = float(tp)
