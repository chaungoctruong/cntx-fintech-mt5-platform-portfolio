import os
import psutil
import requests
import subprocess
from pathlib import Path

def get_env_manual():
    env_path = Path(r"C:\he_thong_spider\.env")
    env_data = {}
    if env_path.exists():
        with open(env_path, 'r', encoding='utf-8-sig', errors='ignore') as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith('#') or '=' not in line:
                    continue
                parts = line.split('=', 1)
                key = parts[0].strip()
                value = parts[1].strip().strip('"').strip("'")
                
                # CHỈ GÁN NẾU GIÁ TRỊ KHÔNG TRỐNG (Chống bị đè bởi dòng thừa cuối file)
                if value:
                    env_data[key] = value
                    # print(f"✅ Đã nạp: {key}") # Sếp có thể mở ra để debug nếu muốn
    return env_data

config = get_env_manual()
TOKEN = config.get('TELEGRAM_BOT_TOKEN')
CHAT_ID = config.get('TELEGRAM_GROUP_REPORT_ID') or config.get('TELEGRAM_CHAT_ID')
NODE_ID = config.get('NODE_ID', 'WIN_RUNNER_PROD_01')
WARM_POOL_SIZE = int(config.get('WARM_POOL_SIZE') or config.get('MT5_PREWARM_COUNT', '15'))

def check_service(service_name):
    try:
        result = subprocess.run(['sc', 'query', service_name], capture_output=True, text=True)
        return "✅ RUNNING" if 'RUNNING' in result.stdout else "❌ STOPPED"
    except: return "⚠️ LỖI"

def main():
    if not TOKEN or not CHAT_ID:
        print(f"❌ VẪN LỖI: TOKEN hoặc CHAT_ID đang bị rỗng!")
        print(f"Gợi ý: Sếp kiểm tra cuối file .env xem có dòng nào trùng tên mà bị bỏ trống không nhé.")
        return

    # Thu thập dữ liệu
    cpu = psutil.cpu_percent(interval=1)
    ram = psutil.virtual_memory().percent
    mt5_count = sum(1 for proc in psutil.process_iter(['name']) if proc.info['name'] and 'terminal64.exe' in proc.info['name'].lower())
    
    msg = (
        f"🤖 <b>BÁO CÁO SPIDER [{NODE_ID}]</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"💻 <b>CPU:</b> {cpu}% | 🧠 <b>RAM:</b> {ram}%\n"
        f"📈 <b>Pool MT5:</b> {mt5_count}/{WARM_POOL_SIZE}\n"
        f"⚙️ <b>Consumer:</b> {check_service('Spider_Consumer')}\n"
        f"⚙️ <b>Monitor:</b> {check_service('Spider_Monitor')}\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"🚀 <i>Hệ thống vận hành ổn định!</i>"
    )

    url = f"https://api.telegram.org/bot{TOKEN}/sendMessage"
    try:
        r = requests.post(url, json={"chat_id": CHAT_ID, "text": msg, "parse_mode": "HTML"}, timeout=10)
        if r.status_code == 200:
            print("✅ THÀNH CÔNG RỰC RỠ! Sếp check Telegram nhé!")
        else:
            print(f"❌ Lỗi Telegram: {r.text}")
    except Exception as e:
        print(f"❌ Lỗi: {e}")

if __name__ == "__main__":
    main()