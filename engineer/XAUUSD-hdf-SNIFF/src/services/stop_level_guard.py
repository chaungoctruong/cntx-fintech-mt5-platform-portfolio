# src/services/stop_level_guard.py
from __future__ import annotations

from typing import Any, Optional, Tuple

from domain.models import Side


def guard_modify_sltp(
    symbol: str,
    sl: Optional[float],
    tp: Optional[float],
    bid: float,
    ask: float,
    cfg: Any = None,
    enabled: Optional[bool] = None,
    side: Optional[Any] = None,
) -> Tuple[bool, str]:
    """
    Guard modify SL/TP theo broker stops_level & freeze_level.

    Nguyên tắc:
    - "Min distance" thực tế = max(stops_level, freeze_level) * point
      (vì đặt gần hơn cái nào cũng có thể bị reject/blocked).
    - Check theo hướng BUY/SELL (không dùng abs), tránh false-positive.

    BUY:
      TP > ask + dist
      SL < bid - dist

    SELL:
      TP < bid - dist
      SL > ask + dist
    """
    if enabled is None and cfg is not None:
        enabled = bool(getattr(cfg, "use_stop_level_guard", True))
    if enabled is False:
        return True, "guard disabled"

    bid = float(bid)
    ask = float(ask)
    if bid <= 0 or ask <= 0:
        return False, f"bad tick bid={bid} ask={ask}"
    if cfg is None:
        return False, "missing cfg"

    point = float(getattr(cfg, "point", 0.0) or 0.0)
    if point <= 0:
        return False, "missing cfg.point"

    stops_level = int(getattr(cfg, "trade_stops_level", 0) or 0)
    freeze_level = int(getattr(cfg, "trade_freeze_level", 0) or 0)

    # distance an toàn: lấy cái lớn hơn
    lvl = int(max(stops_level, freeze_level, 0))
    dist = float(lvl) * float(point)

    # Normalize side
    side_norm: Optional[Side] = None
    try:
        if isinstance(side, Side):
            side_norm = side
        elif side is not None:
            # Side enum của bạn: BUY/SELL, hoặc mt5 type 0/1
            side_norm = Side.BUY if int(side) == int(Side.BUY) else Side.SELL
    except Exception:
        side_norm = None

    # Helpers check theo hướng (không abs)
    def _tp_ok_buy(tpv: float) -> bool:
        return dist <= 0 or tpv > (ask + dist)

    def _tp_ok_sell(tpv: float) -> bool:
        return dist <= 0 or tpv < (bid - dist)

    def _sl_ok_buy(slv: float) -> bool:
        return dist <= 0 or slv < (bid - dist)

    def _sl_ok_sell(slv: float) -> bool:
        return dist <= 0 or slv > (ask + dist)

    # ===== TP =====
    if tp is not None and float(tp) > 0:
        tpv = float(tp)

        if side_norm == Side.BUY:
            if not _tp_ok_buy(tpv):
                return False, (
                    f"TP too close BUY: tp={tpv} ask={ask} "
                    f"dist={dist} (lvl=max(stops={stops_level},freeze={freeze_level}))"
                )

        elif side_norm == Side.SELL:
            if not _tp_ok_sell(tpv):
                return False, (
                    f"TP too close SELL: tp={tpv} bid={bid} "
                    f"dist={dist} (lvl=max(stops={stops_level},freeze={freeze_level}))"
                )

        else:
            # side unknown -> guard kiểu conservative: TP phải cách xa cả bid & ask
            if dist > 0 and (abs(tpv - ask) <= dist or abs(tpv - bid) <= dist):
                return False, (
                    f"TP too close (unknown side): tp={tpv} bid={bid} ask={ask} "
                    f"dist={dist} (lvl=max(stops={stops_level},freeze={freeze_level}))"
                )

    # ===== SL =====
    if sl is not None and float(sl) > 0:
        slv = float(sl)

        if side_norm == Side.BUY:
            if not _sl_ok_buy(slv):
                return False, (
                    f"SL too close BUY: sl={slv} bid={bid} "
                    f"dist={dist} (lvl=max(stops={stops_level},freeze={freeze_level}))"
                )

        elif side_norm == Side.SELL:
            if not _sl_ok_sell(slv):
                return False, (
                    f"SL too close SELL: sl={slv} ask={ask} "
                    f"dist={dist} (lvl=max(stops={stops_level},freeze={freeze_level}))"
                )

        else:
            # side unknown -> conservative
            if dist > 0 and (abs(slv - ask) <= dist or abs(slv - bid) <= dist):
                return False, (
                    f"SL too close (unknown side): sl={slv} bid={bid} ask={ask} "
                    f"dist={dist} (lvl=max(stops={stops_level},freeze={freeze_level}))"
                )

    return True, "ok"
