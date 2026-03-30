from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any, List

import MetaTrader5 as mt5


@dataclass(frozen=True)
class MT5Conn:
    login: int
    password: str
    server: str
    path: str
    data_path: str = ""


class MT5Client:
    def __init__(self, conn: MT5Conn):
        self.conn = conn
        self._connected = False

    def connect(self) -> bool:
        try:
            mt5.shutdown()
        except Exception:
            pass

        if not mt5.initialize(path=self.conn.path):
            self._connected = False
            return False

        ok = mt5.login(self.conn.login, password=self.conn.password, server=self.conn.server)
        self._connected = bool(ok)
        return self._connected

    def shutdown(self) -> None:
        try:
            mt5.shutdown()
        except Exception:
            pass
        self._connected = False

    def is_connected(self) -> bool:
        ti = mt5.terminal_info()
        if ti is None:
            return False
        return bool(getattr(ti, "connected", False))

    def ensure_connected(self, retry: int = 3, sleep_sec: float = 1.0) -> bool:
        if self._connected and self.is_connected():
            return True

        self._connected = False
        for _ in range(max(1, int(retry))):
            if self.connect() and self.is_connected():
                return True
            time.sleep(float(sleep_sec))
        return False

    def positions(self, symbol: str) -> List[Any]:
        return list(mt5.positions_get(symbol=symbol) or [])

    def positions_get(self, *args, **kwargs):
        return mt5.positions_get(*args, **kwargs)

    def tick(self, symbol: str) -> Any:
        return mt5.symbol_info_tick(symbol)

    def symbol_info_tick(self, symbol: str) -> Any:
        return mt5.symbol_info_tick(symbol)

    def symbol_info(self, symbol: str) -> Any:
        return mt5.symbol_info(symbol)

    def symbol_select(self, symbol: str, enable: bool = True) -> bool:
        return bool(mt5.symbol_select(symbol, enable))

    def copy_rates_from_pos(self, symbol: str, timeframe: int, start_pos: int, count: int):
        return mt5.copy_rates_from_pos(symbol, timeframe, start_pos, count)

    def copy_rates_from(self, symbol: str, timeframe: int, date_from, count: int):
        return mt5.copy_rates_from(symbol, timeframe, date_from, count)

    def account_info(self):
        return mt5.account_info()

    def chart_open(self, symbol: str, timeframe: int):
        chart_open_fn = getattr(mt5, "chart_open", None)
        if not callable(chart_open_fn):
            return None
        return chart_open_fn(symbol, timeframe)

    def order_send(self, request: dict):
        return mt5.order_send(request)

    def last_error(self):
        return mt5.last_error()

    def __getattr__(self, name: str):
        attr = getattr(mt5, name, None)
        if attr is None:
            raise AttributeError(f"{self.__class__.__name__} has no attribute {name}")
        return attr