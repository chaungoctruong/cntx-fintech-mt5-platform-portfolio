from __future__ import annotations

import os
from pathlib import Path


def _coerce_login(login: int | str | None) -> int:
    try:
        value = int(str(login or "").strip())
    except (TypeError, ValueError):
        return 0
    return value if value > 0 else 0


def write_verification_config_ini(
    terminal_path: str,
    *,
    login: int | str | None,
    password: str,
    server: str,
) -> str:
    """Write the short-lived /config file used only by account verification."""
    slot_dir = Path(terminal_path).resolve().parent
    path = slot_dir / "Config" / "config.ini"
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [
        "[Common]",
        f"Login={_coerce_login(login)}",
        f"Password={str(password or '').strip()}",
        f"Server={str(server or '').strip()}",
        "AutoConnect=1",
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
        "Enabled=0",
        "ExpertsEnable=0",
        "AllowLiveTrading=0",
        "AllowDllImport=0",
        "AllowConfirms=0",
    ]
    tmp = path.with_suffix(".tmp")
    tmp.write_text("\r\n".join(lines).rstrip() + "\r\n", encoding="utf-16le")
    os.replace(tmp, path)
    return str(path)
