from __future__ import annotations

import json
import logging
import os
import time
import unittest
from collections import namedtuple
from unittest.mock import patch

import runner.app.worker.bot_runner.execution_bridge as bridge_module
from tests.test_support import runner_test_env


class FakeMT5:
    ORDER_TYPE_BUY = 0
    ORDER_TYPE_SELL = 1
    ORDER_FILLING_IOC = 1
    ORDER_TIME_GTC = 0
    TRADE_ACTION_DEAL = 1
    TRADE_ACTION_SLTP = 6
    TRADE_RETCODE_DONE = 10009
    TRADE_RETCODE_PLACED = 10008
    TRADE_RETCODE_DONE_PARTIAL = 10010

    def __init__(self) -> None:
        self._positions: list[dict] = []
        self._orders: list[dict] = []
        self._ticket = 1000
        self._tick = namedtuple("Tick", "ask bid")(1.2345, 1.2340)
        self._terminal = namedtuple("Terminal", "connected company")(
            True,
            "MetaQuotes",
        )
        self._account = namedtuple("Account", "login server balance")(1001, "Exness-MT5", 1234.5)

    def terminal_info(self):
        return self._terminal

    def account_info(self):
        return self._account

    def positions_get(self, ticket=None):
        Position = namedtuple("Position", "ticket position symbol volume type")
        rows = self._positions
        if ticket is not None:
            rows = [item for item in rows if int(item["position"]) == int(ticket)]
        return [Position(**item) for item in rows]

    def orders_get(self):
        Order = namedtuple("Order", "ticket symbol volume type price sl tp comment")
        return [Order(**item) for item in self._orders]

    def symbol_info_tick(self, symbol):
        return self._tick

    def symbol_select(self, symbol, enabled):
        return True

    def order_send(self, request):
        Result = namedtuple("Result", "retcode comment order")
        action = int(request.get("action") or 0)
        if action == self.TRADE_ACTION_SLTP:
            target = int(request.get("position") or 0)
            for bucket in (self._orders, self._positions):
                for item in bucket:
                    item_id = int(item.get("ticket") or item.get("position") or 0)
                    if item_id == target:
                        item["sl"] = float(request.get("sl") or 0.0)
                        item["tp"] = float(request.get("tp") or 0.0)
            return Result(self.TRADE_RETCODE_DONE, "modified", target)

        position = int(request.get("position") or 0)
        if position > 0:
            self._orders = [item for item in self._orders if int(item["ticket"]) != position]
            self._positions = [item for item in self._positions if int(item["position"]) != position]
            return Result(self.TRADE_RETCODE_DONE, "closed", position)

        self._ticket += 1
        ticket = self._ticket
        order_type = int(request.get("type") or 0)
        order = {
            "ticket": ticket,
            "symbol": str(request.get("symbol") or ""),
            "volume": float(request.get("volume") or 0.0),
            "type": order_type,
            "price": float(request.get("price") or 0.0),
            "sl": float(request.get("sl") or 0.0),
            "tp": float(request.get("tp") or 0.0),
            "comment": str(request.get("comment") or ""),
        }
        self._orders.append(dict(order))
        self._positions.append(
            {
                "ticket": ticket,
                "position": ticket,
                "symbol": order["symbol"],
                "volume": order["volume"],
                "type": order["type"],
            }
        )
        return Result(self.TRADE_RETCODE_DONE, "done", ticket)

    def last_error(self):
        return (0, "OK")


class WorkerExecutionBridgeTests(unittest.TestCase):
    def _write_request(self, env, slot_id: str, request_id: str, command_type: str, payload: dict) -> None:
        req_dir = env.execution_requests_dir(slot_id)
        req_dir.mkdir(parents=True, exist_ok=True)
        (req_dir / f"{request_id}.json").write_text(
            json.dumps(
                {
                    "request_id": request_id,
                    "slot_id": slot_id,
                    "command_type": command_type,
                    "payload": payload,
                    "created_at": 1.0,
                }
            ),
            encoding="utf-8",
        )

    def test_process_once_handles_sync_and_place_order(self) -> None:
        with runner_test_env() as (env, _root):
            bridge = bridge_module.WorkerExecutionBridge(env, "slot_01", "acc-01", logging.getLogger("worker-bridge-test"))
            fake_mt5 = FakeMT5()

            self._write_request(env, "slot_01", "sync-1", "SYNC_STATE", {})
            self._write_request(
                env,
                "slot_01",
                "place-1",
                "PLACE_ORDER",
                {"symbol": "EURUSD", "volume": 0.1, "type": "buy", "sl": 1.22, "tp": 1.25},
            )

            with patch.object(bridge_module, "mt5", fake_mt5):
                processed = bridge.process_once()

            self.assertEqual(processed, 2)

            sync_response = json.loads((env.execution_responses_dir("slot_01") / "sync-1.json").read_text(encoding="utf-8"))
            place_response = json.loads((env.execution_responses_dir("slot_01") / "place-1.json").read_text(encoding="utf-8"))
            snapshot = json.loads((env.execution_snapshots_dir() / "slot_01.json").read_text(encoding="utf-8"))

            self.assertTrue(sync_response["accepted"])
            self.assertTrue(place_response["accepted"])
            self.assertEqual(len(snapshot["positions"]), 1)
            self.assertEqual(len(snapshot["orders"]), 1)
            self.assertEqual(snapshot["last_execution"]["command_type"], "PLACE_ORDER")
            self.assertEqual(snapshot["last_execution"]["event_type"], "ORDER_FILLED")
            self.assertTrue(snapshot["bridge_available"])
            self.assertTrue(snapshot["slot_adapter_ready"])

    def test_sync_state_fails_closed_when_mt5_not_ready(self) -> None:
        with runner_test_env() as (env, _root):
            bridge = bridge_module.WorkerExecutionBridge(env, "slot_01", "acc-01", logging.getLogger("worker-bridge-test"))

            class NoTerminalMT5:
                def terminal_info(self):
                    return None

            self._write_request(env, "slot_01", "sync-2", "SYNC_STATE", {})

            with patch.object(bridge_module, "mt5", NoTerminalMT5()):
                processed = bridge.process_once()

            self.assertEqual(processed, 1)
            response = json.loads((env.execution_responses_dir("slot_01") / "sync-2.json").read_text(encoding="utf-8"))
            snapshot = json.loads((env.execution_snapshots_dir() / "slot_01.json").read_text(encoding="utf-8"))
            self.assertFalse(response["accepted"])
            self.assertEqual(response["reason"], "terminal_info_unavailable")
            self.assertFalse(snapshot["bridge_available"])
            self.assertFalse(snapshot["slot_adapter_ready"])

    def test_refresh_snapshot_writes_liveness_without_requests(self) -> None:
        with runner_test_env() as (env, _root):
            bridge = bridge_module.WorkerExecutionBridge(env, "slot_01", "acc-01", logging.getLogger("worker-bridge-test"))
            fake_mt5 = FakeMT5()

            with patch.object(bridge_module, "mt5", fake_mt5):
                self.assertTrue(bridge.refresh_snapshot())
                first = json.loads((env.execution_snapshots_dir() / "slot_01.json").read_text(encoding="utf-8"))
                time.sleep(0.01)
                self.assertTrue(bridge.refresh_snapshot())
                second = json.loads((env.execution_snapshots_dir() / "slot_01.json").read_text(encoding="utf-8"))

            self.assertTrue(first["terminal_running"])
            self.assertTrue(second["terminal_running"])
            self.assertGreater(second["updated_at"], first["updated_at"])
            self.assertEqual(second["positions"], [])
            self.assertEqual(second["orders"], [])

    def test_process_once_recovers_stale_processing_request(self) -> None:
        with runner_test_env() as (env, _root):
            bridge = bridge_module.WorkerExecutionBridge(env, "slot_01", "acc-01", logging.getLogger("worker-bridge-test"))
            fake_mt5 = FakeMT5()
            processing = env.execution_requests_dir("slot_01") / "place-stale.processing"
            processing.write_text(
                json.dumps(
                    {
                        "request_id": "place-stale",
                        "slot_id": "slot_01",
                        "command_type": "PLACE_ORDER",
                        "payload": {"symbol": "EURUSD", "volume": 0.1, "type": "buy"},
                        "created_at": time.time() - 120.0,
                        "expires_at": time.time() + 60.0,
                    }
                ),
                encoding="utf-8",
            )
            stale_time = time.time() - 120.0
            os.utime(processing, (stale_time, stale_time))

            with patch.object(bridge_module, "mt5", fake_mt5):
                processed = bridge.process_once()

            self.assertEqual(processed, 1)
            response = json.loads((env.execution_responses_dir("slot_01") / "place-stale.json").read_text(encoding="utf-8"))
            self.assertTrue(response["accepted"])

    def test_process_once_rejects_expired_request_without_order_send(self) -> None:
        with runner_test_env() as (env, _root):
            bridge = bridge_module.WorkerExecutionBridge(env, "slot_01", "acc-01", logging.getLogger("worker-bridge-test"))
            fake_mt5 = FakeMT5()
            self._write_request(
                env,
                "slot_01",
                "place-expired",
                "PLACE_ORDER",
                {"symbol": "EURUSD", "volume": 0.1, "type": "buy"},
            )
            request_path = env.execution_requests_dir("slot_01") / "place-expired.json"
            raw = json.loads(request_path.read_text(encoding="utf-8"))
            raw["expires_at"] = time.time() - 1.0
            request_path.write_text(json.dumps(raw), encoding="utf-8")

            with patch.object(bridge_module, "mt5", fake_mt5):
                processed = bridge.process_once()

            self.assertEqual(processed, 1)
            response = json.loads((env.execution_responses_dir("slot_01") / "place-expired.json").read_text(encoding="utf-8"))
            snapshot = json.loads((env.execution_snapshots_dir() / "slot_01.json").read_text(encoding="utf-8"))
            self.assertFalse(response["accepted"])
            self.assertEqual(response["reason"], "bridge_request_expired")
            self.assertEqual(snapshot["last_execution"]["reason"], "bridge_request_expired")
            self.assertEqual(fake_mt5._orders, [])


if __name__ == "__main__":
    unittest.main()
