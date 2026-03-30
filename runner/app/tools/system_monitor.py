# -*- coding: utf-8 -*-
"""
Standalone system monitor (SaaS Edition)
Chay: python tools/system_monitor.py (tu thu muc app) hoac python system_monitor.py (shim).
"""
from __future__ import annotations

import logging
import os
import sys
import time
import re
from pathlib import Path

try:
    import requests
except ImportError:
    requests = None

try:
    import psutil
except ImportError:
    psutil = None  # type: ignore[assignment]

_app = Path(__file__).resolve().parents[1]
if str(_app) not in sys.path:
    sys.path.insert(0, str(_app))

try:
    from shared.logger import setup_isolated_logger
    from shared.config import load_env, RunnerEnv

    load_env()
    _env = RunnerEnv()
    _env.logs_dir.mkdir(parents=True, exist_ok=True)
    log = setup_isolated_logger("system_monitor", _env.logs_dir / "system_monitor.log")
except Exception:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(levelname)s | %(message)s")
    log = logging.getLogger(__name__)


def _load_env_manual() -> dict:
    env_path = Path(r"C:\he_thong_spider\.env")
    env_data = {}
    if env_path.exists():
        try:
            with open(env_path, "r", encoding="utf-8-sig", errors="ignore") as f:
                for line in f:
                    line = line.strip()
                    if not line or line.startswith("#") or "=" not in line:
                        continue
                    parts = line.split("=", 1)
                    key = parts[0].strip()
                    value = parts[1].strip().strip('"').strip("'")
                    if value:
                        env_data[key] = value
                        os.environ[key] = value
        except Exception as e:
            log.error("[Monitor] Loi doc file .env thu cong: %s", e)
    return env_data


def _send_telegram(text: str, chat_id: str, token: str) -> bool:
    if not requests:
        log.warning("[Monitor] Thieu requests, khong gui duoc Telegram.")
        return False
    try:
        url = "https://api.telegram.org/bot%s/sendMessage" % token
        payload = {
            "chat_id": chat_id,
            "text": text,
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        }
        r = requests.post(url, json=payload, timeout=10)
        if r.status_code != 200:
            log.warning("[Monitor] Telegram send failed: %s", r.text)
            return False
        return True
    except Exception as e:
        log.warning("[Monitor] Loi ket noi Telegram: %s", e)
        return False


def _collect_and_send() -> None:
    config = _load_env_manual()
    node_id = config.get("NODE_ID", "WIN_RUNNER_PROD_01")
    chat_id = config.get("TELEGRAM_GROUP_REPORT_ID") or config.get("TELEGRAM_CHAT_ID")
    token = config.get("TELEGRAM_BOT_TOKEN")
    max_slots = int(config.get("MAX_SLOTS", "30"))
    interval_sec = int(config.get("MONITOR_TELEGRAM_REPORT_INTERVAL_SEC", "1800"))

    if not token or not chat_id:
        log.warning("[Monitor] Bo qua gui bao cao vi thieu TOKEN hoac CHAT_ID.")
        return

    cpu_pct = psutil.cpu_percent(interval=2) if psutil else 0.0
    if psutil:
        mem = psutil.virtual_memory()
        used_gb = mem.used / (1024**3)
        total_gb = mem.total / (1024**3)
        ram_pct = mem.percent
    else:
        used_gb = total_gb = ram_pct = 0.0

    mt5_count = 0
    if psutil:
        try:
            mt5_count = sum(
                1
                for proc in psutil.process_iter(["name"])
                if proc.info["name"] and "terminal64.exe" in proc.info["name"].lower()
            )
        except Exception:
            pass

    is_cpu_high = cpu_pct >= 90
    is_ram_high = ram_pct >= 90
    is_slot_full = mt5_count >= max_slots * 0.9

    if is_cpu_high or is_ram_high or is_slot_full:
        health_icon = "🔴"
        status_text = "<b>CẢNH BÁO QUÁ TẢI</b>"
    else:
        health_icon = "🟢"
        status_text = "<b>ỔN ĐỀNH</b>"

    next_ts = int(time.time()) + interval_sec
    next_time_str = time.strftime("%H:%M:%S", time.localtime(next_ts))

    report = (
        f"🤖 <b>[SPIDER MONITOR] - {node_id}</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"💻 <b>CPU VPS:</b> {cpu_pct:.1f}% {'⚠️' if is_cpu_high else ''}\n"
        f"🧠 <b>RAM VPS:</b> {ram_pct:.1f}% ({used_gb:.1f}/{total_gb:.1f}GB) {'⚠️' if is_ram_high else ''}\n"
        f"📈 <b>Slot MT5 Active:</b> {mt5_count}/{max_slots} {'⚠️' if is_slot_full else ''}\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"Trạng thái: {health_icon} {status_text}\n"
        f"<i>⏳ Báo cáo tiếp theo lúc: {next_time_str}</i>"
    )

    sent = _send_telegram(report, chat_id, token)
    if sent:
        log.info("[Monitor] Da gui bao cao (CPU: %s%%, MT5: %s)", cpu_pct, mt5_count)


def main() -> None:
    try:
        setup_central_logging()
    except Exception:
        pass

    log.info("System monitor started.")

    config = _load_env_manual()
    interval_sec = int(config.get("MONITOR_TELEGRAM_REPORT_INTERVAL_SEC", "1800"))
    if interval_sec <= 0:
        interval_sec = 1800

    _collect_and_send()

    while True:
        try:
            time.sleep(interval_sec)
            _collect_and_send()
        except KeyboardInterrupt:
            log.info("System monitor stopped by user.")
            break
        except Exception as e:
            log.exception("[Monitor] Vong lap loi: %s", e)
            time.sleep(60)


if __name__ == "__main__":
    main()