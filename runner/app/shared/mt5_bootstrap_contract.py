from __future__ import annotations

from typing import Any

from runner.app.shared.execution_artifacts import clear_slot_execution_artifacts
from runner.app.shared.verification_config_ini import write_verification_config_ini
from runner.app.worker._mt5_warm_hot_swap_helpers import mt5_login_with_timeout, verify_login_session
from runner.app.worker.bot_runner._deps import prepare_files
from runner.app.worker.bot_runner.mt5_core import (
    _spawn_mt5_subprocess as _core_spawn_mt5_subprocess,
    _safe_mt5_init_with_retry as initialize_mt5_with_retry,
    _spawn_mt5_subprocess as spawn_mt5_subprocess,
    _terminal_running as terminal_running,
    _wait_for_broker_connection as wait_for_broker_connection,
)
from runner.app.worker.mt5_surgeon import (
    kill_existing_terminal,
    prepare_terminal_log_verification_slot,
    sanitize_slot_for_verification,
    sanitize_slot_for_warm_prewarm,
    write_common_login_ini,
)

__all__ = [
    "clear_slot_execution_artifacts",
    "initialize_mt5_with_retry",
    "kill_existing_terminal",
    "login_with_timeout",
    "mt5_login_with_timeout",
    "prepare_files",
    "prepare_terminal_log_verification_slot",
    "sanitize_slot_for_verification",
    "sanitize_slot_for_warm_prewarm",
    "spawn_mt5_subprocess",
    "terminal_running",
    "verify_login_session",
    "wait_for_broker_connection",
    "write_common_login_ini",
]


def login_with_timeout(
    mt5_module: Any,
    login: int,
    password: str,
    server: str,
    timeout_sec: float,
    log,
    slot_id: str,
    profile_id: str,
) -> tuple[bool, str]:
    return mt5_login_with_timeout(mt5_module, login, password, server, timeout_sec, log, slot_id, profile_id)


def _write_utf16_lines(path, lines: list[str]) -> str:
    from pathlib import Path
    import os

    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(target.suffix + ".tmp")
    tmp.write_text("\r\n".join(lines).rstrip() + "\r\n", encoding="utf-16le")
    os.replace(tmp, target)
    return str(target)


def write_common_login_ini(
    terminal_path: str,
    *,
    login: int | str | None,
    password: str,
    server: str,
    autoconnect: bool = True,
    experts_enabled: bool = False,
) -> list[str]:
    """Write the minimal MT5 common.ini login profile used by verification."""
    from pathlib import Path

    slot_dir = Path(terminal_path).resolve().parent
    login_value = int(login) if str(login or "").strip() else 0
    lines = [
        "[Common]",
        f"Login={login_value}",
        f"Password={str(password or '').strip()}",
        f"Server={str(server or '').strip()}",
        f"AutoConnect={1 if autoconnect else 0}",
        "ProxyEnable=0",
        "ProxyType=0",
        "CertInstall=1",
        "CertConfirm=0",
        "NewsEnable=0",
        "SoundEnable=0",
        "NotificationsEnable=0",
        "EnableOpenCL=0",
        "Services=0",
        "Campaign=",
        "Source=",
        "",
        "[Experts]",
        f"Enabled={1 if experts_enabled else 0}",
        f"ExpertsEnable={1 if experts_enabled else 0}",
        f"AllowLiveTrading={1 if experts_enabled else 0}",
        f"AllowDllImport={1 if experts_enabled else 0}",
        "AllowConfirms=0",
    ]

    written: list[str] = []
    for folder in ("config", "Config"):
        written.append(_write_utf16_lines(slot_dir / folder / "common.ini", lines))
    return written


def prepare_terminal_log_verification_slot(
    terminal_path: str,
    *,
    login: int | str | None,
    password: str,
    server: str,
    templates_root: str,
) -> None:
    """Prepare a slot for the terminal-log verification path."""
    from pathlib import Path
    import shutil

    slot_dir = Path(terminal_path).resolve().parent
    template_dir = Path(templates_root).resolve() if templates_root else Path()
    if not slot_dir.is_dir():
        return
    if template_dir.is_dir():
        template_terminal = template_dir / "terminal64.exe"
        slot_terminal = slot_dir / "terminal64.exe"
        if template_terminal.is_file() and not slot_terminal.is_file():
            shutil.copy2(template_terminal, slot_terminal)
        template_config = template_dir / "config"
        slot_config = slot_dir / "config"
        if template_config.is_dir() and not slot_config.is_dir():
            shutil.copytree(template_config, slot_config, dirs_exist_ok=True)
    sanitize_slot_for_verification(terminal_path, server=server, templates_root=templates_root)
    write_verification_config_ini(terminal_path, login=login, password=password, server=server)
    write_common_login_ini(
        terminal_path,
        login=login,
        password=password,
        server=server,
        autoconnect=True,
        experts_enabled=False,
    )


def spawn_mt5_subprocess(
    terminal_path: str,
    slot_dir: str,
    config_path: str,
    log,
    **kwargs: Any,
) -> bool:
    """Compatibility wrapper for verification callers that pass login kwargs."""
    return _core_spawn_mt5_subprocess(
        terminal_path,
        slot_dir,
        config_path,
        log,
        login=kwargs.get("login"),
        password=str(kwargs.get("password") or ""),
        server=str(kwargs.get("server") or ""),
    )
