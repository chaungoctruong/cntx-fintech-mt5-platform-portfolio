from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from runner.control_plane.idempotency import FileBackedIdempotencyStore


class ControlPlaneEventStoreTests(unittest.TestCase):
    def test_prune_removes_only_published_old_records(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = FileBackedIdempotencyStore(Path(tmp), "events")
            store.put("published-old", {"published": True, "updated_at": 100.0})
            store.put("pending-old", {"published": False, "updated_at": 100.0})
            store.put("published-new", {"published": True, "updated_at": 990.0})

            deleted = store.prune(max_age_sec=100.0, published_only=True, now=1000.0)

            self.assertEqual(deleted, 1)
            self.assertIsNone(store.get("published-old"))
            self.assertIsNotNone(store.get("pending-old"))
            self.assertIsNotNone(store.get("published-new"))

    def test_prune_caps_published_records_by_oldest_first(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = FileBackedIdempotencyStore(Path(tmp), "events")
            for index in range(5):
                store.put(f"published-{index}", {"published": True, "updated_at": float(index)})
            store.put("pending-ancient", {"published": False, "updated_at": 0.0})

            deleted = store.prune(max_records=2, published_only=True, now=1000.0)

            self.assertEqual(deleted, 3)
            self.assertIsNone(store.get("published-0"))
            self.assertIsNone(store.get("published-1"))
            self.assertIsNone(store.get("published-2"))
            self.assertIsNotNone(store.get("published-3"))
            self.assertIsNotNone(store.get("published-4"))
            self.assertIsNotNone(store.get("pending-ancient"))


if __name__ == "__main__":
    unittest.main()
