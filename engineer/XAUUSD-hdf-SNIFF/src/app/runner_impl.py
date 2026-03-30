from __future__ import annotations

import importlib
import logging
import os
import threading
import time
from dataclasses import dataclass
from datetime import datetime
from types import SimpleNamespace
from typing import Any, Callable, Iterable, List

import MetaTrader5 as mt5


log = logging.getLogger(__name__)


@dataclass
class RuntimeCtx:
    symbol: str
    cfg: Any
    stop_event: threading.Event
    job: dict[str, Any] | None = None
    mt5_gateway: Any = None
    mt5_cfg: Any = None
    mt5_client: Any = None
    mt5: Any = None
    config: Any = None
    strategy_module: str | None = None

    def __post_init__(self) -> None:
        if self.config is None:
            self.config = self.cfg
        if self.cfg is None:
            self.cfg = self.config
        if self.mt5 is None:
            self.mt5 = self.mt5_client
        if self.job is None:
            self.job = {}


def _set_cfg_attr(cfg: Any, name: str, value: Any) -> None:
    try:
        setattr(cfg, name, value)
    except Exception:
        pass


def _cfg_to_mutable(cfg: Any) -> Any:
    if cfg is None:
        return SimpleNamespace()

    if isinstance(cfg, SimpleNamespace):
        ns = cfg
    elif isinstance(cfg, dict):
        ns = SimpleNamespace(**cfg)
    else:
        try:
            ns = SimpleNamespace(**dict(vars(cfg)))
        except Exception:
            try:
                ns = SimpleNamespace(**dict(cfg.__dict__))
            except Exception:
                ns = SimpleNamespace()

    if getattr(ns, "balance", None) is None:
        ns.balance = 0.0
    if getattr(ns, "equity", None) is None:
        ns.equity = 0.0
    if getattr(ns, "margin", None) is None:
        ns.margin = 0.0
    if getattr(ns, "margin_free", None) is None:
        ns.margin_free = 0.0

    return ns


def _extract_job(x: Any) -> dict[str, Any]:
    job = getattr(x, "job", None)
    if isinstance(job, dict):
        return dict(job)

    raw_job = getattr(x, "_job", None)
    if isinstance(raw_job, dict):
        return dict(raw_job)

    getter = getattr(x, "get", None)
    if callable(getter):
        collected: dict[str, Any] = {}
        for key in (
            "deployment_id",
            "telegram_id",
            "strategy_id",
            "bot_code",
            "strategy_module",
            "action_executor_module",
            "account_login",
            "account_password",
            "account_server",
            "terminal_path",
            "mt5_path",
            "symbol",
            "profile_id",
            "slot_id",
        ):
            try:
                value = getter(key, None)
            except TypeError:
                try:
                    value = getter(key)
                except Exception:
                    value = None
            except Exception:
                value = None

            if value is not None:
                collected[key] = value

        return collected

    return {}


def _extract_mt5_client(x: Any) -> Any:
    client = getattr(x, "mt5_client", None)
    if client is None:
        client = getattr(x, "mt5", None)
    return client


def _extract_mt5_cfg(x: Any, job: dict[str, Any], cfg: Any) -> Any:
    mt5_cfg = getattr(x, "mt5_cfg", None)
    if mt5_cfg is not None:
        return mt5_cfg

    try:
        cfg_mt5_cfg = getattr(cfg, "mt5_cfg", None)
    except Exception:
        cfg_mt5_cfg = None
    if cfg_mt5_cfg is not None:
        return cfg_mt5_cfg

    config_obj = getattr(x, "config", None)
    try:
        config_mt5_cfg = getattr(config_obj, "mt5_cfg", None)
    except Exception:
        config_mt5_cfg = None
    if config_mt5_cfg is not None:
        return config_mt5_cfg

    terminal_path = (
        job.get("terminal_path")
        or job.get("mt5_path")
        or getattr(cfg, "terminal_path", None)
        or getattr(cfg, "path", None)
    )
    login_v = (
        job.get("account_login")
        or job.get("login")
        or getattr(cfg, "login", None)
    )
    password_v = (
        job.get("account_password")
        or job.get("password")
        or getattr(cfg, "password", None)
    )
    server_v = (
        job.get("account_server")
        or job.get("server")
        or getattr(cfg, "server", None)
    )

    if terminal_path or login_v or password_v or server_v:
        log.warning(
            "[RUN][CTX] mt5_cfg missing on incoming runtime; synthesize from runtime/job "
            "login=%s server=%s terminal_path=%s",
            login_v,
            server_v,
            terminal_path,
        )
        return SimpleNamespace(
            terminal_path=terminal_path or None,
            path=terminal_path or None,
            login=login_v,
            password=password_v,
            server=server_v,
        )

    return None


def _env_strategy_module() -> str | None:
    return (
        os.getenv("STRATEGY_MODULE", "").strip()
        or os.getenv("BOT_STRATEGY_MODULE", "").strip()
        or None
    )


def _to_runtime_ctx(x: Any) -> RuntimeCtx:
    stop_evt = getattr(x, "stop_event", None)
    if stop_evt is None:
        stop_evt = threading.Event()

    cfg = getattr(x, "cfg", None)
    if cfg is None:
        cfg = getattr(x, "config", None)
    cfg = _cfg_to_mutable(cfg)

    job = _extract_job(x)

    symbol = (
        getattr(x, "symbol", None)
        or job.get("symbol")
        or getattr(cfg, "symbol", None)
        or getattr(cfg, "symbol_mapped", None)
        or getattr(cfg, "symbol_base", None)
        or "XAUUSD"
    )

    strategy_module = (
        getattr(x, "strategy_module", None)
        or job.get("strategy_module")
        or getattr(cfg, "strategy_module", None)
        or _env_strategy_module()
        or None
    )

    mt5_client = _extract_mt5_client(x)
    mt5_cfg = _extract_mt5_cfg(x, job, cfg)

    rt = RuntimeCtx(
        symbol=str(symbol),
        cfg=cfg,
        config=cfg,
        stop_event=stop_evt,
        job=job,
        mt5_gateway=getattr(x, "mt5_gateway", None),
        mt5_cfg=mt5_cfg,
        mt5_client=mt5_client,
        mt5=mt5_client,
        strategy_module=strategy_module,
    )

    _set_cfg_attr(rt.cfg, "symbol", rt.symbol)
    _set_cfg_attr(rt.cfg, "symbol_mapped", rt.symbol)
    _set_cfg_attr(rt.cfg, "mt5_cfg", rt.mt5_cfg)
    _set_cfg_attr(rt.cfg, "mt5_client", rt.mt5_client)
    _set_cfg_attr(rt.cfg, "strategy_module", rt.strategy_module)
    if getattr(rt.cfg, "mt5", None) is None:
        _set_cfg_attr(rt.cfg, "mt5", rt.mt5_client)
    if getattr(rt.cfg, "config", None) is None:
        _set_cfg_attr(rt.cfg, "config", rt.cfg)
    if getattr(rt.cfg, "stop_event", None) is None:
        _set_cfg_attr(rt.cfg, "stop_event", rt.stop_event)

    return rt


def _tick(symbol: str):
    try:
        return mt5.symbol_info_tick(symbol)
    except Exception:
        return None


def _positions_for_symbol(symbol: str) -> List[Any]:
    try:
        return list(mt5.positions_get(symbol=symbol) or [])
    except Exception:
        return []


def _position_by_ticket(ticket: int) -> Any | None:
    if ticket <= 0:
        return None
    try:
        rows = list(mt5.positions_get(ticket=int(ticket)) or [])
    except Exception:
        rows = []
    return rows[0] if rows else None


def _resolve_symbol_with_tick(requested_symbol: str, cfg: Any) -> str:
    base = str(requested_symbol or "").strip()
    candidates: list[str] = []

    def _add(value: Any) -> None:
        s = str(value or "").strip()
        if s and s not in candidates:
            candidates.append(s)

    _add(base)
    _add(getattr(cfg, "symbol", None))
    _add(getattr(cfg, "symbol_mapped", None))
    _add(getattr(cfg, "symbol_base", None))

    if base:
        _add(base + "m")
        _add(base + "M")

    for s in candidates:
        try:
            mt5.symbol_select(s, True)
        except Exception:
            pass

        if _tick(s) is not None:
            return s

    return base


def _hydrate_symbol_meta(rt: RuntimeCtx) -> None:
    requested_symbol = str(rt.symbol or "").strip()
    candidates: list[str] = []

    def _add(value: Any) -> None:
        s = str(value or "").strip()
        if s and s not in candidates:
            candidates.append(s)

    _add(requested_symbol)
    _add(getattr(rt.cfg, "symbol", None))
    _add(getattr(rt.cfg, "symbol_mapped", None))
    _add(getattr(rt.cfg, "symbol_base", None))

    if requested_symbol:
        _add(requested_symbol + "m")
        _add(requested_symbol + "M")

    resolved_symbol = requested_symbol
    info = None

    for candidate in candidates:
        try:
            mt5.symbol_select(candidate, True)
        except Exception:
            pass

        try:
            candidate_info = mt5.symbol_info(candidate)
        except Exception:
            candidate_info = None

        if candidate_info is None:
            continue

        point = float(getattr(candidate_info, "point", 0.0) or 0.0)
        if point > 0.0 or _tick(candidate) is not None:
            resolved_symbol = candidate
            info = candidate_info
            break

    if info is None:
        return

    point = float(getattr(info, "point", 0.0) or 0.0)
    digits = int(getattr(info, "digits", 0) or 0)
    tick_size = float(getattr(info, "trade_tick_size", 0.0) or 0.0)
    tick_value = float(getattr(info, "trade_tick_value", 0.0) or 0.0)
    volume_min = float(getattr(info, "volume_min", 0.0) or 0.0)
    volume_max = float(getattr(info, "volume_max", 0.0) or 0.0)
    volume_step = float(getattr(info, "volume_step", 0.0) or 0.0)
    stops = int(getattr(info, "trade_stops_level", 0) or 0)
    freeze = int(getattr(info, "trade_freeze_level", 0) or 0)

    if resolved_symbol and resolved_symbol != rt.symbol:
        log.info("[RUN] hydrate symbol remapped %s -> %s", rt.symbol, resolved_symbol)
        rt.symbol = resolved_symbol

    if float(getattr(rt.cfg, "point", 0.0) or 0.0) <= 0.0:
        _set_cfg_attr(rt.cfg, "point", point)

    if int(getattr(rt.cfg, "digits", 0) or 0) <= 0:
        _set_cfg_attr(rt.cfg, "digits", digits)

    if float(getattr(rt.cfg, "trade_tick_size", 0.0) or 0.0) <= 0.0:
        _set_cfg_attr(rt.cfg, "trade_tick_size", tick_size)

    if float(getattr(rt.cfg, "trade_tick_value", 0.0) or 0.0) <= 0.0:
        _set_cfg_attr(rt.cfg, "trade_tick_value", tick_value)

    if float(getattr(rt.cfg, "volume_min", 0.0) or 0.0) <= 0.0:
        _set_cfg_attr(rt.cfg, "volume_min", volume_min)

    if float(getattr(rt.cfg, "volume_max", 0.0) or 0.0) <= 0.0:
        _set_cfg_attr(rt.cfg, "volume_max", volume_max)

    if float(getattr(rt.cfg, "volume_step", 0.0) or 0.0) <= 0.0:
        _set_cfg_attr(rt.cfg, "volume_step", volume_step)

    if int(getattr(rt.cfg, "trade_stops_level", 0) or 0) <= 0:
        _set_cfg_attr(rt.cfg, "trade_stops_level", stops)

    if int(getattr(rt.cfg, "trade_freeze_level", 0) or 0) <= 0:
        _set_cfg_attr(rt.cfg, "trade_freeze_level", freeze)

    _set_cfg_attr(rt.cfg, "symbol", rt.symbol)
    _set_cfg_attr(rt.cfg, "symbol_mapped", rt.symbol)


def _update_account_snapshot(rt: RuntimeCtx) -> None:
    try:
        ai = mt5.account_info()
    except Exception:
        ai = None

    if ai is None:
        return

    _set_cfg_attr(rt.cfg, "balance", float(getattr(ai, "balance", 0.0) or 0.0))
    _set_cfg_attr(rt.cfg, "equity", float(getattr(ai, "equity", 0.0) or 0.0))
    _set_cfg_attr(rt.cfg, "margin", float(getattr(ai, "margin", 0.0) or 0.0))
    _set_cfg_attr(rt.cfg, "margin_free", float(getattr(ai, "margin_free", 0.0) or 0.0))


def _signal_timeframe_key(cfg: Any | None = None) -> str:
    candidates = [
        os.getenv("SIGNAL_TIMEFRAME", "").strip(),
        os.getenv("ENTRY_TIMEFRAME", "").strip(),
        os.getenv("TIMEFRAME", "").strip(),
    ]

    if cfg is not None:
        for name in (
            "signal_timeframe",
            "entry_timeframe",
            "timeframe",
            "tf",
        ):
            try:
                value = getattr(cfg, name, None)
            except Exception:
                value = None
            if value is not None:
                candidates.append(str(value).strip())

    for raw in candidates:
        if raw:
            return raw.upper()

    return "M5"


def _timeframe_rank(tf_key: str) -> int | None:
    ranks = {
        "M1": 1,
        "M2": 2,
        "M3": 3,
        "M4": 4,
        "M5": 5,
        "M6": 6,
        "M10": 10,
        "M12": 12,
        "M15": 15,
        "M20": 20,
        "M30": 30,
        "H1": 60,
        "H2": 120,
        "H3": 180,
        "H4": 240,
        "H6": 360,
        "H8": 480,
        "H12": 720,
        "D1": 1440,
        "W1": 10080,
        "MN1": 43200,
    }
    return ranks.get(str(tf_key or "").strip().upper())


def _mt5_timeframe_from_key(tf_key: str):
    mapping = {
        "M1": getattr(mt5, "TIMEFRAME_M1", None),
        "M2": getattr(mt5, "TIMEFRAME_M2", None),
        "M3": getattr(mt5, "TIMEFRAME_M3", None),
        "M4": getattr(mt5, "TIMEFRAME_M4", None),
        "M5": getattr(mt5, "TIMEFRAME_M5", None),
        "M6": getattr(mt5, "TIMEFRAME_M6", None),
        "M10": getattr(mt5, "TIMEFRAME_M10", None),
        "M12": getattr(mt5, "TIMEFRAME_M12", None),
        "M15": getattr(mt5, "TIMEFRAME_M15", None),
        "M20": getattr(mt5, "TIMEFRAME_M20", None),
        "M30": getattr(mt5, "TIMEFRAME_M30", None),
        "H1": getattr(mt5, "TIMEFRAME_H1", None),
        "H2": getattr(mt5, "TIMEFRAME_H2", None),
        "H3": getattr(mt5, "TIMEFRAME_H3", None),
        "H4": getattr(mt5, "TIMEFRAME_H4", None),
        "H6": getattr(mt5, "TIMEFRAME_H6", None),
        "H8": getattr(mt5, "TIMEFRAME_H8", None),
        "H12": getattr(mt5, "TIMEFRAME_H12", None),
        "D1": getattr(mt5, "TIMEFRAME_D1", None),
        "W1": getattr(mt5, "TIMEFRAME_W1", None),
        "MN1": getattr(mt5, "TIMEFRAME_MN1", None),
    }
    return mapping.get(str(tf_key or "").strip().upper())


def _should_force_chart_open(tf_key: str) -> bool:
    rank = _timeframe_rank(tf_key)
    return rank is not None and rank <= 15


def _env_int(name: str, default: int) -> int:
    raw = str(os.getenv(name, "") or "").strip()
    if not raw:
        return int(default)
    try:
        return int(float(raw))
    except Exception:
        return int(default)


def _format_last_error(err: Any) -> str:
    if err is None:
        return "-"
    if isinstance(err, tuple):
        try:
            return f"{err[0]}:{err[1]}"
        except Exception:
            return str(err)
    return str(err)


def _format_bar_time(ts: int | float | None) -> str:
    try:
        iv = int(ts or 0)
    except Exception:
        iv = 0
    if iv <= 0:
        return "-"
    try:
        return datetime.utcfromtimestamp(iv).strftime("%Y-%m-%d %H:%M:%S")
    except Exception:
        return str(iv)


def _signal_history_needed_bars(cfg: Any | None) -> int:
    ema_slow = _env_int("EMA_SLOW", 0)
    if ema_slow <= 0:
        ema_slow = 21
        if cfg is not None:
            for name in ("ema_slow", "EMA_SLOW"):
                try:
                    value = getattr(cfg, name, None)
                except Exception:
                    value = None
                if value is not None:
                    try:
                        ema_slow = int(float(value))
                        break
                    except Exception:
                        pass

    entry_signal_bars = _env_int("ENTRY_SIGNAL_BARS", 0)
    if entry_signal_bars <= 0 and cfg is not None:
        for name in ("entry_signal_bars", "ENTRY_SIGNAL_BARS"):
            try:
                value = getattr(cfg, name, None)
            except Exception:
                value = None
            if value is not None:
                try:
                    entry_signal_bars = int(float(value))
                    break
                except Exception:
                    pass

    return max(int(ema_slow) + int(entry_signal_bars) + 4, 64)


def _rates_snapshot(symbol: str, tf_key: str, requested_bars: int) -> dict[str, Any]:
    snapshot = {
        "symbol": symbol,
        "tf_key": tf_key,
        "requested": int(max(1, requested_bars)),
        "got": 0,
        "last_bar_ts": 0,
        "last_bar": "-",
        "last_close": None,
        "error": None,
    }

    timeframe = _mt5_timeframe_from_key(tf_key)
    if timeframe is None:
        snapshot["error"] = f"unsupported_timeframe:{tf_key}"
        return snapshot

    try:
        rates = mt5.copy_rates_from_pos(symbol, timeframe, 0, int(snapshot["requested"]))
    except Exception as e:
        snapshot["error"] = f"exception:{e}"
        return snapshot

    if rates is None:
        snapshot["error"] = _format_last_error(mt5.last_error())
        return snapshot

    try:
        got = int(len(rates))
    except Exception:
        got = 0

    snapshot["got"] = got
    if got <= 0:
        snapshot["error"] = _format_last_error(mt5.last_error())
        return snapshot

    try:
        last = rates[-1]
    except Exception:
        last = None

    last_ts = 0
    last_close = None

    if last is not None:
        try:
            last_ts = int(last["time"])
        except Exception:
            try:
                last_ts = int(getattr(last, "time", 0) or 0)
            except Exception:
                last_ts = 0

        try:
            last_close = float(last["close"])
        except Exception:
            try:
                last_close = float(getattr(last, "close", 0.0) or 0.0)
            except Exception:
                last_close = None

    snapshot["last_bar_ts"] = last_ts
    snapshot["last_bar"] = _format_bar_time(last_ts)
    snapshot["last_close"] = last_close
    snapshot["error"] = None
    return snapshot


def _rates_raw(symbol: str, tf_key: str, requested_bars: int) -> list[Any]:
    timeframe = _mt5_timeframe_from_key(tf_key)
    if timeframe is None:
        return []

    try:
        rates = mt5.copy_rates_from_pos(symbol, timeframe, 0, int(max(1, requested_bars)))
    except Exception:
        return []

    if rates is None:
        return []

    try:
        return list(rates)
    except Exception:
        return []


def _fetch_signal_history(symbol: str, tf_key: str, requested_bars: int) -> list[Any]:
    ask_bars = max(1, int(requested_bars))
    attempts = (
        (ask_bars, 0.00),
        (max(ask_bars * 2, 128), 0.10),
        (max(ask_bars * 4, 256), 0.25),
    )

    best: list[Any] = []
    for bars, sleep_sec in attempts:
        if sleep_sec > 0:
            time.sleep(sleep_sec)
        rates = _rates_raw(symbol, tf_key, bars)
        if len(rates) > len(best):
            best = rates
        if len(best) >= ask_bars:
            break

    if len(best) > ask_bars:
        best = best[-ask_bars:]
    return best


def _prime_signal_history_cache(rt: RuntimeCtx, *, force: bool = False) -> None:
    now = time.time()
    last_ts = float(getattr(rt, "_signal_history_cache_ts", 0.0) or 0.0)
    if (not force) and (now - last_ts) < 1.0:
        return

    tf_key = _signal_timeframe_key(rt.cfg)
    requested = max(_signal_history_needed_bars(rt.cfg), 128)
    rates = _fetch_signal_history(rt.symbol, tf_key, requested)
    setattr(rt, "_signal_history_cache_ts", now)

    def _fetcher(symbol: str, timeframe_key: str, bars: int) -> list[Any]:
        cache = getattr(rt, "signal_history_cache", None)
        key = (str(symbol), str(timeframe_key).upper())
        if isinstance(cache, dict):
            cached = cache.get(key)
            if cached:
                seq = list(cached)
                if len(seq) > int(bars):
                    seq = seq[-int(bars):]
                return seq

        pulled = _fetch_signal_history(symbol, timeframe_key, max(int(bars), 128))
        if not pulled:
            return []

        target_cache = getattr(rt, "signal_history_cache", None)
        if not isinstance(target_cache, dict):
            target_cache = {}
            setattr(rt, "signal_history_cache", target_cache)
            _set_cfg_attr(rt.cfg, "signal_history_cache", target_cache)
        target_cache[key] = pulled
        _set_cfg_attr(rt.cfg, "signal_history_cache", target_cache)
        return pulled[-int(bars):] if len(pulled) > int(bars) else pulled

    setattr(rt, "signal_history_fetcher", _fetcher)
    _set_cfg_attr(rt.cfg, "signal_history_fetcher", _fetcher)

    if not rates:
        return

    cache = getattr(rt, "signal_history_cache", None)
    if not isinstance(cache, dict):
        cache = {}
        setattr(rt, "signal_history_cache", cache)
        _set_cfg_attr(rt.cfg, "signal_history_cache", cache)

    cache[(str(rt.symbol), str(tf_key).upper())] = rates
    setattr(rt, "_signal_history_last_good", rates)
    _set_cfg_attr(rt.cfg, "_signal_history_last_good", rates)
    _set_cfg_attr(rt.cfg, "signal_history_cache", cache)


def _history_compact(s: dict[str, Any]) -> str:
    close_text = "-"
    try:
        if s.get("last_close", None) is not None:
            close_text = f"{float(s['last_close']):.3f}"
    except Exception:
        close_text = str(s.get("last_close"))

    err_text = s.get("error") or "-"
    return (
        f"{s.get('tf_key')} got={s.get('got')}/{s.get('requested')} "
        f"last_bar={s.get('last_bar')} last_close={close_text} err={err_text}"
    )


def _probe_signal_history(symbol: str, cfg: Any | None, *, stage: str = "startup") -> bool:
    signal_tf_key = _signal_timeframe_key(cfg)
    need_bars = _signal_history_needed_bars(cfg)
    request_bars = max(need_bars, 128)

    signal_snap = _rates_snapshot(symbol, signal_tf_key, request_bars)
    ok = int(signal_snap.get("got", 0) or 0) >= int(need_bars)

    level = log.info if ok else log.warning
    level(
        "[HISTORY][%s] symbol=%s signal_tf=%s need>=%s %s",
        stage,
        symbol,
        signal_tf_key,
        need_bars,
        _history_compact(signal_snap),
    )

    diag_parts: list[str] = []
    for diag_tf in ("M1", "M5", "M15"):
        diag_snap = _rates_snapshot(symbol, diag_tf, request_bars)
        diag_parts.append(_history_compact(diag_snap))

    log.info("[HISTORY][%s][diag] symbol=%s | %s", stage, symbol, " | ".join(diag_parts))
    return ok


def _maybe_open_chart(symbol: str, cfg: Any | None = None) -> None:
    signal_tf_key = _signal_timeframe_key(cfg)
    signal_tf = _mt5_timeframe_from_key(signal_tf_key)
    force_chart_open = _should_force_chart_open(signal_tf_key)

    skip_chart_open = os.getenv("MT5_SKIP_CHART_OPEN", "1").strip().lower() in (
        "1",
        "true",
        "yes",
        "on",
    )

    if signal_tf is None:
        signal_tf_key = "M5"
        signal_tf = getattr(mt5, "TIMEFRAME_M5", None)

    try:
        mt5.symbol_select(symbol, True)

        if skip_chart_open and not force_chart_open:
            log.info(
                "[RUN] MT5_SKIP_CHART_OPEN=1 -> skip chart_open for %s (signal_tf=%s)",
                symbol,
                signal_tf_key,
            )
            return

        if skip_chart_open and force_chart_open:
            log.info(
                "[RUN] force chart_open for %s because SIGNAL_TIMEFRAME=%s <= M15 (override skip)",
                symbol,
                signal_tf_key,
            )

        if hasattr(mt5, "chart_open"):
            result = mt5.chart_open(symbol, signal_tf)
            log.info(
                "[RUN] chart_open symbol=%s timeframe=%s forced=%s result=%s",
                symbol,
                signal_tf_key,
                force_chart_open,
                result,
            )
        else:
            log.warning(
                "[RUN] chart_open not available (headless); skip %s timeframe=%s",
                symbol,
                signal_tf_key,
            )
    except Exception as e:
        log.warning("[RUN] cannot open chart %s timeframe=%s: %s", symbol, signal_tf_key, e)


def _log_every_sec(cfg: Any) -> float:
    env_value = os.getenv("LOG_EVERY_SEC", "").strip()
    if env_value:
        try:
            return max(0.5, float(env_value))
        except Exception:
            pass

    cfg_value = getattr(cfg, "log_every_sec", None)
    if cfg_value is not None:
        try:
            return max(0.5, float(cfg_value))
        except Exception:
            pass

    return 10.0


def _split_module_candidates(raw: str | None) -> list[str]:
    if not raw:
        return []
    parts: list[str] = []
    for item in str(raw).replace(";", ",").split(","):
        s = item.strip()
        if s and s not in parts:
            parts.append(s)
    return parts


def _iter_strategy_module_candidates(rt: RuntimeCtx) -> list[str]:
    candidates: list[str] = []

    for raw in (
        rt.strategy_module,
        rt.job.get("strategy_module"),
        getattr(rt.cfg, "strategy_module", None),
        os.getenv("STRATEGY_MODULE", ""),
        os.getenv("BOT_STRATEGY_MODULE", ""),
    ):
        for name in _split_module_candidates(raw):
            if name not in candidates:
                candidates.append(name)

    common_fallbacks = [
        "strategies.orchestrator",
        "strategies.main",
        "strategies.entry",
        "strategies.runtime",
        "strategies.strategy",
        "app.strategy",
        "app.strategy_impl",
        "app.runtime",
        "services.strategy",
        "services.runtime",
    ]
    for name in common_fallbacks:
        if name not in candidates:
            candidates.append(name)

    return candidates


def _module_has_hook_mode(mod: Any) -> bool:
    return any(callable(getattr(mod, name, None)) for name in ("on_start", "on_tick", "on_stop"))


def _module_has_run_mode(mod: Any) -> bool:
    return callable(getattr(mod, "run", None))


def _module_has_tick_mode(mod: Any) -> bool:
    return callable(getattr(mod, "tick", None))


def _load_strategy_module(rt: RuntimeCtx) -> tuple[Any, str | None]:
    tried: list[str] = []

    strategy_id = rt.job.get("strategy_id")
    bot_code = rt.job.get("bot_code")

    for module_name in _iter_strategy_module_candidates(rt):
        tried.append(module_name)
        try:
            mod = importlib.import_module(module_name)
        except Exception as e:
            log.debug("[RUN] strategy module import skipped module=%s err=%s", module_name, e)
            continue

        if _module_has_hook_mode(mod):
            log.info("[RUN] loaded strategy hooks module=%s file=%s", module_name, getattr(mod, "__file__", "?"))
            return mod, module_name

        if _module_has_run_mode(mod):
            log.info("[RUN] loaded strategy run module=%s file=%s", module_name, getattr(mod, "__file__", "?"))
            return mod, module_name

        if _module_has_tick_mode(mod):
            log.info("[RUN] loaded strategy tick module=%s file=%s", module_name, getattr(mod, "__file__", "?"))
            return mod, module_name

        log.warning("[RUN] imported module=%s but found no supported hooks/run/tick", module_name)

    log.error(
        "[RUN][ERR] no strategy module resolved explicit=%s strategy_id=%s bot_code=%s tried=%s",
        rt.strategy_module,
        strategy_id,
        bot_code,
        tried,
    )
    return None, None


def _get_hook(mod: Any, name: str) -> Callable[..., Any] | None:
    if mod is None:
        return None
    fn = getattr(mod, name, None)
    return fn if callable(fn) else None


def _call_strategy_tick(mod: Any, rt: RuntimeCtx, tick_obj: Any, positions: List[Any]) -> Any:
    if mod is None:
        return None
    fn = getattr(mod, "tick", None)
    if not callable(fn):
        return None

    try:
        return fn(rt.symbol, positions, tick_obj, rt.cfg)
    except TypeError:
        pass

    try:
        return fn(symbol=rt.symbol, positions=positions, tick_obj=tick_obj, cfg=rt.cfg)
    except TypeError:
        pass

    try:
        return fn(rt, tick_obj, positions)
    except TypeError:
        return fn(rt)


def _iter_executor_module_candidates(rt: RuntimeCtx) -> list[str]:
    candidates: list[str] = []
    for raw in (
        rt.job.get("action_executor_module"),
        getattr(rt.cfg, "action_executor_module", None),
        os.getenv("ACTION_EXECUTOR_MODULE", ""),
        os.getenv("BOT_ACTION_EXECUTOR_MODULE", ""),
    ):
        for name in _split_module_candidates(raw):
            if name not in candidates:
                candidates.append(name)

    common_fallbacks = [
        "infra.execution_gateway",
        "infra.executor",
        "infra.orders",
        "infra.mt5_orders",
        "services.execution_gateway",
        "services.executor",
        "services.action_executor",
    ]
    for name in common_fallbacks:
        if name not in candidates:
            candidates.append(name)
    return candidates


def _get_executor_fn(mod: Any) -> Callable[..., Any] | None:
    for name in ("execute_actions", "apply_actions", "dispatch_actions", "execute"):
        fn = getattr(mod, name, None)
        if callable(fn):
            return fn
    return None


def _load_action_executor(rt: RuntimeCtx, strategy_mod: Any = None) -> tuple[Callable[..., Any] | None, str | None]:
    if strategy_mod is not None:
        fn = _get_executor_fn(strategy_mod)
        if fn is not None:
            return fn, getattr(strategy_mod, "__name__", None)

    for module_name in _iter_executor_module_candidates(rt):
        try:
            mod = importlib.import_module(module_name)
        except Exception as e:
            log.debug("[RUN] action executor import skipped module=%s err=%s", module_name, e)
            continue
        fn = _get_executor_fn(mod)
        if fn is not None:
            log.info("[RUN] loaded action executor module=%s file=%s", module_name, getattr(mod, "__file__", "?"))
            return fn, module_name
        log.debug("[RUN] imported executor candidate=%s but no known function", module_name)
    return None, None


def _action_attr(action: Any, *names: str, default: Any = None) -> Any:
    for name in names:
        if isinstance(action, dict) and name in action:
            value = action.get(name)
        else:
            value = getattr(action, name, None)
        if value is not None:
            return value
    return default


def _action_name(action: Any) -> str:
    raw = _action_attr(action, "type", "action_type", "kind", default="")
    if raw is None:
        return ""
    if hasattr(raw, "name"):
        try:
            return str(raw.name or "").strip().upper()
        except Exception:
            pass
    text = str(raw).strip()
    if not text:
        return ""
    if "." in text:
        text = text.split(".")[-1]
    return text.upper()


def _looks_like_action(action: Any) -> bool:
    if action is None:
        return False
    if isinstance(action, (str, bytes)):
        return False
    return bool(_action_name(action))


def _normalize_action_list(result: Any) -> list[Any]:
    if result is None:
        return []
    if isinstance(result, (list, tuple)):
        return [item for item in result if item is not None]
    if _looks_like_action(result):
        return [result]
    return []


def _normalize_side(value: Any) -> str | None:
    if value is None:
        return None
    if hasattr(value, "name"):
        try:
            text = str(value.name or "").strip().upper()
        except Exception:
            text = ""
    else:
        text = str(value).strip().upper()
        if "." in text:
            text = text.split(".")[-1]

    if text in ("BUY", "LONG", "ORDER_TYPE_BUY"):
        return "BUY"
    if text in ("SELL", "SHORT", "ORDER_TYPE_SELL"):
        return "SELL"

    try:
        iv = int(value)
        if iv == int(getattr(mt5, "ORDER_TYPE_BUY", 0)):
            return "BUY"
        if iv == int(getattr(mt5, "ORDER_TYPE_SELL", 1)):
            return "SELL"
        if iv == 0:
            return "BUY"
        if iv == 1:
            return "SELL"
    except Exception:
        pass
    return None


def _action_ticket(action: Any) -> int:
    value = _action_attr(action, "ticket", "position", "position_ticket", default=0)
    try:
        return int(value or 0)
    except Exception:
        return 0


def _action_volume(action: Any) -> float:
    value = _action_attr(action, "volume", "lot", "lots", "qty", "quantity", default=0.0)
    try:
        return float(value or 0.0)
    except Exception:
        return 0.0


def _action_price(action: Any, tick_obj: Any, order_type: int) -> float:
    explicit = _action_attr(action, "price", "entry_price", default=None)
    try:
        if explicit is not None and float(explicit or 0.0) > 0.0:
            return float(explicit)
    except Exception:
        pass

    bid = float(getattr(tick_obj, "bid", 0.0) or 0.0)
    ask = float(getattr(tick_obj, "ask", 0.0) or 0.0)
    if int(order_type) == int(getattr(mt5, "ORDER_TYPE_BUY", 0)):
        return ask
    return bid


def _cfg_int(cfg: Any, *names: str, default: int = 0) -> int:
    for name in names:
        try:
            value = getattr(cfg, name, None)
        except Exception:
            value = None
        if value is None:
            continue
        try:
            return int(value)
        except Exception:
            continue
    return int(default)


def _request_deviation(cfg: Any) -> int:
    value = _cfg_int(cfg, "deviation", "slippage", "max_deviation", default=20)
    return max(0, value)


def _symbol_for_action(rt: RuntimeCtx, action: Any) -> str:
    symbol = str(_action_attr(action, "symbol", default="") or "").strip()
    if not symbol:
        symbol = str(getattr(rt, "symbol", "") or "").strip()
    if symbol:
        try:
            mt5.symbol_select(symbol, True)
        except Exception:
            pass
    return symbol


def _safe_float(value: Any, default: float = 0.0) -> float:
    try:
        return float(value or 0.0)
    except Exception:
        return default


def _send_request(req: dict[str, Any], *, label: str) -> Any:
    try:
        res = mt5.order_send(req)
    except Exception as e:
        log.exception("[RUN][ERR] order_send failed label=%s req=%s err=%s", label, req, e)
        return None

    if res is None:
        log.error("[RUN][ERR] order_send returned None label=%s req=%s last_error=%s", label, req, mt5.last_error())
        return None

    retcode = int(getattr(res, "retcode", 0) or 0)
    done_codes = {
        int(getattr(mt5, "TRADE_RETCODE_DONE", 10009)),
        int(getattr(mt5, "TRADE_RETCODE_DONE_PARTIAL", 10010)),
        int(getattr(mt5, "TRADE_RETCODE_PLACED", 10008)),
    }
    if retcode not in done_codes:
        log.error(
            "[RUN][ERR] order_send rejected label=%s retcode=%s comment=%s req=%s",
            label,
            retcode,
            getattr(res, "comment", None),
            req,
        )
    else:
        log.info(
            "[RUN] order_send ok label=%s retcode=%s order=%s deal=%s",
            label,
            retcode,
            getattr(res, "order", None),
            getattr(res, "deal", None),
        )
    return res


def _warn_open_margin_shortfall(symbol: str, order_type: int, volume: float, price: float) -> None:
    try:
        calc = getattr(mt5, "order_calc_margin", None)
        if not callable(calc):
            return
        ai = mt5.account_info()
        if ai is None:
            return
        free = float(getattr(ai, "margin_free", 0.0) or 0.0)
        need = float(calc(order_type, symbol, float(volume), float(price)) or 0.0)
        if need <= 0:
            return
        if free < need * 1.08:
            log.warning(
                "[RUN][MARGIN] margin_free=%.2f can_du_khoang=%.2f cho %s lot=%s (10019=thieu tien; giam ENTRY_LOT hoac nap demo)",
                free,
                need,
                symbol,
                volume,
            )
    except Exception:
        pass


def _dispatch_log_action(action: Any) -> None:
    message = _action_attr(action, "message", "msg", "text", default="")
    if message:
        log.info("[STRAT] %s", message)


def _dispatch_modify_sltp(rt: RuntimeCtx, action: Any) -> Any:
    ticket = _action_ticket(action)
    if ticket <= 0:
        log.warning("[RUN] skip modify_sltp because ticket missing action=%r", action)
        return None

    pos = _position_by_ticket(ticket)
    symbol = _symbol_for_action(rt, action)
    if not symbol and pos is not None:
        symbol = str(getattr(pos, "symbol", "") or "").strip()

    sl = _action_attr(action, "sl", "stop_loss", default=None)
    tp = _action_attr(action, "tp", "take_profit", default=None)
    req = {
        "action": mt5.TRADE_ACTION_SLTP,
        "position": ticket,
        "symbol": symbol,
        "sl": _safe_float(sl, 0.0),
        "tp": _safe_float(tp, 0.0),
    }
    return _send_request(req, label="modify_sltp")


def _dispatch_close_position(rt: RuntimeCtx, action: Any, tick_obj: Any) -> Any:
    ticket = _action_ticket(action)
    if ticket <= 0:
        log.warning("[RUN] skip close because ticket missing action=%r", action)
        return None

    pos = _position_by_ticket(ticket)
    symbol = _symbol_for_action(rt, action)
    if pos is not None and not symbol:
        symbol = str(getattr(pos, "symbol", "") or "").strip()

    side = _normalize_side(_action_attr(action, "side", default=None))
    if side is None and pos is not None:
        side = _normalize_side(getattr(pos, "type", None))
    if side is None:
        log.warning("[RUN] skip close because side unresolved ticket=%s action=%r", ticket, action)
        return None

    volume = _action_volume(action)
    if volume <= 0.0 and pos is not None:
        volume = _safe_float(getattr(pos, "volume", 0.0), 0.0)
    if volume <= 0.0:
        log.warning("[RUN] skip close because volume missing ticket=%s action=%r", ticket, action)
        return None

    close_type = mt5.ORDER_TYPE_SELL if side == "BUY" else mt5.ORDER_TYPE_BUY
    price = _action_price(action, tick_obj, close_type)
    req = {
        "action": mt5.TRADE_ACTION_DEAL,
        "symbol": symbol,
        "volume": volume,
        "type": close_type,
        "position": ticket,
        "price": price,
        "deviation": _request_deviation(rt.cfg),
        "magic": _cfg_int(rt.cfg, "bot_magic_dca", "magic", default=0),
        "comment": str(_action_attr(action, "comment", default="") or "runner_close")[:31],
    }
    return _send_request(req, label="close_position")


def _dispatch_open_market(rt: RuntimeCtx, action: Any, tick_obj: Any) -> Any:
    symbol = _symbol_for_action(rt, action)
    if not symbol:
        log.warning("[RUN] skip open because symbol missing action=%r", action)
        return None

    side = _normalize_side(_action_attr(action, "side", "order_side", default=None))
    if side is None:
        name = _action_name(action)
        if name.endswith("BUY") or "_BUY" in name or name == "BUY":
            side = "BUY"
        elif name.endswith("SELL") or "_SELL" in name or name == "SELL":
            side = "SELL"
    if side is None:
        log.warning("[RUN] skip open because side unresolved action=%r", action)
        return None

    volume = _action_volume(action)
    if volume <= 0.0:
        log.warning("[RUN] skip open because volume missing action=%r", action)
        return None

    order_type = mt5.ORDER_TYPE_BUY if side == "BUY" else mt5.ORDER_TYPE_SELL
    price = _action_price(action, tick_obj, order_type)
    req = {
        "action": mt5.TRADE_ACTION_DEAL,
        "symbol": symbol,
        "volume": volume,
        "type": order_type,
        "price": price,
        "deviation": _request_deviation(rt.cfg),
        "magic": int(_action_attr(action, "magic", default=_cfg_int(rt.cfg, "magic", "bot_magic_dca", default=0)) or 0),
        "comment": str(_action_attr(action, "comment", default="") or "runner_open")[:31],
    }

    sl = _safe_float(_action_attr(action, "sl", "stop_loss", default=0.0), 0.0)
    tp = _safe_float(_action_attr(action, "tp", "take_profit", default=0.0), 0.0)
    if sl > 0.0:
        req["sl"] = sl
    if tp > 0.0:
        req["tp"] = tp
    _warn_open_margin_shortfall(symbol, order_type, volume, float(price or 0.0))
    return _send_request(req, label="open_market")


def _dispatch_action_locally(rt: RuntimeCtx, action: Any, tick_obj: Any) -> Any:
    name = _action_name(action)
    if not name:
        return None

    if name in {"LOG", "PRINT", "DEBUG"}:
        _dispatch_log_action(action)
        return None

    if "CLOSE" in name:
        return _dispatch_close_position(rt, action, tick_obj)

    if "SLTP" in name or name in {"MODIFY_SL", "MODIFY_TP", "SET_TP", "SET_SL"}:
        return _dispatch_modify_sltp(rt, action)

    if name.startswith("OPEN") or name in {"BUY", "SELL", "MARKET_ORDER", "PLACE_ORDER"} or "ENTRY" in name or "DCA" in name or "HEDGE" in name:
        if _action_ticket(action) > 0 and _action_attr(action, "sl", "tp", default=None) is not None and _action_volume(action) <= 0:
            return _dispatch_modify_sltp(rt, action)
        return _dispatch_open_market(rt, action, tick_obj)

    log.warning("[RUN] unsupported action type=%s action=%r", name, action)
    return None


def _call_executor_fn(executor_fn: Callable[..., Any], rt: RuntimeCtx, actions: list[Any], tick_obj: Any, positions: List[Any]) -> bool:
    for kwargs in (
        {"actions": actions, "ctx": rt, "tick": tick_obj, "positions": positions},
        {"actions": actions, "rt": rt, "tick": tick_obj, "positions": positions},
        {"actions": actions, "cfg": rt.cfg, "symbol": rt.symbol, "tick_obj": tick_obj, "positions": positions},
    ):
        try:
            executor_fn(**kwargs)
            return True
        except TypeError:
            pass
        except Exception as e:
            log.exception("[RUN][ERR] action executor failed kwargs=%s err=%s", sorted(kwargs.keys()), e)
            return True

    for args in (
        (actions, rt, tick_obj, positions),
        (actions, rt),
        (actions, rt.cfg),
        (actions,),
    ):
        try:
            executor_fn(*args)
            return True
        except TypeError:
            pass
        except Exception as e:
            log.exception("[RUN][ERR] action executor failed argc=%s err=%s", len(args), e)
            return True
    return False


def _dispatch_actions(rt: RuntimeCtx, actions: Iterable[Any], tick_obj: Any, positions: List[Any], executor_fn: Callable[..., Any] | None) -> None:
    materialized = [a for a in list(actions or []) if a is not None]
    if not materialized:
        return

    if executor_fn is not None:
        used = _call_executor_fn(executor_fn, rt, materialized, tick_obj, positions)
        if used:
            return

    for action in materialized:
        try:
            _dispatch_action_locally(rt, action, tick_obj)
        except Exception as e:
            log.exception("[RUN][ERR] local action dispatch failed action=%r err=%s", action, e)


def on_start(rt: RuntimeCtx) -> None:
    return None


def on_tick(rt: RuntimeCtx, tick: Any, positions: List[Any]) -> None:
    return None


def on_stop(rt: RuntimeCtx) -> None:
    return None


def run(ctx: Any) -> None:
    rt = _to_runtime_ctx(ctx)

    log.info(
        "[RUN][CTX] normalized | symbol=%s has_cfg=%s has_config=%s has_mt5_cfg=%s "
        "has_mt5_client=%s has_mt5=%s job_keys=%s strategy_module=%s",
        rt.symbol,
        rt.cfg is not None,
        rt.config is not None,
        rt.mt5_cfg is not None,
        rt.mt5_client is not None,
        rt.mt5 is not None,
        sorted(list(rt.job.keys())) if isinstance(rt.job, dict) else [],
        rt.strategy_module,
    )

    resolved_early = _resolve_symbol_with_tick(rt.symbol, rt.cfg)
    if resolved_early and resolved_early != rt.symbol:
        log.info("[RUN] symbol remapped %s -> %s", rt.symbol, resolved_early)
        rt.symbol = resolved_early
        _set_cfg_attr(rt.cfg, "symbol", rt.symbol)
        _set_cfg_attr(rt.cfg, "symbol_mapped", rt.symbol)

    _hydrate_symbol_meta(rt)

    if getattr(rt.cfg, "sleep_sec", None) is None:
        _set_cfg_attr(rt.cfg, "sleep_sec", 0.05)

    if float(getattr(rt.cfg, "point", 0.0) or 0.0) <= 0.0:
        log.warning("[RUN][CTX] cfg.point still missing or <= 0 after hydrate symbol=%s", rt.symbol)
    if rt.mt5_cfg is None:
        log.error("[RUN][CTX] incoming runtime still missing mt5_cfg after normalize symbol=%s", rt.symbol)

    mod, loaded_module_name = _load_strategy_module(rt)

    if mod is not None and _module_has_run_mode(mod) and not _module_has_hook_mode(mod) and not _module_has_tick_mode(mod):
        log.info(
            "[RUN] delegating control to strategy.run module=%s symbol=%s",
            loaded_module_name,
            rt.symbol,
        )
        try:
            mod.run(rt)
        except Exception as e:
            log.exception(
                "[RUN][ERR] delegated strategy.run failed module=%s symbol=%s err=%s",
                loaded_module_name,
                rt.symbol,
                e,
            )
        return

    ext_on_start = _get_hook(mod, "on_start") or on_start
    ext_on_tick = _get_hook(mod, "on_tick") or on_tick
    ext_on_stop = _get_hook(mod, "on_stop") or on_stop
    has_tick_mode = _module_has_tick_mode(mod)
    executor_fn, executor_module_name = _load_action_executor(rt, strategy_mod=mod)

    _update_account_snapshot(rt)
    _maybe_open_chart(rt.symbol, rt.cfg)

    history_probe_every = 60.0
    history_probe_last_ts = 0.0

    startup_history_ok = _probe_signal_history(rt.symbol, rt.cfg, stage="startup")
    history_probe_last_ts = time.time()
    _prime_signal_history_cache(rt, force=True)

    if not startup_history_ok and _should_force_chart_open(_signal_timeframe_key(rt.cfg)):
        for attempt in range(1, 4):
            if rt.stop_event.wait(timeout=0.8):
                break
            startup_history_ok = _probe_signal_history(
                rt.symbol,
                rt.cfg,
                stage=f"startup_retry_{attempt}",
            )
            history_probe_last_ts = time.time()
            if startup_history_ok:
                break

    sleep_sec = float(getattr(rt.cfg, "sleep_sec", 0.05) or 0.05)
    stat_every = _log_every_sec(rt.cfg)
    acc_every = 0.5
    try:
        no_tick_log_every = max(5.0, float(os.getenv("BOT_NO_TICK_LOG_EVERY_SEC", "60") or "60"))
    except Exception:
        no_tick_log_every = 60.0

    last_stat_ts = 0.0
    last_acc_ts = 0.0
    last_no_tick_log_ts = 0.0

    log.info(
        "[RUN] alive | symbol=%s sleep=%.3fs point=%s digits=%s strategy_module=%s loaded_module=%s has_tick_mode=%s executor=%s",
        rt.symbol,
        sleep_sec,
        getattr(rt.cfg, "point", None),
        getattr(rt.cfg, "digits", None),
        rt.strategy_module,
        loaded_module_name,
        has_tick_mode,
        executor_module_name,
    )

    if mod is None:
        log.error("[RUN][ERR] no strategy hooks/run/tick loaded; adapter is running in NO-OP mode")

    try:
        ext_on_start(rt)
    except Exception as e:
        log.exception("[RUN][ERR] on_start failed symbol=%s err=%s", rt.symbol, e)

    while not rt.stop_event.is_set():
        try:
            now = time.time()
            tick_obj = _tick(rt.symbol)

            if tick_obj is None:
                if (now - last_no_tick_log_ts) >= no_tick_log_every:
                    log.info("[STAT] no_tick symbol=%s -> symbol_info_tick returned None", rt.symbol)
                    last_no_tick_log_ts = now
                rt.stop_event.wait(timeout=min(0.2, max(0.05, sleep_sec)))
                continue

            if (now - last_acc_ts) >= acc_every:
                _update_account_snapshot(rt)
                last_acc_ts = now

            _prime_signal_history_cache(rt)
            positions = _positions_for_symbol(rt.symbol)

            if (now - history_probe_last_ts) >= history_probe_every and len(positions) == 0:
                _probe_signal_history(rt.symbol, rt.cfg, stage="loop")
                history_probe_last_ts = now

            if (now - last_stat_ts) >= stat_every:
                log.info(
                    "[STAT] pos=%s bid=%s ask=%s balance=%s equity=%s",
                    len(positions),
                    getattr(tick_obj, "bid", None),
                    getattr(tick_obj, "ask", None),
                    getattr(rt.cfg, "balance", None),
                    getattr(rt.cfg, "equity", None),
                )
                if float(getattr(rt.cfg, "point", 0.0) or 0.0) <= 0.0:
                    log.error("[CFG] missing cfg.point on runtime context")
                if rt.mt5_cfg is None:
                    log.error("[CFG] missing mt5_cfg on runtime context")
                last_stat_ts = now

            result = None
            if has_tick_mode:
                result = _call_strategy_tick(mod, rt, tick_obj, positions)
            else:
                result = ext_on_tick(rt, tick_obj, positions)

            actions = _normalize_action_list(result)
            if actions:
                _dispatch_actions(rt, actions, tick_obj, positions, executor_fn)

        except Exception as e:
            log.exception("[RUN][ERR] strategy exception symbol=%s err=%s", rt.symbol, e)

        rt.stop_event.wait(timeout=max(0.01, sleep_sec))

    try:
        ext_on_stop(rt)
    except Exception as e:
        log.exception("[RUN][ERR] on_stop failed symbol=%s err=%s", rt.symbol, e)

    log.info("[RUN] stop requested | symbol=%s", rt.symbol)
