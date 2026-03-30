"""Path bootstrap: SPIDER_ROOT, runner/app, and sys.path setup."""
from __future__ import annotations

import sys
from pathlib import Path

_PKG = Path(__file__).resolve().parent
# Legacy: bot_runner.py was worker/bot_runner.py → parents[1] == runner/app
APP_DIR: str = str(_PKG.parents[2])

try:
    from shared.config import RunnerEnv

    _cfg = RunnerEnv()
    SPIDER_ROOT: str = str(_cfg.spider_root)
except Exception:
    SPIDER_ROOT = r"C:\he_thong_spider\spider\spider"


def bootstrap_sys_path() -> None:
    if SPIDER_ROOT not in sys.path:
        sys.path.insert(0, SPIDER_ROOT)
    if APP_DIR not in sys.path:
        sys.path.insert(0, APP_DIR)


def resolve_spider_root() -> str:
    this = Path(__file__).resolve()
    for parent in this.parents:
        sd = parent / "shared"
        if sd.exists() and sd.is_dir():
            return str(parent.resolve())
    try:
        from shared.config import RunnerEnv

        cfg = RunnerEnv()
        root = getattr(cfg, "spider_root", None)
        if root:
            p = Path(root).resolve()
            if p.is_dir() and (p / "shared").is_dir():
                return str(p)
    except Exception:
        pass
    return SPIDER_ROOT


def ensure_spider_root_on_path(root: str) -> None:
    if root in sys.path:
        sys.path.remove(root)
    sys.path.insert(0, root)


def runner_root_path() -> Path:
    """Directory spider/spider/runner (parent of runner/app)."""
    return _PKG.parents[3]

