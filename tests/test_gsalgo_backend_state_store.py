from __future__ import annotations

import json
import os
import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch


GSALGO_ROOT = Path(__file__).resolve().parents[1] / "bot-trading" / "GsAlgo"
if str(GSALGO_ROOT) not in sys.path:
    sys.path.insert(0, str(GSALGO_ROOT))

from app_config import StateConfig  # noqa: E402
from backend_state_store import BackendStateStore  # noqa: E402
from models import PendingEntry  # noqa: E402
from state_store_factory import build_state_store  # noqa: E402


class _FakeResponse:
    def __init__(self, payload: dict):
        self._payload = payload

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def read(self) -> bytes:
        return json.dumps(self._payload).encode("utf-8")


class BackendStateStoreTests(unittest.TestCase):
    def test_posts_operation_to_backend_without_secret_in_body(self) -> None:
        with patch.dict(os.environ, {"BACKEND_API_KEY": "unit-secret"}, clear=False):
            store = BackendStateStore(
                backend_url="https://backend.example",
                context={"runner_id": "runner-win-01", "account_id": "143"},
            )
            with patch("backend_state_store.request.urlopen", return_value=_FakeResponse({"ok": True, "exists": True})) as mocked:
                self.assertTrue(store.has_order_intent("intent-1"))

        req = mocked.call_args.args[0]
        body = req.data.decode("utf-8")
        self.assertEqual(req.full_url, "https://backend.example/api/v2/runner/bot-state/gsalgo")
        self.assertIn('"operation": "has_order_intent"', body)
        self.assertIn('"account_id": "143"', body)
        self.assertNotIn("unit-secret", body)
        self.assertEqual(req.headers["X-backend-api-key"], "unit-secret")

    def test_load_active_pending_entry_from_backend_payload(self) -> None:
        payload = {
            "ok": True,
            "data": {
                "pending_entry": {
                    "id": "pending-1",
                    "symbol": "XAUUSD.G",
                    "side": "BUY",
                    "volume": 0.03,
                    "signal_time": "2026-05-03T00:00:00+00:00",
                    "entry": 4615.0,
                    "sl": 4611.0,
                    "tp": 4621.0,
                    "reason": "unit",
                    "max_chase_points": 0.7,
                    "created_market_price": 4615.2,
                    "status": "WAITING",
                }
            },
        }
        store = BackendStateStore(backend_url="https://backend.example")
        with patch("backend_state_store.request.urlopen", return_value=_FakeResponse(payload)):
            pending = store.load_active_pending_entry("XAUUSD.G")

        self.assertIsInstance(pending, PendingEntry)
        assert pending is not None
        self.assertEqual(pending.id, "pending-1")
        self.assertEqual(pending.signal_time, datetime(2026, 5, 3, tzinfo=timezone.utc))

    def test_factory_uses_backend_api_mode_without_postgres_driver(self) -> None:
        config = StateConfig(
            mode="backend_api",
            backend_url="https://backend.example",
            runner_id="runner-win-01",
            account_id="143",
        )
        store = build_state_store(config)

        self.assertIsInstance(store, BackendStateStore)


if __name__ == "__main__":
    unittest.main()
