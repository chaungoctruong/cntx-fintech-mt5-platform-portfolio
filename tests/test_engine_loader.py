from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

from runner.app.engine_loader import get_engine_src_path


class EngineLoaderTest(unittest.TestCase):
    def test_display_name_can_resolve_via_package_dir_alias(self) -> None:
        old_root = os.environ.get("BOT_TRADING_ROOT")
        try:
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                package = root / "backend-signal-bot"
                package.mkdir()
                os.environ["BOT_TRADING_ROOT"] = str(root)

                resolved = get_engine_src_path("Backend Signal Bot", aliases=["backend-signal-bot"])

                self.assertEqual(package.resolve(), resolved)
        finally:
            if old_root is None:
                os.environ.pop("BOT_TRADING_ROOT", None)
            else:
                os.environ["BOT_TRADING_ROOT"] = old_root

    def test_display_name_slug_fallback_resolves_package(self) -> None:
        old_root = os.environ.get("BOT_TRADING_ROOT")
        try:
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                package = root / "gold-signal-bot"
                package.mkdir()
                os.environ["BOT_TRADING_ROOT"] = str(root)

                resolved = get_engine_src_path("Gold Signal Bot")

                self.assertEqual(package.resolve(), resolved)
        finally:
            if old_root is None:
                os.environ.pop("BOT_TRADING_ROOT", None)
            else:
                os.environ["BOT_TRADING_ROOT"] = old_root


if __name__ == "__main__":
    unittest.main()
