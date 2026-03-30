from __future__ import annotations

import os
import time
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

import MetaTrader5 as mt5

from config.settings import load_settings
from infra.mt5_symbols import map_symbol, ensure_symbol_selected


@dataclass(frozen=True)
class AppContext:
    symbol: str
    cfg: Any
    symbol_info: Any
    mt5_cfg: Optional[Any] = None
    mt5_client: Optional[Any] = None


_LOG_FILE = Path(r"D:\mt5_telegram_saas_framework\worker_debug.log")


def _boot_log(msg: str) -> None:
    print(msg, flush=True)
    try:
        _LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
        with _LOG_FILE.open("a", encoding="utf-8") as f:
            f.write(msg + "\n")
    except Exception:
        pass


def _shutdown_safe() -> None:
    try:
        mt5.shutdown()
    except Exception:
        pass


def _env_str(*names: str) -> str:
    for name in names:
        v = (os.getenv(name, "") or "").strip()
        if v:
            return v
    return ""


def _env_int(*names: str) -> int:
    for name in names:
        v = (os.getenv(name, "") or "").strip()
        if not v:
            continue
        try:
            return int(v)
        except Exception:
            continue
    return 0


def _sleep_backoff(attempt: int, base: float = 0.4, factor: float = 1.8, cap: float = 3.0) -> None:
    time.sleep(min(cap, base * (factor**attempt)))


# [CẢI TIẾN 1] Hàm Tự động sinh cấu hình "Thép" ép MT5 phải nghe lời
def _force_mt5_config(path: str, login: int, password: str, server: str) -> str:
    terminal_dir = os.path.dirname(path)
    config_dir = os.path.join(terminal_dir, "config")
    os.makedirs(config_dir, exist_ok=True)
    config_path = os.path.join(config_dir, "config.ini")

    # Kiểm tra nếu thiếu dữ liệu thì không ghi để tránh làm hỏng file cũ
    if not login or not password or not server:
        _boot_log(f"[BOOT] THIEU THONG TIN TK (Login={login}), bo qua ghi de config.ini")
        return config_path

    config_content = f"""[Common]
Login={login}
Password={password}
Server={server}
ProxyEnable=0
CertConfirm=0
NewsEnable=0
SoundEnable=0
WebInstall=0

[Experts]
AllowLiveTrading=1
AllowDllImport=1
Enabled=1

[Charts]
MaxBars=3000
"""
    try:
        # BẮT BUỘC: utf-16 và có BOM để MT5 nhận diện được
        with open(config_path, "w", encoding="utf-16") as f:
            f.write(config_content)
        _boot_log(f"[BOOT] Da ghi config.ini cho TK {login} thanh cong!")
    except Exception as e:
        _boot_log(f"[BOOT] Loi ghi file: {e}")
    return config_path


def _init_and_login_with_retry(*, path: str, login: int, password: str, server: str, tries: int = 4) -> None:
    last_err: Any = None

    # Luôn đè config chuẩn trước khi làm bất cứ việc gì
    config_path = _force_mt5_config(path, login, password, server)
    _boot_log(f"[BOOT] Da ep config tai {config_path}")

    for attempt in range(max(1, tries)):
        try:
            _boot_log(f"[BOOT] attempt={attempt+1}/{tries} path={path!r} login={login} server={server!r}")

            try:
                mt5.shutdown()
                _boot_log("[BOOT] shutdown before re-init ok")
            except Exception as e:
                _boot_log(f"[BOOT] shutdown before re-init skip: {e}")

            # [CẢI TIẾN 2] Ép khởi động ngầm (Pre-boot) vượt rào Session 0
            try:
                _boot_log("[BOOT] Dung subprocess ep MT5 khoi dong ngam...")
                creationflags = (
                    subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
                    if os.name == "nt"
                    else 0
                )
                subprocess.Popen(
                    [path, "/portable", f"/config:{config_path}", "/nobanner"],
                    cwd=os.path.dirname(path),
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    creationflags=creationflags,
                )
                time.sleep(4) # Tăng lên 4 giây cho an toàn tuyệt đối khi nạp config
            except Exception as e:
                _boot_log(f"[BOOT] Subprocess pre-boot failed: {e}")

            ok = False
            try:
                # [CẢI TIẾN 3] Thêm cờ portable=True để kết nối thẳng vào bản MT5 vừa Popen
                ok = bool(
                    mt5.initialize(
                        path=path,
                        portable=True,
                        login=login,
                        password=password,
                        server=server,
                        timeout=15000,
                    )
                )
            except TypeError:
                # Dành cho các thư viện MetaTrader5 bản cũ không hỗ trợ tham số portable
                ok = bool(
                    mt5.initialize(
                        path=path,
                        login=login,
                        password=password,
                        server=server,
                    )
                )

            _boot_log(f"[BOOT] initialize returned={ok} last_error={mt5.last_error()}")

            if not ok:
                last_err = mt5.last_error()
                _sleep_backoff(attempt)
                continue

            ti = mt5.terminal_info()
            _boot_log(f"[BOOT] terminal_info={ti}")

            acc = mt5.account_info()
            _boot_log(f"[BOOT] account_info={acc}")

            if acc is None:
                last_err = mt5.last_error()
                _sleep_backoff(attempt)
                continue

            acc_login = getattr(acc, "login", None)
            acc_server = str(getattr(acc, "server", "") or "").strip()

            _boot_log(f"[BOOT] acc_login={acc_login} acc_server={acc_server!r}")

            if int(acc_login or 0) != int(login):
                last_err = f"login_mismatch:{acc_login}"
                _sleep_backoff(attempt)
                continue

            if server and acc_server and acc_server.lower() != server.lower():
                last_err = f"server_mismatch:{acc_server}"
                _sleep_backoff(attempt)
                continue

            _boot_log("[BOOT] init/login success")
            return

        except Exception as e:
            last_err = str(e)
            _boot_log(f"[BOOT] exception={e}")
            _sleep_backoff(attempt)

    raise RuntimeError(f"MT5 initialize/login failed after retries: {last_err}")


def bootstrap() -> AppContext:
    _boot_log("[BOOT] === BOOTSTRAP STARTED ===")

    mt5_cfg, bot_cfg = load_settings("bot_framework.env")

    # runtime env từ worker phải thắng hoàn toàn file env
    runtime_path = _env_str("MT5_PATH")
    runtime_login = _env_int("MT5_LOGIN", "MT5_ACCOUNT")
    runtime_password = _env_str("MT5_PASSWORD")
    runtime_server = _env_str("MT5_SERVER")

    final_path = runtime_path or str(getattr(mt5_cfg, "path", "") or "").strip()
    final_login = runtime_login or int(getattr(mt5_cfg, "login", 0) or 0)
    final_password = runtime_password or str(getattr(mt5_cfg, "password", "") or "").strip()
    final_server = runtime_server or str(getattr(mt5_cfg, "server", "") or "").strip()

    object.__setattr__(mt5_cfg, "path", final_path)
    object.__setattr__(mt5_cfg, "login", final_login)
    object.__setattr__(mt5_cfg, "password", final_password)
    object.__setattr__(mt5_cfg, "server", final_server)

    _boot_log(
        f"[BOOT] mt5 runtime cfg | "
        f"path={final_path!r} login={final_login} "
        f"server={final_server!r} "
        f"src_path={'env' if runtime_path else 'file'} "
        f"src_login={'env' if runtime_login else 'file'} "
        f"src_password={'env' if runtime_password else 'file'} "
        f"src_server={'env' if runtime_server else 'file'}"
    )

    if not final_path:
        raise RuntimeError("MT5 path missing after runtime/file merge")
    if not final_login:
        raise RuntimeError("MT5 login missing after runtime/file merge")
    if not final_password:
        raise RuntimeError("MT5 password missing after runtime/file merge")
    if not final_server:
        raise RuntimeError("MT5 server missing after runtime/file merge")

    _boot_log("[BOOT] init/login with retry...")
    _init_and_login_with_retry(
        path=final_path,
        login=final_login,
        password=final_password,
        server=final_server,
        tries=4,
    )

    acc = mt5.account_info()
    if acc is None:
        raise RuntimeError(f"MT5 account_info failed after init/login: {mt5.last_error()}")

    ti = mt5.terminal_info()
    if ti is not None:
        _boot_log(
            f"[TERM] trade_allowed={getattr(ti, 'trade_allowed', None)} "
            f"tradeapi_disabled={getattr(ti, 'tradeapi_disabled', None)} "
            f"connected={getattr(ti, 'connected', None)}"
        )

    _boot_log(
        f"[BOOT] connected | "
        f"login={getattr(acc, 'login', None)} "
        f"server={getattr(acc, 'server', None)} "
        f"balance={getattr(acc, 'balance', None)}"
    )

    mapped = map_symbol(bot_cfg.symbol_base)
    if mapped != bot_cfg.symbol_base:
        _boot_log(f"[BOOT] symbol mapped: {bot_cfg.symbol_base} -> {mapped}")

    if not ensure_symbol_selected(mapped):
        raise RuntimeError(f"symbol_select failed: {mapped} | {mt5.last_error()}")

    info = mt5.symbol_info(mapped)
    if info is None:
        raise RuntimeError(f"Symbol not found after map: {mapped}")

    point = float(getattr(info, "point", 0.0) or 0.0)
    tick_size = float(getattr(info, "trade_tick_size", 0.0) or 0.0)
    tick_value = float(getattr(info, "trade_tick_value", 0.0) or 0.0)

    object.__setattr__(bot_cfg, "point", point)
    object.__setattr__(bot_cfg, "digits", int(getattr(info, "digits", 0) or 0))
    object.__setattr__(bot_cfg, "trade_tick_size", tick_size)
    try:
        object.__setattr__(bot_cfg, "trade_tick_value", tick_value)
    except Exception:
        pass
    object.__setattr__(bot_cfg, "trade_stops_level", int(getattr(info, "trade_stops_level", 0) or 0))
    object.__setattr__(bot_cfg, "trade_freeze_level", int(getattr(info, "trade_freeze_level", 0) or 0))

    step_price = float(getattr(bot_cfg, "step_points", 0) or 0) * point
    tp_price = float(getattr(bot_cfg, "tp_points", 0) or 0) * point
    _boot_log(
        f"[BOOT] digits={bot_cfg.digits} point={bot_cfg.point} tick_size={bot_cfg.trade_tick_size} "
        f"tick_value={tick_value} STEP_PRICE={step_price} TP_PRICE={tp_price}"
    )

    _boot_log(
        f"[BOOT] symbol info | digits={getattr(info, 'digits', None)} point={getattr(info, 'point', None)} "
        f"tick_size={getattr(info, 'trade_tick_size', None)} tick_value={getattr(info, 'trade_tick_value', None)} "
        f"stops={getattr(info, 'trade_stops_level', None)} freeze={getattr(info, 'trade_freeze_level', None)}"
    )
    _boot_log("[BOOT] ready")

    return AppContext(symbol=mapped, cfg=bot_cfg, symbol_info=info, mt5_cfg=mt5_cfg, mt5_client=None)