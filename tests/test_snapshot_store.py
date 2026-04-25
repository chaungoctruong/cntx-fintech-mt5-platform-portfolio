from __future__ import annotations

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from runner.runtime_launcher.snapshot_store import (
    load_snapshot_envelope,
    peek_snapshot_metadata,
    save_snapshot_envelope,
    snapshot_key_for_job,
)


class SnapshotStoreTests(unittest.TestCase):
    def _job(self, *, deployment_id: str = "dep-01", bot_version: str = "1.0.0") -> dict:
        return {
            "profile_id": "acc-01",
            "account_id": "acc-01",
            "deployment_id": deployment_id,
            "strategy_id": "ema_smc",
            "bot_version": bot_version,
            "slot_id": "slot_01",
        }

    def test_snapshot_round_trip_preserves_metadata(self) -> None:
        with TemporaryDirectory() as tmpdir:
            envelope = save_snapshot_envelope(
                self._job(),
                {"positions": [{"ticket": 1}], "state": {"ema_cross": True}},
                reason="periodic",
                base_dir=tmpdir,
            )
            loaded = load_snapshot_envelope(self._job(), base_dir=tmpdir)

            self.assertIsNotNone(loaded)
            self.assertEqual(loaded.snapshot_key, envelope.snapshot_key)
            self.assertEqual(loaded.deployment_id, "dep-01")
            self.assertEqual(loaded.snapshot["state"]["ema_cross"], True)

    def test_snapshot_metadata_only_loads_for_compatible_job(self) -> None:
        with TemporaryDirectory() as tmpdir:
            save_snapshot_envelope(
                self._job(deployment_id="dep-01"),
                {"state": {"ema_cross": True}},
                reason="periodic",
                base_dir=tmpdir,
            )

            metadata = peek_snapshot_metadata(self._job(deployment_id="dep-01"), base_dir=tmpdir)
            mismatch = load_snapshot_envelope(self._job(deployment_id="dep-02"), base_dir=tmpdir)

            self.assertIsNotNone(metadata)
            self.assertEqual(metadata["deployment_id"], "dep-01")
            self.assertIsNone(mismatch)

    def test_snapshot_key_prefers_deployment_id(self) -> None:
        key = snapshot_key_for_job(self._job(deployment_id="dep-A"))
        self.assertEqual(key, "deployment_dep-A")


if __name__ == "__main__":
    unittest.main()
