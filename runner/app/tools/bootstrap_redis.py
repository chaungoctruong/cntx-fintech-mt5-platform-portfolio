# -*- coding: utf-8 -*-
"""
Chạy MỘT LẦN để tạo Redis streams + consumer groups. Sau đó Gateway sẽ không còn lỗi NOGROUP.
Chạy từ thư mục app:
  python tools/bootstrap_redis.py
Tương thích: python bootstrap_redis.py (shim ở thư mục app).
"""
from __future__ import annotations
import os
import sys
from pathlib import Path

_app = Path(__file__).resolve().parents[1]
if str(_app) not in sys.path:
    sys.path.insert(0, str(_app))

try:
    from shared.config import load_env, RunnerEnv
except Exception:
    from runner.app.shared.config import load_env, RunnerEnv

load_env()
cfg = RunnerEnv()

def main():
    try:
        import redis
    except ImportError:
        print("ERROR: pip install redis")
        return 1
    r = redis.from_url(cfg.redis_url, decode_responses=True)
    streams = [
        (cfg.command_stream_key, cfg.consumer_group_global),
        (cfg.node_command_stream, cfg.consumer_group_node),
    ]
    print("Redis:", cfg.redis_url)
    print("Creating streams and consumer groups...")
    for stream_key, group_name in streams:
        try:
            r.xadd(stream_key, {"_init": "1"}, maxlen=1)
            print("  [OK] Stream exists: %s" % stream_key)
        except Exception as e:
            print("  [WARN] xadd %s: %s" % (stream_key, e))
        try:
            r.xgroup_create(stream_key, group_name, "0", mkstream=True)
            print("  [OK] Group: %s" % group_name)
        except Exception as e:
            if "BUSYGROUP" in str(e) or "already exists" in str(e).lower():
                print("  [OK] Group already exists: %s" % group_name)
            else:
                try:
                    r.xgroup_create(stream_key, group_name, "0", mkstream=False)
                    print("  [OK] Group created: %s" % group_name)
                except Exception as e2:
                    print("  [FAIL] %s: %s" % (group_name, e2))
    r.close()
    print("Done. Restart Gateway and Orchestrator.")
    return 0

if __name__ == "__main__":
    sys.exit(main())
