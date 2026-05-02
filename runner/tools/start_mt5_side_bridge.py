from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import time
from pathlib import Path

_repo_root = Path(__file__).resolve().parents[2]
if str(_repo_root) not in sys.path:
    sys.path.insert(0, str(_repo_root))

from runner.app.worker.mt5_surgeon import set_experts_enabled_for_runtime
from runner.mt5_side_bridge import MT5SideBridgeClient


def _mask_login(login: str) -> str:
    text = str(login or "").strip()
    if len(text) <= 4:
        return "***"
    return text[:2] + "***" + text[-2:]


def _read_utf16(path: Path) -> str:
    if not path.is_file():
        return ""
    try:
        return path.read_bytes().decode("utf-16le", errors="ignore")
    except Exception:
        return path.read_text(encoding="utf-8", errors="ignore")


def _patch_active_startup_config(slot_dir: Path, *, symbol: str, period: str) -> Path:
    config_dir = slot_dir / "config"
    config_dir.mkdir(parents=True, exist_ok=True)
    config_path = config_dir / "config.ini"
    text = _read_utf16(config_path)
    if not text.strip():
        text = "[Common]\r\n\r\n[Charts]\r\nMaxBars=500\r\n"

    backup_dir = slot_dir / "MQL5" / "Files" / "CNTxBridge" / "config_backups"
    if config_path.is_file():
        backup_dir.mkdir(parents=True, exist_ok=True)
        shutil.copy2(config_path, backup_dir / f"config.ini.{int(time.time())}.bak")

    if "[Experts]" not in text:
        text = text.rstrip() + "\r\n\r\n[Experts]\r\n"
    # The bridge is a thin read-only adapter in MVP mode. Account/Profile=0
    # prevents MT5 from removing the EA during login/profile transitions.
    import re

    text = re.sub(
        r"(?is)\[Experts\][^\[]*",
        (
            "[Experts]\r\n"
            "Enabled=1\r\n"
            "AllowLiveTrading=1\r\n"
            "AllowDllImport=1\r\n"
            "AllowConfirms=0\r\n"
            "ExpertsEnable=1\r\n"
            "Account=0\r\n"
            "Profile=0\r\n\r\n"
        ),
        text,
    )
    text = re.sub(r"(?is)\r?\n?\[StartUp\][^\[]*", "\r\n", text).rstrip()
    text += (
        "\r\n\r\n[StartUp]\r\n"
        "Expert=CNTxLabs\\CNTxMT5Bridge\r\n"
        f"Symbol={symbol}\r\n"
        f"Period={period}\r\n"
        "ShutdownTerminal=0\r\n"
    )
    config_path.write_text(text, encoding="utf-16le", newline="")
    mirror_dir = slot_dir / "Config"
    if mirror_dir.exists():
        shutil.copy2(config_path, mirror_dir / "config.ini")
    return config_path


def start_bridge(
    *,
    slot_dir: str | Path,
    symbol: str,
    period: str,
    expected_login: str = "",
    expected_server: str = "",
    timeout_sec: float = 20.0,
) -> dict[str, object]:
    slot = Path(slot_dir).resolve()
    terminal = slot / "terminal64.exe"
    bridge_ex5 = slot / "MQL5" / "Experts" / "CNTxLabs" / "CNTxMT5Bridge.ex5"
    if not terminal.is_file():
        raise FileNotFoundError(f"terminal_missing:{terminal}")
    if not bridge_ex5.is_file():
        raise FileNotFoundError(f"bridge_ex5_missing:{bridge_ex5}")

    set_experts_enabled_for_runtime(str(terminal))
    startup_config = _patch_active_startup_config(slot, symbol=symbol, period=period)
    command = [str(terminal), "/portable", "/config:config\\config.ini", "/nobanner"]
    startupinfo = None
    if sys.platform == "win32":
        startupinfo = subprocess.STARTUPINFO()
        startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        startupinfo.wShowWindow = 2  # SW_SHOWMINIMIZED
    proc = subprocess.Popen(
        command,
        cwd=str(slot),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        startupinfo=startupinfo,
    )

    client = MT5SideBridgeClient(slot, timeout_sec=min(max(timeout_sec, 1.0), 10.0))
    deadline = time.time() + max(1.0, timeout_sec)
    last_reason = "bridge_heartbeat_missing"
    evidence: dict[str, object] = {}
    while time.time() < deadline:
        if expected_login and expected_server:
            ok, reason, evidence = client.check_ready(
                slot_id=slot.name,
                expected_login=expected_login,
                expected_server=expected_server,
                heartbeat_max_age_sec=max(15.0, timeout_sec),
                timeout_sec=min(5.0, max(1.0, deadline - time.time())),
            )
        else:
            heartbeat = client.read_heartbeat()
            ok = heartbeat is not None
            reason = "ok" if ok else "bridge_heartbeat_missing"
            evidence = {"heartbeat": heartbeat or {}}
        if ok:
            return {
                "bridge_started": True,
                "reason": "ok",
                "slot_dir": str(slot),
                "terminal_path": str(terminal),
                "startup_config": str(startup_config),
                "pid": proc.pid,
                "expected_login": _mask_login(expected_login),
                "expected_server": expected_server,
                "evidence": evidence,
            }
        last_reason = reason
        time.sleep(1.0)

    return {
        "bridge_started": False,
        "reason": last_reason,
        "slot_dir": str(slot),
        "terminal_path": str(terminal),
        "startup_config": str(startup_config),
        "pid": proc.pid,
        "expected_login": _mask_login(expected_login),
        "expected_server": expected_server,
        "evidence": evidence,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Start CNTx MT5-side bridge via MT5 StartUp config.")
    parser.add_argument("--slot-dir", required=True)
    parser.add_argument("--symbol", default="EURUSD")
    parser.add_argument("--period", default="M1")
    parser.add_argument("--expected-login", default="")
    parser.add_argument("--expected-server", default="")
    parser.add_argument("--timeout-sec", type=float, default=20.0)
    args = parser.parse_args()

    result = start_bridge(
        slot_dir=args.slot_dir,
        symbol=args.symbol,
        period=args.period,
        expected_login=args.expected_login,
        expected_server=args.expected_server,
        timeout_sec=args.timeout_sec,
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result.get("bridge_started") else 2


if __name__ == "__main__":
    raise SystemExit(main())
