from __future__ import annotations

import importlib.util
import threading
import time
import unittest
from types import SimpleNamespace

from runner.app.engine_loader import get_available_bot_codes, get_engine_src_path


def _canary_available() -> bool:
    return "mt5_runner_canary" in get_available_bot_codes()


@unittest.skipUnless(_canary_available(), "mt5_runner_canary package is not present in engineer/")
class MT5RunnerCanaryTests(unittest.TestCase):
    def test_canary_package_is_discoverable(self) -> None:
        self.assertIn("mt5_runner_canary", get_available_bot_codes())
        src = get_engine_src_path("mt5_runner_canary")
        self.assertTrue((src / "app" / "runner_impl.py").is_file())

    def test_canary_run_is_noop_and_stops_on_signal(self) -> None:
        src = get_engine_src_path("mt5_runner_canary")
        runner_path = src / "app" / "runner_impl.py"
        spec = importlib.util.spec_from_file_location("mt5_runner_canary_test_impl", runner_path)
        self.assertIsNotNone(spec)
        self.assertIsNotNone(spec.loader)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)

        stop_event = threading.Event()
        cfg = SimpleNamespace()
        ctx = SimpleNamespace(stop_event=stop_event, cfg=cfg, symbol="XAUUSD")
        thread = threading.Thread(target=module.run, args=(ctx,), daemon=True)

        thread.start()
        time.sleep(0.1)
        self.assertTrue(thread.is_alive())
        self.assertFalse(getattr(cfg, "execute_orders"))
        self.assertEqual(getattr(cfg, "max_positions"), 0)

        stop_event.set()
        thread.join(timeout=2.0)
        self.assertFalse(thread.is_alive())
        self.assertFalse(module.snapshot(ctx)["execute_orders"])


if __name__ == "__main__":
    unittest.main()

