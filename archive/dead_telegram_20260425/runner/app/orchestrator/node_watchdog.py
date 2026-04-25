# -*- coding: utf-8 -*-
"""Watchdog: Tự động dọn dẹp Zombie MT5, giới hạn RAM, dọn log và báo cáo Telegram."""
import os
import time
import shutil
import psutil
from pathlib import Path
import logging
import requests

# Thử load biến môi trường nếu có dùng thư viện python-dotenv
try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

# --- CẤU HÌNH HỆ THỐNG ---
MAX_RAM_PER_MT5 = 800 * 1024 * 1024  # 800MB (Vượt quá -> Ép dừng)
CLEAN_LOGS_INTERVAL_SEC = 3600       # 1 tiếng dọn rác 1 lần
CHECK_INTERVAL_SEC = 60              # 1 phút quét 1 lần

# Cấu hình Telegram (Lấy từ .env hoặc fallback giá trị của bạn)
TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "8777729019:AAHu0wrUCU98YfOTaZSFkS-mDCSoM_Dlko8")
TELEGRAM_GROUP_ID = os.getenv("TELEGRAM_GROUP_REPORT_ID", "-1003742123017")
NODE_ID = os.getenv("NODE_ID", "WIN_RUNNER_PROD_01")

# Tự động nhận diện đường dẫn (Lấy từ .env hoặc dùng giá trị cứng)
_fallback_slots = r"C:\he_thong_spider\spider\spider\engineer\slots\exness"
SLOTS_DIR = Path(os.getenv("MT5_INSTANCES_DIR", _fallback_slots)).resolve()

# Thiết lập Logging
logging.basicConfig(level=logging.INFO, format='%(asctime)s [Watchdog] %(message)s')
log = logging.getLogger("Watchdog")


def send_telegram_alert(message: str) -> None:
    """Gửi cảnh báo khẩn cấp về nhóm Telegram quản trị."""
    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_GROUP_ID:
        return
        
    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
    payload = {
        "chat_id": TELEGRAM_GROUP_ID,
        "text": f"⚠️ <b>[WATCHDOG - {NODE_ID}]</b>\n{message}",
        "parse_mode": "HTML"
    }
    try:
        requests.post(url, json=payload, timeout=5)
    except Exception as e:
        log.debug(f"Không thể gửi Telegram alert: {e}")


def clean_slot_logs(slot_path: Path) -> None:
    """Xóa file log an toàn, bỏ qua các file đang bị MT5 khóa (File Lock)."""
    log_paths = [
        slot_path / "logs",
        slot_path / "MQL5" / "Logs",
        slot_path / "Tester" / "Logs"
    ]
    for p in log_paths:
        if p.exists() and p.is_dir():
            # Dùng ignore_errors=True để không crash khi file đang bị MT5 đọc/ghi
            shutil.rmtree(p, ignore_errors=True)
            p.mkdir(exist_ok=True)


WATCHDOG_AUTO_KILL_MT5 = os.getenv("WATCHDOG_AUTO_KILL_MT5", "0").strip().lower() in ("1", "true", "yes", "on")


def kill_zombie_mt5() -> None:
    """Kiểm tra và tiêu diệt các tiến trình MT5 vi phạm (ngốn RAM, chạy lạc loài)."""
    for proc in psutil.process_iter(['pid', 'name', 'exe', 'memory_info']):
        try:
            if proc.info.get('name') == 'terminal64.exe':
                exe_path = proc.info.get('exe')
                if not exe_path:
                    continue
                    
                ram_usage = proc.info['memory_info'].rss
                
                # 1. Bắt lỗi ngốn RAM quá mức
                if ram_usage > MAX_RAM_PER_MT5:
                    ram_mb = ram_usage // (1024 * 1024)
                    tail = "\nĐã ép dừng (WATCHDOG_AUTO_KILL_MT5=1)." if WATCHDOG_AUTO_KILL_MT5 else "\nZero-kill: chỉ cảnh báo — xử lý thủ công / recycle."
                    msg = f"Phát hiện MT5 ngốn quá mức RAM ({ram_mb}MB).\nĐường dẫn: <code>{exe_path}</code>{tail}"
                    log.warning(msg)
                    send_telegram_alert(msg)
                    if WATCHDOG_AUTO_KILL_MT5:
                        proc.kill()
                    continue

                # 2. Bắt lỗi tiến trình "lạc loài" (Chạy ngoài thư mục SLOTS_DIR cho phép)
                if str(SLOTS_DIR).lower() not in str(exe_path).lower():
                    tail2 = "\nĐã ép dừng (WATCHDOG_AUTO_KILL_MT5=1)." if WATCHDOG_AUTO_KILL_MT5 else "\nZero-kill: chỉ cảnh báo — kiểm tra thủ công."
                    msg = f"Phát hiện tiến trình MT5 chạy ngoài luồng kiểm soát.\nĐường dẫn: <code>{exe_path}</code>{tail2}"
                    log.info(msg)
                    send_telegram_alert(msg)
                    if WATCHDOG_AUTO_KILL_MT5:
                        proc.kill()
                    
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
        except Exception as e:
            log.debug(f"Lỗi khi xử lý tiến trình MT5: {e}")


def run_watchdog() -> None:
    log.info(f"Watchdog started. Monitoring node: {NODE_ID}")
    log.info(f"Target directory: {SLOTS_DIR}")
    
    last_log_clean = 0
    
    while True:
        try:
            now = time.time()
            
            # Bước 1: Diệt Zombie / Chặn rò rỉ bộ nhớ
            kill_zombie_mt5()
            
            # Bước 2: Dọn rác định kỳ (tránh nghẽn Disk I/O)
            if now - last_log_clean > CLEAN_LOGS_INTERVAL_SEC:
                log.info("Bắt đầu dọn dẹp Log rác định kỳ...")
                if SLOTS_DIR.exists():
                    for slot_folder in SLOTS_DIR.iterdir():
                        if slot_folder.is_dir() and slot_folder.name.startswith("slot_"):
                            clean_slot_logs(slot_folder)
                last_log_clean = now
                
        except Exception as e:
            log.error(f"Watchdog loop error: {e}")
            
        time.sleep(CHECK_INTERVAL_SEC)


if __name__ == "__main__":
    # Báo cáo lên Telegram khi Watchdog bắt đầu khởi chạy
    send_telegram_alert("🟢 Dịch vụ Watchdog đã được khởi động và đang giám sát hệ thống!")
    run_watchdog()