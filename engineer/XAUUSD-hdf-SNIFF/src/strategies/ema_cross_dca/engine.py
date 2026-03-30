from __future__ import annotations

import time
from typing import Any, Protocol

from domain.models import Action, ActionType, Side

from .indicators import ema, ema_cross_signal
from .math_utils import basket_common_tp, cycle_drawdown_percent, normalize_price, normalize_volume
from .models import BasketSnapshot, PriceBar, RuntimeState, SignalDiagnostics, SignalEvent, SymbolMeta
from .position_view import PositionInventory, group_positions, inspect_positions, position_side, position_tp, position_volume
from .settings import BotSettings


class PriceHistoryProvider(Protocol):
    def get_bars(self, symbol: str, timeframe_key: str, bars: int) -> list[PriceBar]: ...


class EmaCrossDcaEngine:
    def __init__(self, symbol: str, history: PriceHistoryProvider) -> None:
        self.symbol = symbol
        self.history = history
        self.state = RuntimeState(symbol=symbol)

    def _bars_for_signal(self, settings: BotSettings) -> list[PriceBar]:
        bars_needed = max(int(settings.ema_slow) + int(settings.entry_signal_bars) + 4, 64)
        return self.history.get_bars(self.symbol, settings.signal_timeframe, bars_needed)

    def _signal_event(self, settings: BotSettings) -> tuple[SignalEvent | None, SignalDiagnostics]:
        bars_requested = max(int(settings.ema_slow) + int(settings.entry_signal_bars) + 4, 64)
        bars = self._bars_for_signal(settings)

        fast_period = int(settings.ema_fast)
        slow_period = int(settings.ema_slow)
        last_bar_time = 0
        last_close = 0.0
        if fast_period <= 0 or slow_period <= 0:
            return None, SignalDiagnostics(
                source="-",
                reason="ema_period_invalid",
                bars_requested=bars_requested,
                bars_valid=0,
                bars_needed=0,
                last_bar_time=0,
                last_close=0.0,
                fast_ema=0.0,
                slow_ema=0.0,
                ema_gap=0.0,
            )

        valid_bars: list[PriceBar] = []
        prices: list[float] = []

        for bar in list(bars or []):
            try:
                close_price = float(getattr(bar, "close", 0.0) or 0.0)
            except Exception:
                continue
            valid_bars.append(bar)
            prices.append(close_price)
            last_close = close_price
            last_bar_time = int(getattr(bar, "time", 0) or 0)

        need = max(fast_period, slow_period) + 2
        if len(prices) < need:
            return None, SignalDiagnostics(
                source="-",
                reason=f"history_shortfall:{len(prices)}/{need}",
                bars_requested=bars_requested,
                bars_valid=len(prices),
                bars_needed=need,
                last_bar_time=last_bar_time,
                last_close=last_close,
                fast_ema=0.0,
                slow_ema=0.0,
                ema_gap=0.0,
            )

        fast = ema(prices, fast_period)
        slow = ema(prices, slow_period)
        if len(fast) != len(prices) or len(slow) != len(prices):
            return None, SignalDiagnostics(
                source="ema",
                reason="ema_length_mismatch",
                bars_requested=bars_requested,
                bars_valid=len(prices),
                bars_needed=need,
                last_bar_time=last_bar_time,
                last_close=last_close,
                fast_ema=0.0,
                slow_ema=0.0,
                ema_gap=0.0,
            )

        last_idx = len(prices) - 1
        curr_fast = float(fast[last_idx])
        curr_slow = float(slow[last_idx])
        ema_gap = curr_fast - curr_slow

        last_bar_time = int(getattr(valid_bars[last_idx], "time", 0) or 0)
        if last_bar_time <= 0:
            last_bar_time = int(time.time())
        last_close = float(getattr(valid_bars[last_idx], "close", 0.0) or 0.0)

        cross_signal = ema_cross_signal(
            valid_bars,
            settings.ema_fast,
            settings.ema_slow,
            settings.entry_signal_bars,
        )
        if cross_signal is not None:
            return cross_signal, SignalDiagnostics(
                source="cross",
                reason=f"ema_cross_{cross_signal.side.value.lower()}",
                bars_requested=bars_requested,
                bars_valid=len(prices),
                bars_needed=need,
                last_bar_time=last_bar_time,
                last_close=last_close,
                fast_ema=curr_fast,
                slow_ema=curr_slow,
                ema_gap=ema_gap,
            )

        eps = 1e-12
        if ema_gap > eps:
            return SignalEvent(side=Side.BUY, bar_time=last_bar_time), SignalDiagnostics(
                source="state",
                reason="ema_state_buy",
                bars_requested=bars_requested,
                bars_valid=len(prices),
                bars_needed=need,
                last_bar_time=last_bar_time,
                last_close=last_close,
                fast_ema=curr_fast,
                slow_ema=curr_slow,
                ema_gap=ema_gap,
            )
        if ema_gap < (-eps):
            return SignalEvent(side=Side.SELL, bar_time=last_bar_time), SignalDiagnostics(
                source="state",
                reason="ema_state_sell",
                bars_requested=bars_requested,
                bars_valid=len(prices),
                bars_needed=need,
                last_bar_time=last_bar_time,
                last_close=last_close,
                fast_ema=curr_fast,
                slow_ema=curr_slow,
                ema_gap=ema_gap,
            )
        return None, SignalDiagnostics(
            source="flat",
            reason="ema_gap_zero",
            bars_requested=bars_requested,
            bars_valid=len(prices),
            bars_needed=need,
            last_bar_time=last_bar_time,
            last_close=last_close,
            fast_ema=curr_fast,
            slow_ema=curr_slow,
            ema_gap=ema_gap,
        )

    def _volume_for_order(self, settings: BotSettings, meta: SymbolMeta, order_number: int) -> float:
        raw_volume = float(settings.entry_lot)
        if str(settings.lot_mode).upper() == "MULTIPLIER" and int(order_number) > 1:
            raw_volume = float(settings.entry_lot) * (float(settings.lot_multiplier) ** float(int(order_number) - 1))
        return normalize_volume(raw_volume, meta)

    def _target_tp_price(self, basket: BasketSnapshot, settings: BotSettings, meta: SymbolMeta) -> float:
        if meta.point <= 0 or basket.total_lot <= 0 or basket.anchor_lot <= 0:
            return 0.0
        return basket_common_tp(
            basket.side,
            basket.wap,
            basket.total_lot,
            basket.anchor_lot,
            settings.tp_points,
            meta.point,
            0,
            meta,
        )

    def _price_hits_target(self, side: Side, bid: float, ask: float, target_price: float) -> bool:
        if target_price <= 0:
            return False
        if side == Side.BUY:
            return float(bid) >= float(target_price)
        return float(ask) <= float(target_price)

    def _next_dca_trigger_price(self, basket: BasketSnapshot, settings: BotSettings, meta: SymbolMeta) -> float:
        step_price = float(settings.step_points) * float(meta.point)
        if step_price <= 0:
            return 0.0
        levels_from_anchor = int(basket.order_count)
        if basket.side == Side.BUY:
            return normalize_price(float(basket.first_entry_price) - (step_price * float(levels_from_anchor)), meta)
        return normalize_price(float(basket.first_entry_price) + (step_price * float(levels_from_anchor)), meta)

    def _dca_ready(
        self,
        basket: BasketSnapshot,
        bid: float,
        ask: float,
        settings: BotSettings,
        meta: SymbolMeta,
        now_mono: float,
    ) -> tuple[bool, float]:
        if basket.order_count >= int(settings.max_orders):
            return False, 0.0
        next_price = self._next_dca_trigger_price(basket, settings, meta)
        if next_price <= 0:
            return False, 0.0
        pending_key = f"dca:{basket.order_count + 1}"
        if self.state.is_pending(pending_key, now_mono):
            return False, next_price
        if basket.side == Side.BUY and float(bid) <= float(next_price):
            return True, next_price
        if basket.side == Side.SELL and float(ask) >= float(next_price):
            return True, next_price
        return False, next_price

    def _close_all_actions(self, basket: BasketSnapshot, reason: str, magic: int) -> list[Action]:
        actions: list[Action] = []
        for p in reversed(basket.positions):
            ticket = int(getattr(p, "ticket", 0) or 0)
            if ticket <= 0:
                continue
            actions.append(
                Action(
                    type=ActionType.CLOSE_POSITION,
                    symbol=self.symbol,
                    ticket=ticket,
                    side=position_side(p),
                    volume=position_volume(p),
                    magic=magic,
                    comment=reason,
                )
            )
        return actions

    def _tp_sync_actions(
        self,
        basket: BasketSnapshot,
        target_tp: float,
        settings: BotSettings,
        meta: SymbolMeta,
        now_mono: float,
    ) -> list[Action]:
        if target_tp <= 0:
            return []
        if (now_mono - float(self.state.last_modify_mono)) < float(settings.cooldown_modify_sec):
            return []

        eps = max(float(meta.tick_size or 0.0), float(meta.point or 0.0) * 2.0, 1e-9)
        actions: list[Action] = []
        for p in basket.positions:
            current_tp = position_tp(p)
            if abs(float(current_tp) - float(target_tp)) <= eps:
                continue
            ticket = int(getattr(p, "ticket", 0) or 0)
            if ticket <= 0:
                continue
            actions.append(
                Action(
                    type=ActionType.MODIFY_SLTP,
                    symbol=self.symbol,
                    ticket=ticket,
                    sl=None,
                    tp=target_tp,
                    magic=settings.bot_magic_dca,
                    comment="SYNC_TP_TOTAL" if basket.order_count >= 2 else "SYNC_TP_L1",
                )
            )

        if actions:
            self.state.last_modify_mono = now_mono
        return actions

    def _signal_label(self, signal: SignalEvent | None) -> str:
        if signal is None:
            return "Khong co tin hieu"
        return "Buy" if signal.side == Side.BUY else "Sell"

    def _signal_diag_text(self, diag: SignalDiagnostics) -> str:
        parts = [
            f"src={diag.source}",
            f"reason={diag.reason}",
            f"bars={diag.bars_valid}/{diag.bars_requested}",
            f"need={diag.bars_needed}",
        ]
        if diag.last_bar_time > 0:
            parts.append(f"last_bar={diag.last_bar_time}")
        if diag.last_close > 0:
            parts.append(f"close={diag.last_close:.3f}")
        if diag.fast_ema != 0.0 or diag.slow_ema != 0.0:
            parts.append(f"ema_fast={diag.fast_ema:.6f}")
            parts.append(f"ema_slow={diag.slow_ema:.6f}")
            parts.append(f"gap={diag.ema_gap:.6f}")
        return " ".join(parts)

    def _position_diag_text(self, inventory: PositionInventory) -> str:
        return (
            f"symbol={inventory.symbol_positions} "
            f"owned={inventory.owned_positions} "
            f"manual0={inventory.manual_magic_zero_positions} "
            f"foreign={inventory.foreign_magic_positions}"
        )

    def _status_action(
        self,
        settings: BotSettings,
        basket: BasketSnapshot | None,
        signal: SignalEvent | None,
        signal_diag: SignalDiagnostics,
        position_inventory: PositionInventory,
        target_tp: float,
        cycle_dd: float,
        next_action: str,
        now_mono: float,
        force: bool = False,
        entry_hint: str = "",
    ) -> Action | None:
        if not settings.log_enabled:
            return None
        if not force and (now_mono - float(self.state.last_status_mono)) < float(settings.status_log_every_sec):
            return None
        self.state.last_status_mono = now_mono

        first_entry = "-"
        dca_count = 0
        total_orders = 0
        wap = "-"
        tp_text = "-"
        if basket is not None:
            first_entry = f"{basket.first_entry_price:.3f}"
            dca_count = int(basket.dca_count)
            total_orders = int(basket.order_count)
            wap = f"{basket.wap:.3f}"
            tp_text = f"{target_tp:.3f}" if target_tp > 0 else "-"

        hint = f" | Ly do / ghi chu: {entry_hint}" if str(entry_hint or "").strip() else ""
        return Action.log(
            f"[BOT][{self.symbol}] "
            f"Tin hieu hien tai: {self._signal_label(signal)} | "
            f"Gia entry lenh dau tien: {first_entry} | "
            f"So lenh DCA hien co: {dca_count} | "
            f"Tong so lenh dang mo: {total_orders} | "
            f"Gia von trung binh hien tai: {wap} | "
            f"Muc gia TP tong hien tai: {tp_text} | "
            f"Muc lo tong hien tai theo %: {cycle_dd:.2f} | "
            f"Hanh dong tiep theo: {next_action} | "
            f"Signal diag: {self._signal_diag_text(signal_diag)} | "
            f"Position diag: {self._position_diag_text(position_inventory)}"
            f"{hint}"
        )

    def on_tick(self, cfg: Any, meta: SymbolMeta, tick: Any, positions: list[Any]) -> list[Action]:
        settings = BotSettings.from_runtime(cfg)
        now_mono = time.monotonic()
        bid = float(getattr(tick, "bid", 0.0) or 0.0)
        ask = float(getattr(tick, "ask", 0.0) or 0.0)
        balance = float(getattr(cfg, "balance", 0.0) or 0.0)

        signal, signal_diag = self._signal_event(settings)
        position_inventory = inspect_positions(
            self.symbol,
            positions,
            settings.bot_magic_dca,
            settings.allow_manual_magic_zero,
        )
        basket = group_positions(
            self.symbol,
            positions,
            settings.bot_magic_dca,
            settings.allow_manual_magic_zero,
        )

        if basket is None:
            actions: list[Action] = []
            next_action = "cho"
            entry_hint = ""

            can_try_entry = (
                signal is not None
                and int(signal.bar_time) > int(self.state.last_consumed_signal_time)
                and not self.state.is_pending("entry", now_mono)
            )

            if can_try_entry:
                entry_side = signal.side
                entry_volume = self._volume_for_order(settings, meta, 1)
                if entry_volume > 0:
                    open_price = ask if entry_side == Side.BUY else bid
                    tp_price = (
                        normalize_price(
                            float(open_price)
                            + (
                                float(settings.tp_points)
                                * float(meta.point)
                                * (1.0 if entry_side == Side.BUY else -1.0)
                            ),
                            meta,
                        )
                        if meta.point > 0
                        else 0.0
                    )

                    self.state.last_consumed_signal_time = int(signal.bar_time)
                    self.state.mark_pending("entry", now_mono, settings.pending_action_ttl_sec)
                    next_action = "vao lenh dau tien"
                    actions.append(
                        Action(
                            type=ActionType.OPEN_MARKET,
                            symbol=self.symbol,
                            side=entry_side,
                            volume=entry_volume,
                            magic=settings.bot_magic_dca,
                            tp=tp_price if tp_price > 0 else None,
                            comment="BOT_DCA|L1",
                        )
                    )
                else:
                    entry_hint = (
                        f"co_tin_hieu_{entry_side.value}_nhung_volume=0_sau_chuan_hoa "
                        f"(ENTRY_LOT={settings.entry_lot} point={meta.point} "
                        f"vol_min={meta.volume_min} vol_step={meta.volume_step})"
                    )
            else:
                if signal is None:
                    entry_hint = signal_diag.reason
                elif self.state.is_pending("entry", now_mono):
                    pending_until = float(self.state.pending_until.get("entry", 0.0) or 0.0)
                    entry_hint = f"dang_cho_het_pending_sau_lenh_entry pending_until={pending_until:.3f}"
                elif int(signal.bar_time) <= int(self.state.last_consumed_signal_time):
                    entry_hint = (
                        "tin_hieu_bar_hien_tai_da_duoc_xu_ly_truoc_do "
                        f"(signal_bar={int(signal.bar_time)} last_consumed={int(self.state.last_consumed_signal_time)})"
                    )

            status_action = self._status_action(
                settings,
                None,
                signal,
                signal_diag,
                position_inventory,
                0.0,
                0.0,
                next_action,
                now_mono,
                force=bool(actions),
                entry_hint=entry_hint,
            )
            if status_action is not None:
                actions.insert(0, status_action)
            return actions

        target_tp = self._target_tp_price(basket, settings, meta)
        cycle_dd = cycle_drawdown_percent(balance, basket.positions)

        if cycle_dd >= float(settings.kill_cycle_dd_percent):
            actions = self._close_all_actions(basket, "KILL_CYCLE_DD", settings.bot_magic_dca)
            status_action = self._status_action(
                settings,
                basket,
                signal,
                signal_diag,
                position_inventory,
                target_tp,
                cycle_dd,
                "cat toan bo",
                now_mono,
                force=True,
            )
            if status_action is not None:
                actions.insert(0, status_action)
            return actions

        if self._price_hits_target(basket.side, bid, ask, target_tp):
            actions = self._close_all_actions(basket, "TP_TOTAL_REACHED", settings.bot_magic_dca)
            status_action = self._status_action(
                settings,
                basket,
                signal,
                signal_diag,
                position_inventory,
                target_tp,
                cycle_dd,
                "dong toan bo TP",
                now_mono,
                force=True,
            )
            if status_action is not None:
                actions.insert(0, status_action)
            return actions

        actions: list[Action] = []
        dca_ready, _ = self._dca_ready(basket, bid, ask, settings, meta, now_mono)
        next_action = "cho"

        if dca_ready:
            next_level = basket.order_count + 1
            pending_key = f"dca:{next_level}"
            self.state.mark_pending(pending_key, now_mono, settings.pending_action_ttl_sec)
            next_action = "vao DCA"
            actions.append(
                Action(
                    type=ActionType.OPEN_MARKET,
                    symbol=self.symbol,
                    side=basket.side,
                    volume=self._volume_for_order(settings, meta, next_level),
                    magic=settings.bot_magic_dca,
                    comment=f"BOT_DCA|L{next_level}",
                )
            )
        else:
            actions.extend(self._tp_sync_actions(basket, target_tp, settings, meta, now_mono))

        status_action = self._status_action(
            settings,
            basket,
            signal,
            signal_diag,
            position_inventory,
            target_tp,
            cycle_dd,
            next_action,
            now_mono,
            force=bool(actions),
        )
        if status_action is not None:
            actions.insert(0, status_action)
        return actions
