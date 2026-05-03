from __future__ import annotations

import unittest

from trading_telemetry import (
    derive_child_correlation_id,
    new_correlation_id,
    validate_correlation_id,
)


class CorrelationTests(unittest.TestCase):
    def test_new_correlation_id_is_not_empty(self) -> None:
        correlation_id = new_correlation_id("trade")

        self.assertTrue(correlation_id)
        self.assertTrue(correlation_id.startswith("trade_"))
        self.assertTrue(validate_correlation_id(correlation_id))

    def test_child_correlation_keeps_parent_prefix(self) -> None:
        parent_id = new_correlation_id("trade")
        child_id = derive_child_correlation_id(parent_id, "order_filled")

        self.assertTrue(child_id.startswith(parent_id))
        self.assertTrue(child_id.endswith(".order_filled"))
        self.assertTrue(validate_correlation_id(child_id))

    def test_invalid_correlation_fails(self) -> None:
        self.assertFalse(validate_correlation_id(""))
        self.assertFalse(validate_correlation_id("   "))
        self.assertFalse(validate_correlation_id("bad id with spaces"))


if __name__ == "__main__":
    unittest.main()
