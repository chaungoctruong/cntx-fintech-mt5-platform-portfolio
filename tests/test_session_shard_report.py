from __future__ import annotations

import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

from runner.app.session_shard_report import build_report


class SessionShardReportTests(unittest.TestCase):
    def test_build_report_aggregates_shards_from_manifest(self) -> None:
        with TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            manifest_path = root / "session_shards.json"
            logs_dir = root / "logs"
            logs_dir.mkdir(parents=True, exist_ok=True)
            manifest_path.write_text(
                json.dumps(
                    {
                        "default_shard": "session-2-a",
                        "shards": [
                            {
                                "name": "session-2-a",
                                "target_session_id": 2,
                                "slot_ids": ["slot_01", "slot_02"],
                            },
                            {
                                "name": "session-3-a",
                                "target_session_id": 3,
                                "slot_ids": ["slot_03", "slot_04", "slot_05"],
                            },
                        ],
                    }
                ),
                encoding="utf-8",
            )
            (logs_dir / "warm_pool_report.session-2-a.json").write_text(
                json.dumps({"running_slots": 2, "missing_slots": [], "out_of_policy_slots": [], "target_session_id": 2}),
                encoding="utf-8",
            )
            (logs_dir / "warm_pool_report.session-3-a.json").write_text(
                json.dumps({"running_slots": 2, "missing_slots": ["slot_05"], "out_of_policy_slots": [], "target_session_id": 3}),
                encoding="utf-8",
            )

            with mock.patch("runner.app.session_shard_report.LOGS_ROOT", logs_dir):
                payload = build_report(str(manifest_path))

        self.assertEqual(payload["total_shards"], 2)
        self.assertEqual(payload["total_expected_slots"], 5)
        self.assertEqual(payload["total_running_slots"], 4)
        self.assertEqual(payload["total_missing_slots"], 1)
        self.assertEqual(payload["missing_slots"], ["slot_05"])
        self.assertFalse(payload["all_healthy"])
        self.assertEqual(payload["shards"][0]["running_slots"], 2)
        self.assertEqual(payload["shards"][1]["missing_slots"], ["slot_05"])


if __name__ == "__main__":
    unittest.main()
