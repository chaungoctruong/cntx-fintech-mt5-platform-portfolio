from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Any

LotMode = str


def _first_attr(cfg: Any, names: tuple[str, ...]) -> Any:
    for name in names:
        try:
            value = getattr(cfg, name)
        except Exception:
            value = None
        if value not in (None, ""):
            return value
    return None


def _coalesce(cfg: Any, env_name: str, default: Any, *attr_names: str) -> Any:
    env_val = os.getenv(env_name)
    if env_val not in (None, ""):
        return env_val
    attr_val = _first_attr(cfg, tuple(attr_names))
    return default if attr_val in (None, "") else attr_val


def _as_int(value: Any, default: int) -> int:
    try:
        return int(value)
    except Exception:
        return int(default)


def _as_float(value: Any, default: float) -> float:
    try:
        return float(value)
    except Exception:
        return float(default)


def _as_bool(value: Any, default: bool) -> bool:
    if value in (None, ""):
        return bool(default)
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in {"1", "true", "yes", "y", "on"}


@dataclass(frozen=True)
class BotSettings:
    symbol_base: str
    bot_magic_dca: int
    allow_manual_magic_zero: bool
    sleep_sec: float
    cooldown_modify_sec: float
    pending_action_ttl_sec: float
    log_enabled: bool
    status_log_every_sec: float
    signal_timeframe: str
    ema_fast: int
    ema_slow: int
    entry_signal_bars: int
    entry_lot: float
    lot_mode: LotMode
    lot_multiplier: float
    step_points: int
    tp_points: int
    max_orders: int
    kill_cycle_dd_percent: float

    @classmethod
    def from_runtime(cls, cfg: Any) -> "BotSettings":
        out = cls(
            symbol_base=str(_coalesce(cfg, "SYMBOL_BASE", "XAUUSD", "symbol", "symbol_base", "SYMBOL_BASE")).strip().upper() or "XAUUSD",
            bot_magic_dca=_as_int(_coalesce(cfg, "BOT_MAGIC_DCA", 26001, "bot_magic_dca", "BOT_MAGIC_DCA", "magic"), 26001),
            allow_manual_magic_zero=_as_bool(_coalesce(cfg, "ALLOW_MANUAL_MAGIC_ZERO", False, "allow_manual_magic_zero", "ALLOW_MANUAL_MAGIC_ZERO"), False),
            sleep_sec=_as_float(_coalesce(cfg, "SLEEP_SEC", 0.10, "sleep_sec", "SLEEP_SEC"), 0.10),
            cooldown_modify_sec=_as_float(_coalesce(cfg, "COOLDOWN_MODIFY_SEC", 1.0, "cooldown_modify_sec", "COOLDOWN_MODIFY_SEC"), 1.0),
            pending_action_ttl_sec=_as_float(_coalesce(cfg, "PENDING_ACTION_TTL_SEC", 1.5, "pending_action_ttl_sec", "PENDING_ACTION_TTL_SEC"), 1.5),
            log_enabled=_as_bool(_coalesce(cfg, "LOG_ENABLED", True, "log_enabled", "LOG_ENABLED"), True),
            status_log_every_sec=_as_float(_coalesce(cfg, "STATUS_LOG_EVERY_SEC", _coalesce(cfg, "DD_LOG_EVERY_SEC", 5.0, "dd_log_every_sec", "DD_LOG_EVERY_SEC"), "status_log_every_sec", "STATUS_LOG_EVERY_SEC"), 5.0),
            signal_timeframe=str(_coalesce(cfg, "SIGNAL_TIMEFRAME", _coalesce(cfg, "TREND_TIMEFRAME", _coalesce(cfg, "ENTRY_TIMEFRAME", "M5", "entry_timeframe", "ENTRY_TIMEFRAME"), "trend_timeframe", "TREND_TIMEFRAME"), "signal_timeframe", "SIGNAL_TIMEFRAME")).strip().upper() or "M5",
            ema_fast=_as_int(_coalesce(cfg, "TREND_EMA_FAST", _coalesce(cfg, "EMA_FAST", 9, "ema_fast", "EMA_FAST"), "trend_ema_fast", "TREND_EMA_FAST"), 9),
            ema_slow=_as_int(_coalesce(cfg, "TREND_EMA_SLOW", _coalesce(cfg, "EMA_SLOW", 21, "ema_slow", "EMA_SLOW"), "trend_ema_slow", "TREND_EMA_SLOW"), 21),
            entry_signal_bars=_as_int(_coalesce(cfg, "ENTRY_SIGNAL_BARS", 2, "entry_signal_bars", "ENTRY_SIGNAL_BARS"), 2),
            entry_lot=_as_float(_coalesce(cfg, "ENTRY_LOT", 0.10, "entry_lot", "ENTRY_LOT"), 0.10),
            lot_mode=str(_coalesce(cfg, "LOT_MODE", "FIXED", "lot_mode", "LOT_MODE")).strip().upper() or "FIXED",
            lot_multiplier=_as_float(_coalesce(cfg, "LOT_MULTIPLIER", 1.3, "lot_multiplier", "LOT_MULTIPLIER"), 1.3),
            step_points=_as_int(_coalesce(cfg, "STEP_POINTS", 3000, "step_points", "STEP_POINTS"), 3000),
            tp_points=_as_int(_coalesce(cfg, "TP_POINTS", 3000, "tp_points", "TP_POINTS"), 3000),
            max_orders=_as_int(_coalesce(cfg, "MAX_DCA_ORDERS", 7, "max_orders", "MAX_DCA_ORDERS", "max_dca_orders"), 7),
            kill_cycle_dd_percent=_as_float(_coalesce(cfg, "KILL_CYCLE_DD_PERCENT", _coalesce(cfg, "LOSS_CUT_TOTAL_PERCENT", 10.0, "loss_cut_total_percent", "LOSS_CUT_TOTAL_PERCENT"), "kill_cycle_dd_percent", "KILL_CYCLE_DD_PERCENT"), 10.0),
        )
        out.validate()
        return out

    def validate(self) -> None:
        if self.entry_lot <= 0:
            raise ValueError("ENTRY_LOT must be > 0")
        if self.lot_mode not in {"FIXED", "MULTIPLIER"}:
            raise ValueError("LOT_MODE must be FIXED or MULTIPLIER")
        if self.lot_mode == "MULTIPLIER" and self.lot_multiplier <= 1.0:
            raise ValueError("LOT_MULTIPLIER must be > 1.0 in MULTIPLIER mode")
        if self.ema_fast <= 0 or self.ema_slow <= self.ema_fast:
            raise ValueError("Need 0 < EMA_FAST < EMA_SLOW")
        if self.entry_signal_bars <= 0:
            raise ValueError("ENTRY_SIGNAL_BARS must be >= 1")
        if self.step_points <= 0:
            raise ValueError("STEP_POINTS must be > 0")
        if self.tp_points <= 0:
            raise ValueError("TP_POINTS must be > 0")
        if self.max_orders < 1:
            raise ValueError("MAX_DCA_ORDERS must be >= 1")
        if self.kill_cycle_dd_percent <= 0:
            raise ValueError("KILL_CYCLE_DD_PERCENT must be > 0")
        if self.cooldown_modify_sec < 0:
            raise ValueError("COOLDOWN_MODIFY_SEC must be >= 0")
        if self.pending_action_ttl_sec < 0:
            raise ValueError("PENDING_ACTION_TTL_SEC must be >= 0")
