# -*- coding: utf-8 -*-
"""Shim: implementation in tools/bootstrap_redis.py (run from app/: python bootstrap_redis.py)."""
from tools.bootstrap_redis import main

if __name__ == "__main__":
    import sys
    sys.exit(main())
