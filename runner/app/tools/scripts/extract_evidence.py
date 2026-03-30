import sys
import json
import os
from pathlib import Path
import redis

# Cau hinh Redis
REDIS_URL = os.getenv("REDIS_URL", "redis://127.0.0.1:6379/0")
GLOBAL_CMD_STREAM = "stream:mt5:commands"
NODE_CMD_STREAM = f"stream:mt5:commands:{os.getenv('NODE_ID', 'WIN_RUNNER_PROD_01')}"
EVENT_STREAM = "stream:mt5:events"
LOG_DIR = Path(r"C:\he_thong_spider\spider\spider\engineer") # Thay the bang base log dir

def get_evidence(cmd_id):
    print(f"=== BẮT ĐẦU TRÍCH XUẤT RAW EVIDENCE CHO CMD_ID: {cmd_id} ===\n")
    r = redis.from_url(REDIS_URL, decode_responses=True)
    
    profile_id = None
    
    # 1. RAW COMMAND INPUT
    print(f"[COMMAND STREAMS] RAW INPUT:")
    found_cmd = False
    for stream in [GLOBAL_CMD_STREAM, NODE_CMD_STREAM]:
        cmds = r.xrevrange(stream, max='+', min='-', count=5000)
        for _id, fields in cmds:
            if fields and 'payload' in fields:
                try:
                    data = json.loads(fields['payload'])
                    if data.get('cmd_id') == cmd_id:
                        print(f"  Stream    : {stream}")
                        print(f"  Message ID: {_id}")
                        print(f"  Payload   : {json.dumps(data, ensure_ascii=False)}")
                        profile_id = data.get('profile_id')
                        found_cmd = True
                        break
                except:
                    pass
        if found_cmd:
            break
    if not found_cmd:
        print("  (Không tìm thấy command trong global stream)")

    # 2. RAW EVENT OUTPUT
    print(f"\n[{EVENT_STREAM}] RAW EVENT OUTPUTS:")
    events = r.xrevrange(EVENT_STREAM, max='+', min='-', count=5000)
    found_events = False
    # In theo chieu thuan (tu cu nhat den moi nhat) cho de doc
    matched_events = []
    for _id, fields in events:
        if 'payload' in fields:
            data = json.loads(fields['payload'])
            if data.get('cmd_id') == cmd_id:
                matched_events.append((_id, data))
    
    for _id, data in reversed(matched_events):
        print(f"  Message ID: {_id}")
        print(f"  Payload   : {json.dumps(data, ensure_ascii=False)}")
        found_events = True
        
    if not found_events:
        print("  (Không tìm thấy event nào phản hồi cho cmd_id này)")

    # 3. RAW LOG EVIDENCE
    if profile_id:
        print(f"\n[LOGS] BẰNG CHỨNG LOG CỦA PROFILE: {profile_id}")
        # Quet thu muc log cua worker/profile do
        possible_log = LOG_DIR / f"worker_account_{profile_id}.log"
        if not possible_log.exists():
            # Thu map theo account_id hoac format khac neu project setup rieng
            possible_log = Path(f"C:\\he_thong_spider\\logs\\worker_{profile_id}.log")
            
        if possible_log.exists():
            print(f"  --- Trích xuất 15 dòng cuối từ {possible_log.name} ---")
            with open(possible_log, 'r', encoding='utf-8', errors='ignore') as f:
                lines = f.readlines()
                for line in lines[-15:]:
                    print(f"  {line.strip()}")
        else:
            print("  (File log của worker đã được dọn dẹp hoặc chưa được ghi xuống disk)")
            
    print("\n=== HOÀN TẤT ===")

if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("Syntax: python extract_evidence.py <cmd_id>")
        sys.exit(1)
    get_evidence(sys.argv[1])