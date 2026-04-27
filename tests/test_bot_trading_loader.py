from __future__ import annotations

import importlib.util
import os
import sys
import threading
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from runner.app.engine_loader import add_engine_to_syspath, get_available_bot_codes, get_engine_src_path


class BotTradingLoaderTests(unittest.TestCase):
    def test_bot_trading_package_is_discoverable(self) -> None:
        with TemporaryDirectory() as tmpdir:
            bot_root = Path(tmpdir) / "bot-trading"
            package = bot_root / "sample_bot"
            (package / "app").mkdir(parents=True)
            (package / "app" / "bootstrap.py").write_text("BOT_ID = 'sample_bot'\n", encoding="utf-8")
            (package / "app" / "runner_impl.py").write_text("def run(ctx): pass\n", encoding="utf-8")

            with patch.dict(os.environ, {"BOT_TRADING_ROOT": str(bot_root)}, clear=False):
                self.assertEqual(get_available_bot_codes(), ["sample_bot"])
                self.assertEqual(get_engine_src_path("sample_bot"), package.resolve())

    def test_add_engine_to_syspath_prefers_package_src(self) -> None:
        with TemporaryDirectory() as tmpdir:
            bot_root = Path(tmpdir) / "bot-trading"
            package = bot_root / "sample_bot"
            (package / "app").mkdir(parents=True)
            (package / "src").mkdir()
            (package / "app" / "bootstrap.py").write_text("BOT_ID = 'sample_bot'\n", encoding="utf-8")
            (package / "app" / "runner_impl.py").write_text("def run(ctx): pass\n", encoding="utf-8")

            with patch.dict(os.environ, {"BOT_TRADING_ROOT": str(bot_root)}, clear=False):
                original = list(sys.path)
                try:
                    add_engine_to_syspath("sample_bot")
                    self.assertEqual(sys.path[0], str((package / "src").resolve()))
                    self.assertEqual(sys.path[1], str(package.resolve()))
                finally:
                    sys.path[:] = original

    def test_repo_gsalgo_adapter_has_runner_contract(self) -> None:
        src = get_engine_src_path("gsalgo_mt5_bot")
        runner_path = src / "app" / "runner_impl.py"
        self.assertTrue(runner_path.is_file())

        spec = importlib.util.spec_from_file_location("gsalgo_runner_impl_test", runner_path)
        self.assertIsNotNone(spec)
        self.assertIsNotNone(spec.loader)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)

        ctx = SimpleNamespace(
            stop_event=threading.Event(),
            symbol="XAUUSD",
            job={"account_id": "acc-01", "deployment_id": "dep-01", "symbol": "XAUUSD"},
        )

        self.assertTrue(callable(module.run))
        self.assertEqual(module.snapshot(ctx)["bot_id"], "gsalgo_mt5_bot")

    def test_temporary_runner_impl_stops_on_signal(self) -> None:
        with TemporaryDirectory() as tmpdir:
            bot_root = Path(tmpdir) / "bot-trading"
            package = bot_root / "sample_bot"
            (package / "app").mkdir(parents=True)
            (package / "app" / "bootstrap.py").write_text("BOT_ID = 'sample_bot'\n", encoding="utf-8")
            (package / "app" / "runner_impl.py").write_text(
                "def run(ctx):\n"
                "    while not ctx.stop_event.is_set():\n"
                "        ctx.stop_event.wait(0.05)\n",
                encoding="utf-8",
            )

            with patch.dict(os.environ, {"BOT_TRADING_ROOT": str(bot_root)}, clear=False):
                src = get_engine_src_path("sample_bot")
                runner_path = src / "app" / "runner_impl.py"
                spec = importlib.util.spec_from_file_location("sample_runner_impl_test", runner_path)
                self.assertIsNotNone(spec)
                self.assertIsNotNone(spec.loader)
                module = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(module)

                stop_event = threading.Event()
                ctx = SimpleNamespace(stop_event=stop_event)
                thread = threading.Thread(target=module.run, args=(ctx,), daemon=True)
                thread.start()
                time.sleep(0.1)
                self.assertTrue(thread.is_alive())

                stop_event.set()
                thread.join(timeout=2.0)
                self.assertFalse(thread.is_alive())


if __name__ == "__main__":
    unittest.main()
