"""Load bot packages from the sibling bot-trading repository.

The worker strategy runner still calls the historical helper names in this
module, but the source of truth is now:

    C:/hethongspider/bot-trading/<bot_code>

Each runnable Python bot package must expose the runner contract through either
``app/runner_impl.py`` or ``src/app/runner_impl.py``. The loaded module must
provide ``run(ctx)`` and may optionally provide ``snapshot(ctx)``/``restore``.
"""
from __future__ import annotations

import logging
import os
import re
import sys
from pathlib import Path
from collections.abc import Iterable

log = logging.getLogger(__name__)


_SKIP_DIRS = frozenset({"__pycache__", "node_modules", "venv", ".venv", ".git", "runtime"})


def _clean_bot_code(value: object) -> str:
    return str(value or "").strip().strip("/\\")


def _slug_bot_code(value: object) -> str:
    text = _clean_bot_code(value).casefold()
    text = re.sub(r"[^a-z0-9]+", "-", text)
    return text.strip("-")


def _candidate_bot_codes(bot_code: str, aliases: Iterable[object] | None = None) -> list[str]:
    result: list[str] = []

    def add(value: object) -> None:
        text = _clean_bot_code(value)
        if text and text not in result:
            result.append(text)
        slug = _slug_bot_code(value)
        if slug and slug not in result:
            result.append(slug)

    add(bot_code)
    for alias in aliases or ():
        add(alias)
    return result


def get_base_dir(this_file: Path) -> Path:
    """Resolve the spider-windows project root without relying on engineer/."""
    this_file = Path(this_file).resolve()
    for parent in this_file.parents:
        try:
            if (parent / "runner").is_dir() and (parent / "AGENTS.md").is_file():
                return parent.resolve()
        except (OSError, RuntimeError):
            continue
    return this_file.parents[2] if len(this_file.parents) > 2 else this_file.parent


def get_project_root() -> Path:
    """Return the spider-windows project root."""
    env_root = os.getenv("PROJECT_ROOT", "").strip()
    if env_root:
        path = Path(env_root).resolve()
        if path.is_dir():
            return path
    return get_base_dir(Path(__file__))


def get_bot_trading_dir() -> Path:
    """Return the bot-trading repository root used for runtime bot packages."""
    env_root = os.getenv("BOT_TRADING_ROOT", "").strip()
    if env_root:
        path = Path(env_root).expanduser().resolve()
        if path.is_dir():
            return path
        log.warning("BOT_TRADING_ROOT does not exist, falling back to project bot-trading: %s", path)
    return (get_project_root() / "bot-trading").resolve()


def _contract_app_dir(package_root: Path) -> Path | None:
    for candidate in (package_root / "app", package_root / "src" / "app"):
        bootstrap_py = candidate / "bootstrap.py"
        runner_impl_py = candidate / "runner_impl.py"
        runner_py = candidate / "runner.py"
        if bootstrap_py.is_file() and (runner_impl_py.is_file() or runner_py.is_file()):
            return candidate
    return None


def _resolve_bot_root(bot_trading_dir: Path, bot_code: str) -> Path | None:
    bot_code = (bot_code or "").strip()
    if not bot_code:
        return None
    root = (Path(bot_trading_dir).resolve() / bot_code).resolve()
    if root.is_dir():
        return root
    wrapper_root = (get_project_root() / "engineer" / bot_code).resolve()
    if wrapper_root.is_dir():
        return wrapper_root
    return None


def get_available_bot_codes() -> list[str]:
    """Scan bot-trading/ for packages with the runner ``run(ctx)`` contract."""
    bot_root = get_bot_trading_dir()
    if not bot_root.exists() or not bot_root.is_dir():
        log.warning("get_available_bot_codes: bot-trading root missing or not a directory: %s", bot_root)
        return []

    result: list[str] = []
    for child in bot_root.iterdir():
        if not child.is_dir():
            continue
        name = child.name.strip()
        if not name or name.startswith(".") or name in _SKIP_DIRS:
            continue
        package_root = _resolve_bot_root(bot_root, name)
        if package_root is None:
            continue
        if _contract_app_dir(package_root) is None:
            continue
        result.append(name)

    if not result:
        log.warning("get_available_bot_codes: no runnable bot package found in bot-trading path=%s", bot_root)
    return sorted(result)


def get_engine_src_path(bot_code: str, aliases: Iterable[object] | None = None) -> Path:
    """Return bot-trading/<bot_code>, the root of one runnable bot package."""
    bot_root = get_bot_trading_dir()
    for candidate in _candidate_bot_codes(bot_code, aliases):
        package_root = _resolve_bot_root(bot_root, candidate)
        if package_root is not None:
            return package_root
    candidates = ", ".join(_candidate_bot_codes(bot_code, aliases)) or _clean_bot_code(bot_code)
    raise FileNotFoundError(
        f"[CRITICAL] Khong tim thay bot '{bot_code}' trong bot-trading root: {bot_root} "
        f"(candidates: {candidates})"
    )


def add_engine_to_syspath(bot_code: str, aliases: Iterable[object] | None = None) -> Path:
    """Add bot package root and its src/ directory to sys.path."""
    package_root = get_engine_src_path(bot_code, aliases=aliases)
    paths = [package_root]
    src_dir = package_root / "src"
    if src_dir.is_dir():
        paths.append(src_dir)

    for path in paths:
        path_str = str(path)
        if path_str in sys.path:
            sys.path.remove(path_str)
        sys.path.insert(0, path_str)
    return package_root
