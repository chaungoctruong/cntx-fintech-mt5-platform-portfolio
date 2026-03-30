from __future__ import annotations

from math import isfinite
from typing import Iterable

from domain.models import Side

from .models import PriceBar, SignalEvent


def _to_float(value: object) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not isfinite(number):
        return None
    return number


def ema(values: Iterable[float], period: int) -> list[float]:
    seq: list[float] = []
    for value in values:
        number = _to_float(value)
        if number is None:
            continue
        seq.append(number)

    if period <= 0:
        raise ValueError("period must be > 0")
    if not seq:
        return []

    alpha = 2.0 / (float(period) + 1.0)
    out = [seq[0]]
    prev = seq[0]

    for value in seq[1:]:
        prev = (alpha * value) + ((1.0 - alpha) * prev)
        out.append(prev)

    return out


def ema_cross_signal(
    bars: list[PriceBar],
    fast_period: int,
    slow_period: int,
    lookback_bars: int = 1,
) -> SignalEvent | None:
    """
    Giữ nguyên contract để engine/runner không bị ảnh hưởng:
    - tên hàm giữ nguyên
    - tham số giữ nguyên
    - kiểu trả về giữ nguyên: SignalEvent | None

    Hành vi:
    1) Ưu tiên bắt EMA cross trong lookback gần nhất.
    2) Nếu không có cross gần đây nhưng EMA hiện tại đã tách rõ:
       - fast > slow -> BUY
       - fast < slow -> SELL
       Như vậy bot không bị đứng ngoài mãi chỉ vì lỡ nhịp cross.
    """

    fast_period = int(fast_period)
    slow_period = int(slow_period)
    lookback_bars = max(1, int(lookback_bars))

    if fast_period <= 0 or slow_period <= 0:
        return None

    valid_bars: list[PriceBar] = []
    prices: list[float] = []

    for bar in list(bars or []):
        close_value = _to_float(getattr(bar, "close", None))
        if close_value is None:
            continue
        valid_bars.append(bar)
        prices.append(close_value)

    # Cần đủ dữ liệu tối thiểu để:
    # - tính EMA
    # - có ít nhất 2 điểm gần nhất để so sánh prev/current
    need = max(fast_period, slow_period) + 2
    if len(prices) < need:
        return None

    fast = ema(prices, fast_period)
    slow = ema(prices, slow_period)
    if len(fast) != len(prices) or len(slow) != len(prices):
        return None

    # 1) Ưu tiên tìm cross trong lookback gần nhất
    start = max(1, len(prices) - lookback_bars)

    for idx in range(len(prices) - 1, start - 1, -1):
        prev_fast = float(fast[idx - 1])
        prev_slow = float(slow[idx - 1])
        curr_fast = float(fast[idx])
        curr_slow = float(slow[idx])

        if prev_fast <= prev_slow and curr_fast > curr_slow:
            return SignalEvent(
                side=Side.BUY,
                bar_time=int(getattr(valid_bars[idx], "time", 0) or 0),
            )

        if prev_fast >= prev_slow and curr_fast < curr_slow:
            return SignalEvent(
                side=Side.SELL,
                bar_time=int(getattr(valid_bars[idx], "time", 0) or 0),
            )

    # 2) Không có cross gần đây -> fallback theo trạng thái EMA hiện tại
    # Điều này sửa đúng vấn đề bot bị "trend_unavailable" dù trend đã rõ
    last_idx = len(prices) - 1
    curr_fast = float(fast[last_idx])
    curr_slow = float(slow[last_idx])
    last_bar_time = int(getattr(valid_bars[last_idx], "time", 0) or 0)

    if curr_fast > curr_slow:
        return SignalEvent(side=Side.BUY, bar_time=last_bar_time)

    if curr_fast < curr_slow:
        return SignalEvent(side=Side.SELL, bar_time=last_bar_time)

    return None