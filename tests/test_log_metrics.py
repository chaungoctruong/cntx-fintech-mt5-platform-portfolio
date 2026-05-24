from __future__ import annotations

import unittest
from unittest.mock import patch

from runner.models.slot_runtime import SlotRuntimeRecord, SlotState
from runner.monitoring.log_metrics import LogMetricsCollector


class LogMetricsDuplicateTerminalTests(unittest.TestCase):
    def test_ignores_stale_duplicate_metadata_without_terminal_path(self) -> None:
        record = SlotRuntimeRecord(
            slot_id="slot_01",
            runner_id="runner-win-01",
            runner_profile="normal",
            state=SlotState.READY,
            terminal_path="",
            metadata={"duplicate_terminal_pids": [111, 222]},
        )

        counts = LogMetricsCollector().collect([record])

        self.assertEqual(counts["duplicate_terminal_slots"], 0)

    def test_counts_live_duplicate_terminal_processes(self) -> None:
        record = SlotRuntimeRecord(
            slot_id="slot_02",
            runner_id="runner-win-01",
            runner_profile="normal",
            state=SlotState.ACTIVE,
            terminal_path=r"C:\cntx-labs\engineer\slots\slot_02\terminal64.exe",
        )

        with patch("runner.monitoring.log_metrics.terminal_pids_for_path", return_value=[111, 222]):
            counts = LogMetricsCollector().collect([record])

        self.assertEqual(counts["duplicate_terminal_slots"], 1)


if __name__ == "__main__":
    unittest.main()
