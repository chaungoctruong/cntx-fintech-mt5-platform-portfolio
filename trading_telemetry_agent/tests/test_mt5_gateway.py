from __future__ import annotations

import unittest

from trading_telemetry_agent.mt5_gateway import load_mt5_module


class MT5GatewayTests(unittest.TestCase):
    def test_optional_mt5_import_is_safe_when_missing(self) -> None:
        module = load_mt5_module(required=False)

        self.assertTrue(module is None or hasattr(module, "positions_get"))


if __name__ == "__main__":
    unittest.main()
