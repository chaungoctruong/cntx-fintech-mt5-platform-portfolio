# -*- coding: utf-8 -*-
"""Chạy script này trên máy Windows (Runner) để kiểm tra kết nối tới Backend + Redis."""
import os
import sys
import socket
from pathlib import Path

try:
    from dotenv import load_dotenv
except ImportError:
    load_dotenv = None

# Load .env từ project root (he_thong_spider): từ app/tools/ lên 4 cấp tới gốc repo workspace
_root_path = Path(__file__).resolve().parents[4]
_root = str(_root_path)
_env_file = _root_path / ".env"
if _env_file.is_file():
    if load_dotenv:
        load_dotenv(str(_env_file))
    else:
        try:
            with open(_env_file, "r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if line and not line.startswith("#") and "=" in line:
                        k, _, v = line.partition("=")
                        k, v = k.strip(), v.strip().strip('"').strip("'")
                        if k and k not in os.environ:
                            os.environ[k] = v
        except Exception:
            pass

BACKEND_URL = os.getenv("BACKEND_URL", "http://103.72.96.241:8001").strip().rstrip("/")
REDIS_URL = os.getenv("REDIS_URL", "redis://103.72.96.241:6379/0").strip()

def parse_host_port(url, default_port):
    """Lấy host và port từ URL (http://host:port hoặc redis://host:port)."""
    if "://" in url:
        url = url.split("://", 1)[1]
    if "/" in url:
        url = url.split("/", 1)[0]
    if ":" in url:
        host, port = url.rsplit(":", 1)
        try:
            port = int(port)
        except ValueError:
            port = default_port
        return host.strip(), port
    return url.strip(), default_port

def check_tcp(host, port, label, timeout=5):
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.settimeout(timeout)
        s.connect((host, port))
        s.close()
        print("[OK] %s: %s:%s - ket noi thanh cong" % (label, host, port))
        return True
    except socket.timeout:
        print("[FAIL] %s: %s:%s - timeout (firewall hoac server khong mo port)" % (label, host, port))
        return False
    except socket.gaierror as e:
        print("[FAIL] %s: %s:%s - khong phan giai DNS/IP: %s" % (label, host, port, e))
        return False
    except ConnectionRefusedError:
        print("[FAIL] %s: %s:%s - bi tu choi (service chua chay hoac khong listen)" % (label, host, port))
        return False
    except Exception as e:
        print("[FAIL] %s: %s:%s - %s" % (label, host, port, e))
        return False

def main():
    print("=== Kiem tra ket noi tu may Windows (Runner) toi Backend/Redis ===\n")
    backend_host, backend_port = parse_host_port(BACKEND_URL, 8001)
    redis_host, redis_port = parse_host_port(REDIS_URL, 6379)

    ok_backend = check_tcp(backend_host, backend_port, "Backend API", timeout=8)
    ok_redis = check_tcp(redis_host, redis_port, "Redis", timeout=5)

    print("")
    if ok_backend and ok_redis:
        print("Tat ca ket noi OK. Neu van loi NOGROUP/Read error thi kiem tra Redis stream/group (chay lenh redis-cli tao stream).")
        return 0
    if not ok_backend:
        print("Backend khong ket noi duoc -> kiem tra:")
        print("  1. Backend (Linux) co dang chay va listen 0.0.0.0:8001 khong?")
        print("  2. Firewall Linux: ufw allow 8001; firewall Windows: cho phep outbound port 8001")
        print("  3. Hai may cung mang (hoac co route)? ping %s" % backend_host)
    if not ok_redis:
        print("Redis khong ket noi duoc -> kiem tra:")
        print("  1. Redis dang chay tren %s:6379? (bind 0.0.0.0 hoac bind IP dung)" % redis_host)
        print("  2. Firewall mo port 6379")
        print("  3. ping %s" % redis_host)
    return 1

if __name__ == "__main__":
    sys.exit(main())
