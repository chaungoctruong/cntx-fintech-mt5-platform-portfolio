"""
Nạp đường dẫn engineer/<bot_code>/src vào sys.path để WorkerRuntime có thể
import app.bootstrap và app.runner.

Scale: Chỉ cần deploy thư mục spider/engineer/<bot_id>/src/ (bootstrap.py, runner)
là hệ thống tự nhận — không cần sửa code hay thêm vào valid_bots/BOT_NAMES_MAP.
Chi tiết: spider/engineer/README.md
"""
from __future__ import annotations

import logging
import os
import sys
from pathlib import Path

log = logging.getLogger(__name__)


def get_base_dir(this_file: Path) -> Path:
    """
    Resolve project root (the directory that contains `engineer/`) to avoid
    `spider/spider` double-nesting. Walks up from `this_file` until a parent
    contains an `engineer/` subdir. Falls back to two levels up if no such
    parent is found, which mirrors the original layout where this file sits at
    `spider/runner/app/engine_loader.py` and the project root is `spider/`.

    This used to live in the now-removed `runner/app/slot_discovery.py`; it
    was inlined here on 2026-04-25 because `engine_loader` was its only caller.
    """
    this_file = Path(this_file).resolve()
    for p in this_file.parents:
        try:
            engineer_dir = p / "engineer"
            if engineer_dir.exists() and engineer_dir.is_dir():
                return p.resolve()
        except (OSError, RuntimeError):
            continue
    return this_file.parents[2] if len(this_file.parents) > 2 else this_file.parent


def get_project_root() -> Path:
    """Thư mục gốc chứa engineer/ và runner/. Ưu tiên PROJECT_ROOT, không thì đi lên từ __file__ tìm thư mục có engineer/."""
    env_root = os.getenv("PROJECT_ROOT", "").strip()
    if env_root:
        p = Path(env_root).resolve()
        if p.is_dir():
            return p
    # Đi lên từ file này đến khi gặp thư mục có con "engineer" → đọc được engineer dù chạy từ NSSM/CWD khác.
    this_file = Path(__file__).resolve()
    base = get_base_dir(this_file)
    return base


# Fallback cố định khi chạy từ NSSM/khác thư mục (runner luôn tìm đến engineer đúng chỗ)
_ENGINEER_FALLBACK = get_project_root() / "engineer"


def get_engineer_dir() -> Path:
    """Thư mục engineer/. Ưu tiên ENGINEER_ROOT, ENGINEER_DIR, BOT_ENGINES_DIR, không thì project_root/engineer, cuối cùng fallback cố định."""
    env_engineer = (os.getenv("ENGINEER_ROOT") or os.getenv("ENGINEER_DIR") or os.getenv("BOT_ENGINES_DIR") or "").strip()
    if env_engineer:
        p = Path(env_engineer).resolve()
        if p.is_dir():
            return p
    candidate = get_project_root() / "engineer"
    if candidate.is_dir():
        return candidate
    if _ENGINEER_FALLBACK.is_dir():
        return _ENGINEER_FALLBACK
    return candidate  # để báo lỗi đúng chỗ nếu cả hai đều không có


# Thư mục trong engineer/ không coi là bot (chỉ quét folder bot)
_SKIP_DIRS = frozenset({"slots", "templates", ".git"})


def get_available_bot_codes() -> list[str]:
    """
    Quét engineer/, trả về bot_code có đủ contract (app/bootstrap.py + runner_impl.py hoặc runner.py).
    Folder là ID: nhận cả engineer/bot_code/src và engineer/bot_code.
    """
    engineer_dir = get_engineer_dir()
    if not engineer_dir.exists() or not engineer_dir.is_dir():
        log.warning("get_available_bot_codes: thu muc engineer khong ton tai hoac khong phai dir: %s", engineer_dir)
        return []
    result: list[str] = []
    for child in engineer_dir.iterdir():
        if not child.is_dir():
            continue
        name = child.name.strip()
        if not name or name.startswith(".") or name in _SKIP_DIRS:
            continue
        root = _resolve_bot_root(engineer_dir, name)
        if root is None:
            continue
        app_dir = root / "app"
        bootstrap_py = app_dir / "bootstrap.py"
        runner_impl = app_dir / "runner_impl.py"
        runner_py = app_dir / "runner.py"
        if not bootstrap_py.exists() or not bootstrap_py.is_file():
            continue
        if not (runner_impl.exists() and runner_impl.is_file() or runner_py.exists() and runner_py.is_file()):
            continue
        result.append(name)
    if not result:
        log.warning("get_available_bot_codes: khong tim thay bot nao trong engineer (path=%s)", engineer_dir)
    return sorted(result)


def _resolve_bot_root(engineer_dir: Path, bot_code: str) -> Path | None:
    """
    Folder là ID: dò linh hoạt không ép /src.
    Bước 1: engineer_dir/bot_code/src; Bước 2: engineer_dir/bot_code.
    """
    ed = Path(engineer_dir).resolve()
    with_src = (ed / bot_code / "src").resolve()
    direct = (ed / bot_code).resolve()
    if with_src.exists() and with_src.is_dir():
        return with_src
    if direct.exists() and direct.is_dir():
        return direct
    return None


def get_engine_src_path(bot_code: str) -> Path:
    """Trả về đường dẫn gốc code bot (engineer/<bot_code>/src hoặc engineer/<bot_code>). Folder là ID."""
    bot_code = (bot_code or "").strip() or ""
    engineer_dir = get_engineer_dir()
    root = _resolve_bot_root(engineer_dir, bot_code)
    if root is None:
        raise FileNotFoundError(
            f"[CRITICAL] Khong tim thay code cho bot '{bot_code}'. Vui long kiem tra ten folder trong thu muc engineer."
        )
    return root


def add_engine_to_syspath(bot_code: str) -> None:
    """
    Add engineer/<bot_code>/src to sys.path at index 0 for app.bootstrap and strategies.
    When used from bot_runner._run_strategy, caller must ensure SPIDER_ROOT is re-inserted
    at 0 after this call so local bot packages resolve deterministically.
    """
    src_dir = get_engine_src_path(bot_code)
    path_str = str(src_dir)
    if path_str in sys.path:
        sys.path.remove(path_str)
    sys.path.insert(0, path_str)
