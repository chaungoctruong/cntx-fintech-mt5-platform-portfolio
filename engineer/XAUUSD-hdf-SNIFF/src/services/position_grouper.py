from __future__ import annotations

from dataclasses import dataclass
from typing import Any, List, Optional

from domain.models import Side


@dataclass(frozen=True)
class GroupResult:
    symbol: str
    anchor: Optional[Any]
    basket_side: Optional[Side]
    basket: List[Any]
    hedge1: Optional[Any]
    hedge2: Optional[Any]
    orphans: List[Any]


def _side_of(p: Any) -> Side:
    try:
        t = int(getattr(p, "type", 0) or 0)
        return Side.BUY if t == 0 else Side.SELL
    except Exception:
        return Side.BUY


def _comment(p: Any) -> str:
    return str(getattr(p, "comment", "") or "")


def _is_anchor_comment(cmt: str) -> bool:
    c = str(cmt or "").strip().upper()
    if not c:
        return False
    if "BOTL1" in c or "BOT_L1" in c:
        return True
    if "BOT_DCA|L1" in c or "BOT_DCA_L1" in c:
        return True
    if c.startswith("L1") or "|L1" in c or "_L1" in c:
        return True
    return False


def _key(p: Any):
    t = int(getattr(p, "time", 0) or 0)
    ticket = int(getattr(p, "ticket", 0) or 0)
    return (t, ticket)


def _hedge_magic_from_cfg(cfg: Optional[Any]) -> Optional[int]:
    if cfg is None:
        return None
    for k in ("BOT_MAGIC_HEDGE", "bot_magic_hedge", "magic_hedge"):
        try:
            v = getattr(cfg, k)
            if v is not None:
                iv = int(v)
                if iv != 0:
                    return iv
        except Exception:
            pass
    return None


def _dca_magic_from_cfg(cfg: Optional[Any]) -> Optional[int]:
    if cfg is None:
        return None
    for k in ("BOT_MAGIC_DCA", "bot_magic_dca", "magic_dca"):
        try:
            v = getattr(cfg, k)
            if v is not None:
                iv = int(v)
                if iv != 0:
                    return iv
        except Exception:
            pass
    return None


def _is_hedge(p: Any, hedge_magic: Optional[int]) -> bool:
    if hedge_magic is not None:
        try:
            if int(getattr(p, "magic", 0) or 0) == hedge_magic:
                return True
        except Exception:
            pass

    c = _comment(p).strip().upper()
    if "HEDGE" in c:
        return True
    if c.startswith("HDG") or c.startswith("H1") or c.startswith("H2"):
        return True
    if "HEDGE1" in c or "HEDGE2" in c:
        return True
    return False


def _is_bot_position(p: Any, dca_magic: Optional[int], hedge_magic: Optional[int]) -> bool:
    try:
        mg = int(getattr(p, "magic", 0) or 0)
    except Exception:
        mg = 0

    if dca_magic is not None and mg == dca_magic:
        return True
    if hedge_magic is not None and mg == hedge_magic:
        return True

    c = _comment(p).strip().upper()
    if c.startswith("BOT") or "BOT_" in c or "BOT " in c:
        return True

    return False


def group_positions(symbol: str, positions: List[Any], cfg: Optional[Any] = None) -> GroupResult:
    hedge_magic = _hedge_magic_from_cfg(cfg)
    dca_magic = _dca_magic_from_cfg(cfg)

    pos = list(positions or [])
    pos.sort(key=_key)

    bot_pos = [p for p in pos if _is_bot_position(p, dca_magic=dca_magic, hedge_magic=hedge_magic)]
    non_hedge = [p for p in bot_pos if not _is_hedge(p, hedge_magic)]

    anchor_candidates = [p for p in non_hedge if _is_anchor_comment(_comment(p))]
    anchor = anchor_candidates[0] if anchor_candidates else (non_hedge[0] if non_hedge else None)
    if anchor is None:
        return GroupResult(symbol=symbol, anchor=None, basket_side=None, basket=[], hedge1=None, hedge2=None, orphans=pos)

    basket_side = _side_of(anchor)
    anchor_time = int(getattr(anchor, "time", 0) or 0)
    basket = [p for p in non_hedge if _side_of(p) == basket_side and int(getattr(p, "time", 0) or 0) >= anchor_time]
    if anchor not in basket:
        basket = [anchor] + basket
    basket.sort(key=_key)

    hedges = [p for p in bot_pos if p not in basket]
    hedges.sort(key=_key)

    h1 = None
    h2 = None
    for p in hedges:
        c = _comment(p).upper()
        if h1 is None and ("HEDGE1" in c or c.startswith("H1")):
            h1 = p
        elif h2 is None and ("HEDGE2" in c or c.startswith("H2")):
            h2 = p

    if h1 is None and hedges:
        h1 = hedges[0]
    if h2 is None and len(hedges) >= 2:
        h2 = hedges[1]

    bot_orphans = [p for p in bot_pos if p not in basket and p not in hedges]
    non_bot_orphans = [p for p in pos if not _is_bot_position(p, dca_magic=dca_magic, hedge_magic=hedge_magic)]
    orphans = bot_orphans + non_bot_orphans

    return GroupResult(
        symbol=symbol,
        anchor=anchor,
        basket_side=basket_side,
        basket=basket,
        hedge1=h1,
        hedge2=h2,
        orphans=orphans,
    )