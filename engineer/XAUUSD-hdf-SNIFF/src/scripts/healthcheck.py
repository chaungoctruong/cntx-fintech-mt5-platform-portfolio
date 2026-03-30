# src/scripts/healthcheck.py
from __future__ import annotations

import time
import MetaTrader5 as mt5

from config.settings import load_settings
from infra.mt5_symbols import map_symbol, ensure_symbol_selected


def _shutdown_safe():
    try:
        mt5.shutdown()
    except Exception:
        pass


def main():
    mt5_cfg, bot_cfg = load_settings("bot_framework.env")

    print("[HC] init MT5...")
    _shutdown_safe()

    if not mt5.initialize(path=mt5_cfg.path):
        print(f"[HC][ERR] initialize failed: {mt5.last_error()}")
        return

    if not mt5.login(mt5_cfg.login, password=mt5_cfg.password, server=mt5_cfg.server):
        print(f"[HC][ERR] login failed: {mt5.last_error()}")
        _shutdown_safe()
        return

    ti = mt5.terminal_info()
    if ti is not None:
        print(
            f"[HC] terminal trade_allowed={getattr(ti,'trade_allowed',None)} "
            f"tradeapi_disabled={getattr(ti,'tradeapi_disabled',None)} "
            f"connected={getattr(ti,'connected',None)}"
        )

    symbol = map_symbol(bot_cfg.symbol_base)
    ok = ensure_symbol_selected(symbol)
    print(f"[HC] symbol mapped: {bot_cfg.symbol_base} -> {symbol} | selected={ok}")

    info = mt5.symbol_info(symbol)
    if info is None:
        print("[HC][ERR] symbol_info None")
        _shutdown_safe()
        return

    print(
        f"[HC] digits={info.digits} point={info.point} "
        f"tick_size={getattr(info,'trade_tick_size',None)} "
        f"stops={getattr(info,'trade_stops_level',None)} freeze={getattr(info,'trade_freeze_level',None)}"
    )

    t = mt5.symbol_info_tick(symbol)
    if t is None:
        print(f"[HC][ERR] tick None: {mt5.last_error()}")
    else:
        print(f"[HC] tick bid={getattr(t,'bid',None)} ask={getattr(t,'ask',None)}")

    pos = mt5.positions_get(symbol=symbol) or []
    manual_cnt = sum(1 for p in pos if int(getattr(p, "magic", 0)) == 0)
    print(f"[HC] positions={len(pos)} manual_magic0={manual_cnt}")

    print("[HC] watch 10s... (bạn bấm lệnh tay trên điện thoại để thấy positions tăng)")
    end = time.time() + 10
    last_n = len(pos)
    last_tickets = {int(getattr(p, "ticket", 0)) for p in pos}

    while time.time() < end:
        pos2 = mt5.positions_get(symbol=symbol) or []
        n2 = len(pos2)
        tickets2 = {int(getattr(p, "ticket", 0)) for p in pos2}

        if n2 != last_n or tickets2 != last_tickets:
            manual_cnt2 = sum(1 for p in pos2 if int(getattr(p, "magic", 0)) == 0)
            new_tickets = sorted(list(tickets2 - last_tickets))
            if new_tickets:
                print(f"[HC] NEW tickets={new_tickets}")
            print(f"[HC] positions={n2} manual_magic0={manual_cnt2}")
            last_n = n2
            last_tickets = tickets2

        time.sleep(0.25)

    _shutdown_safe()
    print("[HC] done")

if __name__ == "__main__":
    main()
