from __future__ import annotations

import hashlib
import logging
import time
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from .engine import EmaCrossDcaEngine
from .models import PriceBar, SymbolMeta
from .settings import BotSettings

log = logging.getLogger(__name__)

_ENGINES: dict[str, EmaCrossDcaEngine] = {}
_HISTORY: dict[str, "Mt5HistoryProvider"] = {}


def _has_history_api(candidate: Any) -> bool:
    if candidate is None:
        return False
    has_symbol_info = callable(getattr(candidate, "symbol_info", None))
    has_copy_rates = callable(getattr(candidate, "copy_rates_from_pos", None)) or callable(getattr(candidate, "copy_rates_from", None))
    return bool(has_symbol_info and has_copy_rates)


def _iter_mt5_candidates(rt: Any) -> list[tuple[str, Any]]:
    candidates: list[tuple[str, Any]] = []
    seen: set[int] = set()

    try:
        import MetaTrader5 as mt5
        candidates.append(("raw_mt5", mt5))
        seen.add(id(mt5))
    except Exception:
        pass

    for label, attr in (("rt.mt5", "mt5"), ("rt.mt5_client", "mt5_client")):
        candidate = getattr(rt, attr, None)
        if candidate is None:
            continue
        key = id(candidate)
        if key in seen:
            continue
        seen.add(key)
        candidates.append((label, candidate))

    return candidates


def _resolve_mt5(rt: Any) -> Any:
    candidates = _iter_mt5_candidates(rt)

    for _, candidate in candidates:
        if _has_history_api(candidate):
            return candidate

    for _, candidate in candidates:
        if candidate is not None:
            return candidate

    return None


def _runtime_symbol(rt: Any) -> str:
    return str(
        getattr(rt, "symbol", "")
        or getattr(getattr(rt, "cfg", None), "symbol", "")
        or "XAUUSD"
    )


def _runtime_settings(rt: Any) -> BotSettings:
    return BotSettings.from_runtime(getattr(rt, "cfg", None))


def _bars_needed_from_settings(settings: BotSettings) -> int:
    return max(int(settings.ema_slow) + int(settings.entry_signal_bars) + 4, 64)


def _file_digest(path: Path) -> str:
    try:
        return hashlib.sha1(path.read_bytes()).hexdigest()[:12]
    except Exception:
        return "missing"


def _runtime_fingerprint() -> str:
    here = Path(__file__).resolve()
    src_root = here.parents[2]
    files = [
        here,
        here.with_name("engine.py"),
        here.with_name("indicators.py"),
        here.with_name("position_view.py"),
        src_root / "infra" / "mt5_orders.py",
    ]
    parts = [f"{path.name}:{_file_digest(path)}" for path in files]
    return ",".join(parts)


def _log_runtime_diagnostics(rt: Any) -> None:
    settings = _runtime_settings(rt)
    symbol = _runtime_symbol(rt)
    meta = _meta_from_rt(rt)
    mt5 = _resolve_mt5(rt)
    candidate_labels = [label for label, _ in _iter_mt5_candidates(rt)]

    log.info(
        "[BOOT_DIAG] symbol=%s module=%s file=%s fingerprint=%s signal_tf=%s ema=%s/%s entry_lot=%s lot_mode=%s "
        "step_points=%s tp_points=%s max_orders=%s allow_manual_magic_zero=%s pending_ttl=%s status_log_every=%s",
        symbol,
        __name__,
        __file__,
        _runtime_fingerprint(),
        settings.signal_timeframe,
        settings.ema_fast,
        settings.ema_slow,
        settings.entry_lot,
        settings.lot_mode,
        settings.step_points,
        settings.tp_points,
        settings.max_orders,
        settings.allow_manual_magic_zero,
        settings.pending_action_ttl_sec,
        settings.status_log_every_sec,
    )

    log.info(
        "[BOOT_DIAG] symbol_meta symbol=%s point=%s digits=%s tick_size=%s vol_min=%s vol_step=%s vol_max=%s",
        meta.symbol,
        meta.point,
        meta.digits,
        meta.tick_size,
        meta.volume_min,
        meta.volume_step,
        meta.volume_max,
    )
    log.info(
        "[BOOT_DIAG] mt5_candidates=%s resolved_type=%s",
        candidate_labels,
        type(mt5).__name__ if mt5 is not None else "None",
    )

    if mt5 is None:
        log.warning("[BOOT_DIAG] mt5 unavailable on runtime symbol=%s", symbol)
        return

    try:
        terminal = mt5.terminal_info()
    except Exception as exc:
        terminal = None
        log.warning("[BOOT_DIAG] terminal_info exception symbol=%s exc=%s", symbol, exc)

    if terminal is not None:
        log.info(
            "[BOOT_DIAG] terminal connected=%s trade_allowed=%s tradeapi_disabled=%s dlls_allowed=%s "
            "path=%s data_path=%s ping_last=%s",
            getattr(terminal, "connected", None),
            getattr(terminal, "trade_allowed", None),
            getattr(terminal, "tradeapi_disabled", None),
            getattr(terminal, "dlls_allowed", None),
            getattr(terminal, "path", ""),
            getattr(terminal, "data_path", ""),
            getattr(terminal, "ping_last", None),
        )

    try:
        account = mt5.account_info()
    except Exception as exc:
        account = None
        log.warning("[BOOT_DIAG] account_info exception symbol=%s exc=%s", symbol, exc)

    if account is not None:
        log.info(
            "[BOOT_DIAG] account login=%s server=%s leverage=%s trade_allowed=%s balance=%s equity=%s margin_free=%s",
            getattr(account, "login", None),
            getattr(account, "server", ""),
            getattr(account, "leverage", None),
            getattr(account, "trade_allowed", None),
            getattr(account, "balance", None),
            getattr(account, "equity", None),
            getattr(account, "margin_free", None),
        )

    try:
        symbol_info = mt5.symbol_info(symbol)
    except Exception as exc:
        symbol_info = None
        log.warning("[BOOT_DIAG] symbol_info exception symbol=%s exc=%s", symbol, exc)

    if symbol_info is not None:
        log.info(
            "[BOOT_DIAG] symbol_info visible=%s select=%s digits=%s point=%s volume_min=%s volume_step=%s "
            "volume_max=%s stops=%s freeze=%s filling_mode=%s trade_mode=%s",
            getattr(symbol_info, "visible", None),
            getattr(symbol_info, "select", None),
            getattr(symbol_info, "digits", None),
            getattr(symbol_info, "point", None),
            getattr(symbol_info, "volume_min", None),
            getattr(symbol_info, "volume_step", None),
            getattr(symbol_info, "volume_max", None),
            getattr(symbol_info, "trade_stops_level", None),
            getattr(symbol_info, "trade_freeze_level", None),
            getattr(symbol_info, "filling_mode", None),
            getattr(symbol_info, "trade_mode", None),
        )


class Mt5HistoryProvider:
    def __init__(self, rt: Any) -> None:
        self.rt = rt
        self._last_warm_ok: dict[tuple[str, str], float] = {}
        self._last_diag_log: dict[tuple[str, str, str], float] = {}
        self._last_provider_used: dict[tuple[str, str], str] = {}

    def bind_runtime(self, rt: Any) -> None:
        self.rt = rt

    def _runner_cache_key(self, symbol: str, timeframe_key: str) -> tuple[str, str]:
        return (str(symbol), str(timeframe_key).upper())

    def _rates_from_runner_cache(self, symbol: str, timeframe_key: str, bars: int) -> list[Any]:
        cache = getattr(self.rt, "signal_history_cache", None)
        if not isinstance(cache, dict):
            cache = getattr(getattr(self.rt, "cfg", None), "signal_history_cache", None)
        key = self._runner_cache_key(symbol, timeframe_key)

        if isinstance(cache, dict):
            rows = cache.get(key)
            if rows is not None:
                try:
                    seq = list(rows)
                except Exception:
                    seq = []
                if len(seq) > int(bars):
                    seq = seq[-int(bars):]
                if seq:
                    self._last_provider_used[key] = "runner_cache"
                    return seq

        fetcher = getattr(self.rt, "signal_history_fetcher", None)
        if not callable(fetcher):
            fetcher = getattr(getattr(self.rt, "cfg", None), "signal_history_fetcher", None)
        if callable(fetcher):
            try:
                seq = list(fetcher(symbol, timeframe_key, int(bars)) or [])
            except Exception as exc:
                if self._diag_should_log(symbol, timeframe_key, "runner_fetcher_exc"):
                    log.warning(
                        "[HISTORY] runner_fetcher exception symbol=%s timeframe=%s exc=%s",
                        symbol,
                        timeframe_key,
                        exc,
                    )
                seq = []
            if len(seq) > int(bars):
                seq = seq[-int(bars):]
            if seq:
                self._last_provider_used[key] = "runner_fetcher"
                return seq

        last_good = getattr(self.rt, "_signal_history_last_good", None)
        if last_good is None:
            last_good = getattr(getattr(self.rt, "cfg", None), "_signal_history_last_good", None)
        try:
            seq = list(last_good or [])
        except Exception:
            seq = []
        if len(seq) > int(bars):
            seq = seq[-int(bars):]
        if seq:
            self._last_provider_used[key] = "runner_last_good"
            return seq

        return []

    def _diag_should_log(self, symbol: str, timeframe_key: str, topic: str, every_sec: float = 15.0) -> bool:
        key = (str(symbol), str(timeframe_key).upper(), str(topic))
        now = time.monotonic()
        last = float(self._last_diag_log.get(key, 0.0))
        if (now - last) >= float(every_sec):
            self._last_diag_log[key] = now
            return True
        return False

    def _timeframe_value(self, mt5: Any, key: str) -> int:
        if mt5 is None:
            return 0

        lookup = {
            "M1": getattr(mt5, "TIMEFRAME_M1", 1),
            "M5": getattr(mt5, "TIMEFRAME_M5", 5),
            "M15": getattr(mt5, "TIMEFRAME_M15", 15),
            "M30": getattr(mt5, "TIMEFRAME_M30", 30),
            "H1": getattr(mt5, "TIMEFRAME_H1", 60),
        }
        return int(lookup.get(str(key).upper(), lookup["M5"]))

    def _last_error_text(self, mt5: Any | None = None) -> str:
        if mt5 is None:
            mt5 = _resolve_mt5(self.rt)
        if mt5 is None:
            return "mt5_none"

        last_error = getattr(mt5, "last_error", None)
        if not callable(last_error):
            return "last_error_unavailable"

        try:
            err = last_error()
            return str(err)
        except Exception:
            return "last_error_exception"

    def _ensure_symbol_selected(self, mt5: Any, provider_label: str, symbol: str, timeframe_key: str = "M5") -> bool:
        if mt5 is None:
            if self._diag_should_log(symbol, timeframe_key, "mt5_none"):
                log.warning("[HISTORY] mt5 is None for symbol=%s provider=%s", symbol, provider_label)
            return False

        try:
            info = mt5.symbol_info(symbol)
        except Exception as exc:
            info = None
            if self._diag_should_log(symbol, timeframe_key, "symbol_info_exc"):
                log.warning("[HISTORY] symbol_info exception symbol=%s provider=%s exc=%s", symbol, provider_label, exc)

        if info is not None and bool(getattr(info, "visible", False)):
            return True

        select_fn = getattr(mt5, "symbol_select", None)
        if not callable(select_fn):
            if self._diag_should_log(symbol, timeframe_key, "symbol_select_missing"):
                log.warning("[HISTORY] symbol_select unavailable symbol=%s provider=%s", symbol, provider_label)
            return False

        try:
            ok = bool(select_fn(symbol, True))
        except Exception as exc:
            if self._diag_should_log(symbol, timeframe_key, "symbol_select_exc"):
                log.warning("[HISTORY] symbol_select exception symbol=%s provider=%s exc=%s", symbol, provider_label, exc)
            return False

        if not ok and self._diag_should_log(symbol, timeframe_key, "symbol_select_fail"):
            log.warning(
                "[HISTORY] symbol_select failed symbol=%s provider=%s last_error=%s",
                symbol,
                provider_label,
                self._last_error_text(mt5),
            )
        return ok

    def _copy_rates_from_pos(self, mt5: Any, symbol: str, timeframe_value: int, bars: int) -> list[Any]:
        if mt5 is None:
            return []

        copy_pos = getattr(mt5, "copy_rates_from_pos", None)
        if not callable(copy_pos):
            return []

        try:
            rates = copy_pos(symbol, timeframe_value, 0, int(bars))
        except Exception:
            return []

        try:
            return list(rates or [])
        except Exception:
            return []

    def _copy_rates_from_time(self, mt5: Any, symbol: str, timeframe_value: int, bars: int) -> list[Any]:
        if mt5 is None:
            return []

        copy_from = getattr(mt5, "copy_rates_from", None)
        if not callable(copy_from):
            return []

        try:
            rates = copy_from(symbol, timeframe_value, datetime.now(), int(bars))
        except Exception:
            return []

        try:
            return list(rates or [])
        except Exception:
            return []

    def _copy_rates_once(self, symbol: str, timeframe_key: str, bars: int) -> list[Any]:
        best: list[Any] = []
        best_provider = "-"
        attempted: list[str] = []

        for provider_label, mt5 in _iter_mt5_candidates(self.rt):
            if not _has_history_api(mt5):
                continue
            attempted.append(provider_label)

            timeframe_value = self._timeframe_value(mt5, timeframe_key)
            if timeframe_value <= 0:
                if self._diag_should_log(symbol, timeframe_key, f"bad_timeframe:{provider_label}"):
                    log.warning(
                        "[HISTORY] invalid timeframe symbol=%s timeframe=%s provider=%s",
                        symbol,
                        timeframe_key,
                        provider_label,
                    )
                continue

            self._ensure_symbol_selected(mt5, provider_label, symbol, timeframe_key)

            by_pos = self._copy_rates_from_pos(mt5, symbol, timeframe_value, bars)
            if len(by_pos) >= int(bars):
                key = (str(symbol), str(timeframe_key).upper())
                self._last_provider_used[key] = provider_label
                return by_pos

            by_time = self._copy_rates_from_time(mt5, symbol, timeframe_value, bars)
            selected = by_time if len(by_time) > len(by_pos) else by_pos
            if len(selected) > len(best):
                best = selected
                best_provider = provider_label

        if best:
            key = (str(symbol), str(timeframe_key).upper())
            self._last_provider_used[key] = best_provider
        elif self._diag_should_log(symbol, timeframe_key, "copy_rates_empty", every_sec=10.0):
            log.warning(
                "[HISTORY] all providers returned empty symbol=%s timeframe=%s requested=%s tried=%s",
                symbol,
                timeframe_key,
                int(bars),
                attempted or ["-"],
            )
        return best

    def _copy_rates(self, symbol: str, timeframe_key: str, bars: int) -> list[Any]:
        request_bars = max(int(bars), 1)

        # Retry nhiều nhịp để có cơ hội warm history khi chart bị tắt
        attempts = (
            (request_bars, 0.00),
            (max(request_bars * 2, 128), 0.15),
            (max(request_bars * 3, 256), 0.30),
            (max(request_bars * 5, 512), 0.60),
        )

        best: list[Any] = []
        for ask_bars, sleep_sec in attempts:
            if sleep_sec > 0:
                time.sleep(sleep_sec)

            rates = self._copy_rates_once(symbol, timeframe_key, ask_bars)
            if len(rates) > len(best):
                best = rates

            if len(best) >= request_bars:
                break

        if len(best) > request_bars:
            best = best[-request_bars:]

        if self._diag_should_log(symbol, timeframe_key, "copy_rates"):
            key = (str(symbol), str(timeframe_key).upper())
            provider = self._last_provider_used.get(key, "-")
            log.info(
                "[HISTORY] symbol=%s timeframe=%s requested=%s received=%s provider=%s last_error=%s",
                symbol,
                timeframe_key,
                request_bars,
                len(best),
                provider,
                self._last_error_text(),
            )

        return best

    def warm_history(self, symbol: str, timeframe_key: str, bars: int) -> bool:
        rates = self._copy_rates(symbol, timeframe_key, bars)
        ok = len(rates) >= max(1, int(bars))

        if ok:
            self._last_warm_ok[(str(symbol), str(timeframe_key).upper())] = time.monotonic()

        if self._diag_should_log(symbol, timeframe_key, "warm_history", every_sec=10.0):
            key = (str(symbol), str(timeframe_key).upper())
            log.info(
                "[HISTORY][WARM] symbol=%s timeframe=%s need=%s got=%s ok=%s provider=%s",
                symbol,
                timeframe_key,
                int(bars),
                len(rates),
                ok,
                self._last_provider_used.get(key, "-"),
            )

        return ok

    def get_bars(self, symbol: str, timeframe_key: str, bars: int) -> list[PriceBar]:
        cached_rows = self._rates_from_runner_cache(symbol, timeframe_key, bars)
        if cached_rows:
            raw_rates = cached_rows
        else:
            cache_key = (str(symbol), str(timeframe_key).upper())
            last_ok = float(self._last_warm_ok.get(cache_key, 0.0))

            # Nếu chưa warm gần đây thì thử warm lại
            if (time.monotonic() - last_ok) > 20.0:
                self.warm_history(symbol, timeframe_key, bars)

            raw_rates = self._copy_rates(symbol, timeframe_key, bars)

        out: list[PriceBar] = []
        for item in raw_rates:
            if isinstance(item, dict):
                raw_time = item.get("time", 0)
                raw_open = item.get("open", 0.0)
                raw_high = item.get("high", 0.0)
                raw_low = item.get("low", 0.0)
                raw_close = item.get("close", 0.0)
            else:
                try:
                    raw_time = item[0]
                    raw_open = item[1]
                    raw_high = item[2]
                    raw_low = item[3]
                    raw_close = item[4]
                except Exception:
                    raw_time = getattr(item, "time", 0)
                    raw_open = getattr(item, "open", 0.0)
                    raw_high = getattr(item, "high", 0.0)
                    raw_low = getattr(item, "low", 0.0)
                    raw_close = getattr(item, "close", 0.0)

            try:
                bar = PriceBar(
                    time=int(raw_time or 0),
                    open=float(raw_open or 0.0),
                    high=float(raw_high or 0.0),
                    low=float(raw_low or 0.0),
                    close=float(raw_close or 0.0),
                )
            except Exception:
                continue

            if bar.time <= 0:
                continue

            if (
                bar.open <= 0.0
                and bar.high <= 0.0
                and bar.low <= 0.0
                and bar.close <= 0.0
            ):
                continue

            out.append(bar)

        # Khử trùng nến theo time và sort lại
        uniq: dict[int, PriceBar] = {}
        for bar in out:
            uniq[int(bar.time)] = bar

        bars_sorted = [uniq[key] for key in sorted(uniq.keys())]

        if len(bars_sorted) > int(bars):
            bars_sorted = bars_sorted[-int(bars):]

        if self._diag_should_log(symbol, timeframe_key, "get_bars", every_sec=10.0):
            key = (str(symbol), str(timeframe_key).upper())
            log.info(
                "[HISTORY][BARS] symbol=%s timeframe=%s requested=%s valid=%s provider=%s",
                symbol,
                timeframe_key,
                int(bars),
                len(bars_sorted),
                self._last_provider_used.get(key, "-"),
            )

        return bars_sorted


def _meta_from_rt(rt: Any) -> SymbolMeta:
    mt5 = _resolve_mt5(rt)
    info = None
    symbol = _runtime_symbol(rt)

    if mt5 is not None:
        try:
            info = mt5.symbol_info(symbol)
        except Exception:
            info = None

    cfg = getattr(rt, "cfg", None)
    info_obj = info or SimpleNamespace()

    return SymbolMeta(
        symbol=symbol,
        point=float(getattr(cfg, "point", None) or getattr(info_obj, "point", 0.0) or 0.0),
        digits=int(getattr(cfg, "digits", None) or getattr(info_obj, "digits", 0) or 0),
        tick_size=float(getattr(cfg, "trade_tick_size", None) or getattr(info_obj, "trade_tick_size", 0.0) or 0.0),
        tick_value=float(getattr(cfg, "trade_tick_value", None) or getattr(info_obj, "trade_tick_value", 0.0) or 0.0),
        volume_min=float(getattr(cfg, "volume_min", None) or getattr(info_obj, "volume_min", 0.0) or 0.0),
        volume_max=float(getattr(cfg, "volume_max", None) or getattr(info_obj, "volume_max", 0.0) or 0.0),
        volume_step=float(getattr(cfg, "volume_step", None) or getattr(info_obj, "volume_step", 0.0) or 0.0),
    )


def _provider_for(rt: Any) -> Mt5HistoryProvider:
    symbol = _runtime_symbol(rt)
    provider = _HISTORY.get(symbol)
    if provider is None:
        provider = Mt5HistoryProvider(rt)
        _HISTORY[symbol] = provider
    else:
        provider.bind_runtime(rt)
    return provider


def _engine_for(rt: Any) -> EmaCrossDcaEngine:
    symbol = _runtime_symbol(rt)
    engine = _ENGINES.get(symbol)
    if engine is None:
        engine = EmaCrossDcaEngine(symbol=symbol, history=_provider_for(rt))
        _ENGINES[symbol] = engine
    return engine


def on_start(rt: Any) -> None:
    symbol = _runtime_symbol(rt)
    settings = _runtime_settings(rt)
    provider = _provider_for(rt)

    _log_runtime_diagnostics(rt)

    bars_needed = _bars_needed_from_settings(settings)

    log.info(
        "[HISTORY][START] symbol=%s timeframe=%s bars_needed=%s",
        symbol,
        settings.signal_timeframe,
        bars_needed,
    )

    cached = provider._rates_from_runner_cache(
        symbol=symbol,
        timeframe_key=settings.signal_timeframe,
        bars=max(bars_needed * 2, 128),
    )
    if cached:
        log.info(
            "[HISTORY][START] symbol=%s timeframe=%s source=%s got=%s",
            symbol,
            settings.signal_timeframe,
            provider._last_provider_used.get((str(symbol), str(settings.signal_timeframe).upper()), "-"),
            len(cached),
        )
    else:
        provider.warm_history(
            symbol=symbol,
            timeframe_key=settings.signal_timeframe,
            bars=bars_needed,
        )

        provider.warm_history(
            symbol=symbol,
            timeframe_key=settings.signal_timeframe,
            bars=max(bars_needed * 2, 128),
        )

    return None


def on_tick(rt: Any, tick: Any, positions: list[Any]) -> list[Any]:
    # bind runtime mới nhất
    provider = _provider_for(rt)
    settings = _runtime_settings(rt)
    symbol = _runtime_symbol(rt)

    cached = provider._rates_from_runner_cache(
        symbol=symbol,
        timeframe_key=settings.signal_timeframe,
        bars=_bars_needed_from_settings(settings),
    )
    if not cached:
        # Chỉ fallback sang raw_mt5 khi runner cache/fetcher không có dữ liệu.
        provider.warm_history(
            symbol=symbol,
            timeframe_key=settings.signal_timeframe,
            bars=_bars_needed_from_settings(settings),
        )

    engine = _engine_for(rt)
    meta = _meta_from_rt(rt)
    return engine.on_tick(getattr(rt, "cfg", None), meta, tick, list(positions or []))


def on_stop(rt: Any) -> None:
    symbol = _runtime_symbol(rt)
    _ENGINES.pop(symbol, None)
    _HISTORY.pop(symbol, None)
