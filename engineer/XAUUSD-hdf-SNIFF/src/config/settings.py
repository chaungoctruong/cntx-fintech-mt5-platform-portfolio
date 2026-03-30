from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, Optional, Tuple

from dotenv import load_dotenv

LotMode = Literal["FIXED", "MULTIPLIER"]
TpMode = Literal["ANCHOR_POINTS", "BASKET_ANCHOR_PROFIT_POINTS"]


def _env(key: str, default: Optional[str] = None) -> str:
    v = os.getenv(key, default)
    if v is None:
        raise RuntimeError(f"Missing env: {key}")
    return v


def _env_int(key: str, default: int) -> int:
    v = os.getenv(key)
    return int(v) if v not in (None, "") else int(default)


def _env_float(key: str, default: float) -> float:
    v = os.getenv(key)
    return float(v) if v not in (None, "") else float(default)


def _env_bool(key: str, default: bool) -> bool:
    v = os.getenv(key)
    if v in (None, ""):
        return bool(default)
    return v.strip().lower() in ("1", "true", "yes", "y", "on")


def _env_str(key: str, default: str = "") -> str:
    v = os.getenv(key)
    if v in (None, ""):
        return str(default)
    return str(v).strip()


def _env_lot_mode(key: str, default: LotMode = "MULTIPLIER") -> LotMode:
    v = (os.getenv(key, default) or default).strip().upper()
    if v not in ("FIXED", "MULTIPLIER"):
        return default
    return v  # type: ignore[return-value]


def _env_tp_mode(key: str, default: TpMode = "ANCHOR_POINTS") -> TpMode:
    v = (os.getenv(key, default) or default).strip().upper()
    if v in ("POINTS", "TP_POINTS", "ANCHOR"):
        v = "ANCHOR_POINTS"
    if v in ("BASKET", "BASKET_PROFIT", "BASKET_ANCHOR", "BASKET_ANCHOR_PROFIT"):
        v = "BASKET_ANCHOR_PROFIT_POINTS"

    if v not in ("ANCHOR_POINTS", "BASKET_ANCHOR_PROFIT_POINTS"):
        return default
    return v  # type: ignore[return-value]


@dataclass(frozen=True)
class MT5Settings:
    login: int
    password: str
    server: str
    path: str
    data_path: str = ""


@dataclass(frozen=True)
class BotSettings:
    symbol_base: str = "XAUUSD"

    point: float = 0.0
    digits: int = 0
    trade_tick_size: float = 0.0
    trade_stops_level: int = 0
    trade_freeze_level: int = 0

    bot_magic_dca: int = 26001
    bot_magic_hedge: int = 26002

    sleep_sec: float = 0.05
    cooldown_modify_sec: float = 0.8

    entry_lot: float = 0.10
    entry_cooldown_sec: float = 15.0
    ema_fast: int = 20
    ema_slow: int = 50

    step_points: int = 3000
    max_dca_orders: int = 7

    dca_min_seconds_between_levels: float = 1.2
    dca_cross_level_rearm_points: int = 0
    enable_dca_cross_level_rearm: bool = True
    enable_safe_skip_when_point_invalid: bool = True

    lot_mode: LotMode = "MULTIPLIER"
    lot_multiplier: float = 1.3

    tp_mode: TpMode = "ANCHOR_POINTS"
    tp_points: int = 3000
    min_tp_buffer_points: int = 0

    hedge_step_points: int = 3000
    hedge_tp_points: int = 3000
    hedge2_lot_mult: float = 2.0

    use_stop_level_guard: bool = True
    bot_db_path: str = "bot.db"

    reentry_tol_points: int = 50
    reentry_cooldown_sec: float = 2.0

    hedge1_sl_points: int = 200
    hedge2_sl_points: int = 200
    hedge2_trigger_points: int = 5000
    cluster_tp_points: int = 3000

    hedge_sl_risk_pct: float = 0.2
    hedge_sl_min_points: int = 20
    hedge_sl_max_points_near_entry: int = 300

    loss_cut_total_percent: float = 15.0
    hedge_loss_cap_percent: float = 5.0
    hedge_force_dd_percent: float = 10.0
    dd_log_every_sec: float = 5.0
    dd_log_min_delta: float = 0.50
    enable_rsi_kill: bool = False
    rsi_kill_mode: str = "SOFT"

    log_enabled: int = 1
    enable_sqlite: int = 0

    def validate(self) -> None:
        if self.entry_lot <= 0:
            raise ValueError("ENTRY_LOT must be > 0")
        if self.entry_cooldown_sec < 0:
            raise ValueError("ENTRY_COOLDOWN_SEC must be >= 0")
        if self.ema_fast <= 0 or self.ema_slow <= 0 or self.ema_fast >= self.ema_slow:
            raise ValueError("EMA_FAST/EMA_SLOW invalid (need 0 < FAST < SLOW)")

        if self.step_points <= 0:
            raise ValueError("STEP_POINTS must be > 0")
        if self.max_dca_orders < 2:
            raise ValueError("MAX_DCA_ORDERS must be >= 2")

        if self.dca_min_seconds_between_levels < 0:
            raise ValueError("DCA_MIN_SECONDS_BETWEEN_LEVELS must be >= 0")
        if self.dca_cross_level_rearm_points < 0:
            raise ValueError("DCA_CROSS_LEVEL_REARM_POINTS must be >= 0")

        if self.lot_mode not in ("FIXED", "MULTIPLIER"):
            raise ValueError("LOT_MODE must be FIXED or MULTIPLIER")
        if self.lot_mode == "MULTIPLIER" and self.lot_multiplier <= 1.0:
            raise ValueError("LOT_MULTIPLIER should be > 1.0")

        if str(self.tp_mode).upper() not in ("ANCHOR_POINTS", "BASKET_ANCHOR_PROFIT_POINTS"):
            raise ValueError("TP_MODE must be ANCHOR_POINTS or BASKET_ANCHOR_PROFIT_POINTS")
        if self.tp_points <= 0:
            raise ValueError("TP_POINTS must be > 0")
        if self.min_tp_buffer_points < 0:
            raise ValueError("MIN_TP_BUFFER_POINTS must be >= 0")

        if self.sleep_sec < 0.05:
            raise ValueError("SLEEP_SEC too small")
        if self.cooldown_modify_sec < 0:
            raise ValueError("COOLDOWN_MODIFY_SEC must be >= 0")

        if self.reentry_tol_points < 0:
            raise ValueError("REENTRY_TOL_POINTS must be >= 0")
        if self.reentry_cooldown_sec < 0:
            raise ValueError("REENTRY_COOLDOWN_SEC must be >= 0")

        if self.hedge1_sl_points <= 0:
            raise ValueError("HEDGE1_SL_POINTS must be > 0")
        if self.hedge2_sl_points <= 0:
            raise ValueError("HEDGE2_SL_POINTS must be > 0")
        if self.hedge2_trigger_points <= 0:
            raise ValueError("HEDGE2_TRIGGER_POINTS must be > 0")
        if self.cluster_tp_points <= 0:
            raise ValueError("CLUSTER_TP_POINTS must be > 0")

        if self.hedge_sl_risk_pct < 0:
            raise ValueError("HEDGE_SL_RISK_PCT must be >= 0")
        if self.hedge_sl_min_points < 0:
            raise ValueError("HEDGE_SL_MIN_POINTS must be >= 0")
        if self.hedge_sl_max_points_near_entry <= 0:
            raise ValueError("HEDGE_SL_MAX_POINTS_NEAR_ENTRY must be > 0")

        if self.loss_cut_total_percent <= 0:
            raise ValueError("LOSS_CUT_TOTAL_PERCENT must be > 0")
        if self.hedge_loss_cap_percent <= 0:
            raise ValueError("HEDGE_LOSS_CAP_PERCENT must be > 0")
        if self.hedge_force_dd_percent <= 0:
            raise ValueError("HEDGE_FORCE_DD_PERCENT must be > 0")

        if self.dd_log_every_sec < 0:
            raise ValueError("DD_LOG_EVERY_SEC must be >= 0")
        if self.dd_log_min_delta < 0:
            raise ValueError("DD_LOG_MIN_DELTA must be >= 0")
        if str(self.rsi_kill_mode).upper() not in ("SOFT", "HARD", "KILL"):
            raise ValueError("RSI_KILL_MODE must be SOFT or HARD")


def _resolve_env_file(env_path: str) -> Path:
    this_file = Path(__file__).resolve()
    src_dir = this_file.parents[1]
    project_root = src_dir.parent
    abs_env = Path(env_path)
    if not abs_env.is_absolute():
        cand_root = project_root / env_path
        cand_src = src_dir / env_path
        abs_env = cand_root if cand_root.exists() else cand_src
    return abs_env


def _make_bot_settings() -> BotSettings:
    bot_cfg = BotSettings(
        symbol_base=(os.getenv("SYMBOL") or os.getenv("SYMBOL_BASE") or "XAUUSD").strip().upper(),
        point=_env_float("SYMBOL_POINT", 0.0),
        bot_magic_dca=_env_int("BOT_MAGIC_DCA", 26001),
        bot_magic_hedge=_env_int("BOT_MAGIC_HEDGE", 26002),

        sleep_sec=_env_float("SLEEP_SEC", 0.05),
        cooldown_modify_sec=_env_float("COOLDOWN_MODIFY_SEC", 0.8),

        entry_lot=_env_float("ENTRY_LOT", 0.10),
        entry_cooldown_sec=_env_float("ENTRY_COOLDOWN_SEC", 15.0),
        ema_fast=_env_int("EMA_FAST", 20),
        ema_slow=_env_int("EMA_SLOW", 50),

        step_points=_env_int("STEP_POINTS", 3000),
        max_dca_orders=_env_int("MAX_DCA_ORDERS", 7),

        dca_min_seconds_between_levels=_env_float("DCA_MIN_SECONDS_BETWEEN_LEVELS", 1.2),
        dca_cross_level_rearm_points=_env_int("DCA_CROSS_LEVEL_REARM_POINTS", 0),
        enable_dca_cross_level_rearm=_env_bool("ENABLE_DCA_CROSS_LEVEL_REARM", True),
        enable_safe_skip_when_point_invalid=_env_bool("ENABLE_SAFE_SKIP_WHEN_POINT_INVALID", True),

        lot_mode=_env_lot_mode("LOT_MODE", "MULTIPLIER"),
        lot_multiplier=_env_float("LOT_MULTIPLIER", 1.3),

        tp_mode=_env_tp_mode("TP_MODE", "ANCHOR_POINTS"),
        tp_points=_env_int("TP_POINTS", 3000),
        min_tp_buffer_points=_env_int("MIN_TP_BUFFER_POINTS", 0),

        hedge_step_points=_env_int("HEDGE_STEP_POINTS", 3000),
        hedge_tp_points=_env_int("HEDGE_TP_POINTS", 3000),
        hedge2_lot_mult=_env_float("HEDGE2_LOT_MULT", 2.0),

        use_stop_level_guard=_env_bool("USE_STOP_LEVEL_GUARD", True),
        bot_db_path=_env_str("BOT_DB_PATH", "bot.db"),

        reentry_tol_points=_env_int("REENTRY_TOL_POINTS", 50),
        reentry_cooldown_sec=_env_float("REENTRY_COOLDOWN_SEC", 2.0),

        hedge1_sl_points=_env_int("HEDGE1_SL_POINTS", 200),
        hedge2_sl_points=_env_int("HEDGE2_SL_POINTS", 200),
        hedge2_trigger_points=_env_int("HEDGE2_TRIGGER_POINTS", 5000),
        cluster_tp_points=_env_int("CLUSTER_TP_POINTS", 3000),

        hedge_sl_risk_pct=_env_float("HEDGE_SL_RISK_PCT", 0.2),
        hedge_sl_min_points=_env_int("HEDGE_SL_MIN_POINTS", 20),
        hedge_sl_max_points_near_entry=_env_int("HEDGE_SL_MAX_POINTS_NEAR_ENTRY", 300),

        loss_cut_total_percent=_env_float("LOSS_CUT_TOTAL_PERCENT", 15.0),
        hedge_loss_cap_percent=_env_float("HEDGE_LOSS_CAP_PERCENT", 5.0),
        hedge_force_dd_percent=_env_float("HEDGE_FORCE_DD_PERCENT", 10.0),

        dd_log_every_sec=_env_float("DD_LOG_EVERY_SEC", 5.0),
        dd_log_min_delta=_env_float("DD_LOG_MIN_DELTA", 0.50),
        enable_rsi_kill=_env_bool("ENABLE_RSI_KILL", False),
        rsi_kill_mode=_env_str("RSI_KILL_MODE", "SOFT"),

        log_enabled=_env_int("LOG_ENABLED", 1),
        enable_sqlite=_env_int("ENABLE_SQLITE", 0),
    )
    bot_cfg.validate()
    return bot_cfg


def load_bot_settings_only(env_path: str = "bot_framework.env") -> BotSettings:
    """Load BotSettings from env file without requiring MT5_* in that file (runner supplies MT5)."""
    load_dotenv(str(_resolve_env_file(env_path)), override=True)
    return _make_bot_settings()


def load_settings(env_path: str = "bot_framework.env") -> Tuple[MT5Settings, BotSettings]:
    abs_env = _resolve_env_file(env_path)
    load_dotenv(str(abs_env), override=True)

    login_str = os.getenv("MT5_ACCOUNT") or os.getenv("MT5_LOGIN") or ""
    if not login_str:
        raise RuntimeError(f"Missing env: MT5_ACCOUNT (or MT5_LOGIN). Loaded env file: {abs_env}")

    mt5_cfg = MT5Settings(
        login=int(login_str),
        password=_env("MT5_PASSWORD"),
        server=_env("MT5_SERVER"),
        path=_env("MT5_PATH"),
        data_path=os.getenv("MT5_DATA_PATH", "") or "",
    )

    bot_cfg = _make_bot_settings()
    return mt5_cfg, bot_cfg