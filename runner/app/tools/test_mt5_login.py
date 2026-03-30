# -*- coding: utf-8 -*-
"""
TEST DANG NHAP MT5 - Chay doc lap de tim dung buoc loi.
Cach chay (tu thu muc app):
  python tools/test_mt5_login.py
  python tools/test_mt5_login.py  <login> <password> <server>
  (hoac: python test_mt5_login.py — shim o thu muc app)

Neu khong truyen tham so, script doc tu file job moi nhat trong storage/active_jobs hoac pending_jobs.
"""

from __future__ import annotations
import os
import sys
import time
from pathlib import Path

APP = Path(__file__).resolve().parents[1]
if str(APP) not in sys.path:
    sys.path.insert(0, str(APP))

try:
    from shared.config import load_env, RunnerEnv
except Exception:
    from runner.app.shared.config import load_env, RunnerEnv
load_env()
env = RunnerEnv()

SLOT_ID = "slot_01"
BASE = (env.mt5_instances_dir or "").strip() or str(Path(__file__).resolve().parents[3] / "engineer" / "slots" / "exness")
TERMINAL_PATH = str(Path(BASE).resolve() / SLOT_ID / "terminal64.exe")
SLOT_DIR = str(Path(TERMINAL_PATH).parent)


def step(n: int, msg: str, ok: bool, detail: str = ""):
    if ok:
        print("[STEP %s] OK - %s" % (n, msg))
    else:
        print("[STEP %s] FAIL - %s %s" % (n, msg, detail))
    return ok


def main():
    print("=== TEST DANG NHAP MT5 (slot_01) ==="); print()
    print("MT5_INSTANCES_DIR: %s" % (env.mt5_instances_dir or "(empty, use default)"))
    print("Terminal path: %s" % TERMINAL_PATH)
    print("Slot dir: %s" % SLOT_DIR); print()

    if len(sys.argv) >= 4:
        login = int(sys.argv[1])
        password = sys.argv[2]
        server = sys.argv[3]
        print("Dung credentials tu tham so: login=%s server=%s" % (login, server))
    else:
        login, password, server = 0, "", ""
        for folder in [env.active_jobs_dir(), env.pending_jobs_dir()]:
            if not folder.exists():
                continue
            files = sorted([f for f in folder.iterdir() if f.suffix == ".json" and not f.name.startswith("stop_")], key=lambda f: f.stat().st_mtime, reverse=True)
            for f in files[:1]:
                import json
                try:
                    job = json.loads(f.read_text(encoding="utf-8"))
                    login = int(job.get("account_login") or job.get("login") or 0)
                    password = str(job.get("account_password") or job.get("password") or "").strip()
                    server = str(job.get("account_server") or job.get("server") or "").strip()
                    print("Dung credentials tu job: %s (login=%s server=%s)" % (f.name, login, server))
                    break
                except Exception as e:
                    print("Doc job %s loi: %s" % (f.name, e))
            if login and password and server:
                break
        if not login or not password or not server:
            print("Khong co credentials. Chay: python tools/test_mt5_login.py <login> <password> <server>")
            print("Hoac dat file job vao storage/active_jobs hoac pending_jobs.")
            return 1

    if not step(1, "terminal64.exe ton tai", os.path.isfile(TERMINAL_PATH), TERMINAL_PATH):
        return 1

    try:
        from worker.mt5_surgeon import kill_existing_terminal
        kill_existing_terminal(SLOT_DIR)
        step(2, "Kill MT5 cu (neu co)", True)
    except Exception as e:
        step(2, "Kill MT5 cu", False, str(e))
    time.sleep(1.0)

    try:
        from worker.mt5_surgeon import write_config_ini, patch_terminal_ini
        config_path = write_config_ini(TERMINAL_PATH, login, password, server)
        patch_terminal_ini(TERMINAL_PATH)
        step(3, "Ghi config.ini", True, config_path)
    except Exception as e:
        step(3, "Ghi config.ini", False, str(e))
        return 1

    try:
        config_file = Path(SLOT_DIR) / "config" / "config.ini"
        raw = config_file.read_bytes()
        text = raw.decode("utf-16-le", errors="ignore") or raw.decode("utf-8", errors="ignore")
        lines = [l.strip() for l in text.splitlines() if l.strip()][:8]
        print("[STEP 4] Noi dung config.ini (8 dong dau): %s" % lines)
        has_login = any("Login=" in l for l in lines) and any("Password=" in l for l in lines) and any("Server=" in l for l in lines)
        step(4, "Config.ini co Login/Password/Server", has_login)
    except Exception as e:
        step(4, "Doc lai config.ini", False, str(e))

    try:
        import subprocess
        proc = subprocess.Popen(
            [TERMINAL_PATH, "/portable", r"/config:config\config.ini", "/enable_experts", "/nobanner"],
            cwd=SLOT_DIR,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        step(5, "Mo process MT5 (pid=%s)" % proc.pid, True)
    except Exception as e:
        step(5, "Mo process MT5", False, str(e))
        return 1

    try:
        import MetaTrader5 as mt5
    except ImportError:
        step(6, "mt5.initialize (MetaTrader5)", False, "Chua cai MetaTrader5: pip install MetaTrader5")
        print("Cho MT5 mo 90s roi kiem tra thu cong ket noi trong app MT5.")
        return 0
    initialized = False
    init_timeout_sec = float(os.getenv("MT5_INIT_TIMEOUT_SEC", "90"))
    deadline = time.monotonic() + init_timeout_sec
    while time.monotonic() < deadline:
        if mt5.initialize(path=TERMINAL_PATH, portable=True):
            initialized = True
            break
        time.sleep(0.5)
    last_err = None
    try:
        last_err = mt5.last_error() if initialized is False else None
    except Exception:
        last_err = None
    detail = "Timeout %.0fs" % init_timeout_sec if not initialized else ""
    if not initialized and last_err:
        detail += " | last_error=%s" % str(last_err)
    if not step(6, "mt5.initialize()", initialized, detail):
        return 1

    connected = False
    deadline = time.monotonic() + 45
    while time.monotonic() < deadline:
        if mt5.terminal_info() and getattr(mt5.terminal_info(), "connected", False):
            connected = True
            break
        time.sleep(0.5)
    if not step(7, "MT5 connected (tu dang nhap tu config)", connected, "Timeout 45s - MT5 chua tu login" if not connected else ""):
        print("-> Nguyen nhan thuong gap: broker chan, sai mat khau, hoac config.ini encoding.")
        return 1

    print(); print("=== KET QUA: Dang nhap MT5 thanh cong. ===")
    return 0


if __name__ == "__main__":
    sys.exit(main())
