from __future__ import annotations

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from runner.app.worker.bot_runner.strategy import _resolve_strategy_symbol


class BotRunnerStrategySymbolTests(unittest.TestCase):
    def test_resolve_strategy_symbol_uses_bootstrap_resource_hints(self) -> None:
        with TemporaryDirectory() as tmpdir:
            package_root = Path(tmpdir)
            app_dir = package_root / "app"
            app_dir.mkdir()
            (app_dir / "bootstrap.py").write_text(
                'RESOURCE_HINTS = {"symbols": ["XAUUSD"], "poll_seconds": 2.0}\n',
                encoding="utf-8",
            )

            symbol, source = _resolve_strategy_symbol({}, package_root)

        self.assertEqual(symbol, "XAUUSD")
        self.assertEqual(source, "bootstrap.resource_hints.symbols")

    def test_resolve_strategy_symbol_prefers_job_symbol(self) -> None:
        with TemporaryDirectory() as tmpdir:
            package_root = Path(tmpdir)
            app_dir = package_root / "app"
            app_dir.mkdir()
            (app_dir / "bootstrap.py").write_text(
                'RESOURCE_HINTS = {"symbols": ["XAUUSD"]}\n',
                encoding="utf-8",
            )

            symbol, source = _resolve_strategy_symbol({"symbol": "EURUSD"}, package_root)

        self.assertEqual(symbol, "EURUSD")
        self.assertEqual(source, "job.symbol")


if __name__ == "__main__":
    unittest.main()
