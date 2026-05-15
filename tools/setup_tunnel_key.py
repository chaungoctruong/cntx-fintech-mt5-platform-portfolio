"""Đẩy public key lên server Linux để bật SSH key auth cho tunnel runner.

Chạy 1 lần duy nhất. Sau khi PASS, có thể xóa file này.
Usage:
    .\.venv\Scripts\python.exe .\tools\setup_tunnel_key.py
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

import paramiko

HOST = "103.90.225.53"
PORT = 22
USER = "root"
PUB_KEY_PATH = Path(r"C:\Users\Administrator\.ssh\runner_tunnel_ed25519.pub")


def main() -> int:
    if not PUB_KEY_PATH.exists():
        print(f"[FAIL] Public key not found: {PUB_KEY_PATH}")
        return 1
    pub = PUB_KEY_PATH.read_text(encoding="utf-8").strip()
    if not pub.startswith("ssh-"):
        print(f"[FAIL] Public key content invalid")
        return 1

    pwd = os.environ.get("SSH_PWD", "").strip()
    if not pwd:
        print("[FAIL] Biến môi trường SSH_PWD chưa set.")
        print("Chạy: $env:SSH_PWD='password_here'  rồi chạy lại script.")
        return 1
    print(f"Pushing public key to {USER}@{HOST} (password length={len(pwd)})")

    c = paramiko.SSHClient()
    c.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    try:
        c.connect(HOST, port=PORT, username=USER, password=pwd,
                  timeout=15, allow_agent=False, look_for_keys=False)
    except paramiko.AuthenticationException:
        print("[FAIL] Password sai. Kiểm tra lại.")
        return 2
    except Exception as e:
        print(f"[FAIL] SSH connect error: {type(e).__name__}: {e}")
        return 2

    cmd = (
        "mkdir -p ~/.ssh && chmod 700 ~/.ssh && "
        "touch ~/.ssh/authorized_keys && chmod 600 ~/.ssh/authorized_keys && "
        f"grep -qF {pub!r} ~/.ssh/authorized_keys || echo {pub!r} >> ~/.ssh/authorized_keys && "
        "wc -l < ~/.ssh/authorized_keys"
    )
    stdin, stdout, stderr = c.exec_command(cmd)
    out = stdout.read().decode().strip()
    err = stderr.read().decode().strip()
    c.close()

    if err:
        print(f"[WARN] stderr: {err}")
    print(f"[OK] Key đã ở authorized_keys. Tổng số dòng: {out}")
    print()
    print("Test tunnel bằng key (không cần password):")
    print(r"  ssh -i C:\Users\Administrator\.ssh\runner_tunnel_ed25519 -N -L 6380:127.0.0.1:6380 root@103.90.225.53")
    return 0


if __name__ == "__main__":
    sys.exit(main())
