from __future__ import annotations

import unittest
from collections import namedtuple
from pathlib import Path
from types import SimpleNamespace

from runner.app.shared.execution_bridge_logic import cancel_order, cancel_pending_orders, place_order
from runner.control_plane.client import resolve_runner_command
from runner.control_plane.service import RunnerControlPlaneService
from runner.mt5_adapter.base import MT5SlotSession
from runner.mt5_adapter.file_bridge import BridgeResponse
from runner.mt5_adapter.worker_managed import WorkerManagedMT5Adapter
from runner.schemas.commands import AccountCredentials, CommandType, RunnerCommand


TradeResult = namedtuple("TradeResult", "retcode order deal comment")


class FakeMT5:
    TRADE_ACTION_DEAL = 1
    TRADE_ACTION_PENDING = 5
    ORDER_TYPE_BUY = 0
    ORDER_TYPE_SELL = 1
    ORDER_TYPE_BUY_LIMIT = 2
    ORDER_TYPE_SELL_LIMIT = 3
    ORDER_TIME_GTC = 0
    ORDER_FILLING_FOK = 0
    ORDER_FILLING_IOC = 1
    ORDER_FILLING_RETURN = 2
    TRADE_RETCODE_PLACED = 10008
    TRADE_RETCODE_DONE = 10009
    TRADE_RETCODE_DONE_PARTIAL = 10010
    TRADE_RETCODE_INVALID_STOPS = 10016
    TRADE_RETCODE_MARKET_CLOSED = 10018
    TRADE_ACTION_REMOVE = 8
    SYMBOL_ORDER_LIMIT = 2

    def __init__(
        self,
        *,
        ask: float = 2400.0,
        bid: float = 2399.5,
        retcode: int = 10008,
        comment: str = "ok",
    ) -> None:
        self.ask = ask
        self.bid = bid
        self.retcode = retcode
        self.comment = comment
        self.sent: list[dict] = []
        self.pending_order = SimpleNamespace(ticket=987654, order=987654, symbol="XAUUSDm", magic=123456)

    def symbol_select(self, symbol: str, enabled: bool) -> bool:
        return True

    def symbol_info_tick(self, symbol: str):
        return SimpleNamespace(ask=self.ask, bid=self.bid)

    def symbol_info(self, symbol: str):
        return SimpleNamespace(
            filling_mode=2,
            point=0.01,
            digits=3,
            trade_stops_level=50,
            trade_freeze_level=0,
            order_mode=self.SYMBOL_ORDER_LIMIT,
        )

    def order_send(self, request: dict):
        self.sent.append(dict(request))
        return TradeResult(self.retcode, 987654, 0, self.comment)

    def orders_get(self, ticket: int | None = None):
        if ticket in (None, self.pending_order.ticket):
            return [self.pending_order]
        return []

    def last_error(self):
        return (0, "ok")


def _base_payload(**overrides):
    payload = {
        "symbol": "XAUUSDm",
        "side": "buy",
        "volume": 0.01,
        "magic": 123456,
        "command_id": "cmd-limit-1",
        "entry_type": "limit",
        "order_type": "BUY_LIMIT",
        "pending_order": True,
        "entry_price": 2397.5,
        "limit_price": 2397.5,
        "price": 2397.5,
        "stop_loss": 2395.0,
        "take_profit": 2410.0,
        "sl_price": 2395.0,
        "tp_price": 2410.0,
        "sl": 2.5,
        "tp": 12.5,
    }
    payload.update(overrides)
    return payload


class PendingLimitOrderTests(unittest.TestCase):
    def test_runner_command_parse_preserves_nested_dca_limit_request(self) -> None:
        request = _base_payload()
        command = resolve_runner_command(
            {
                "command_type": "PLACE_ORDER",
                "command_id": "cmd-limit-1",
                "account": {"account_id": "acct-1"},
                "deployment_id": "dep-1",
                "runner_id": "runner-win-03",
                "payload": {"request": request},
            }
        )

        parsed = command.payload["request"]
        self.assertEqual(parsed["entry_type"], "limit")
        self.assertTrue(parsed["pending_order"])
        self.assertEqual(parsed["limit_price"], 2397.5)

    def test_buy_limit_uses_trade_action_pending_and_buy_limit_type(self) -> None:
        mt5 = FakeMT5(retcode=10008)

        accepted, reason, result = place_order(mt5, _base_payload())

        self.assertTrue(accepted, reason)
        self.assertEqual(len(mt5.sent), 1)
        request = mt5.sent[0]
        self.assertEqual(request["action"], mt5.TRADE_ACTION_PENDING)
        self.assertEqual(request["type"], mt5.ORDER_TYPE_BUY_LIMIT)
        self.assertEqual(request["price"], 2397.5)
        self.assertEqual(request["sl"], 2395.0)
        self.assertEqual(request["tp"], 2410.0)
        self.assertEqual(request["type_time"], mt5.ORDER_TIME_GTC)
        self.assertNotIn("type_filling", request)
        self.assertEqual(result["entry_type"], "limit")
        self.assertEqual(result["order_type"], "BUY_LIMIT")
        self.assertTrue(result["pending_order"])
        self.assertEqual(result["limit_price"], 2397.5)
        self.assertEqual(result["order"], 987654)
        self.assertEqual(result["retcode"], 10008)

    def test_pending_limit_done_retcode_with_order_ticket_is_pending_accepted(self) -> None:
        mt5 = FakeMT5(retcode=10009)

        accepted, reason, result = place_order(mt5, _base_payload())

        self.assertTrue(accepted, reason)
        self.assertEqual(len(mt5.sent), 1)
        self.assertEqual(mt5.sent[0]["action"], mt5.TRADE_ACTION_PENDING)
        self.assertEqual(result["retcode"], 10009)
        self.assertEqual(result["order"], 987654)
        self.assertEqual(result["execution_status"], "PENDING_ACCEPTED")

    def test_market_closed_retcode_maps_to_product_error_code(self) -> None:
        mt5 = FakeMT5(retcode=10018, comment="Market closed")

        accepted, reason, result = place_order(mt5, _base_payload())

        self.assertFalse(accepted)
        self.assertEqual(reason, "market_closed")
        self.assertEqual(result["reason"], "market_closed")
        self.assertEqual(result["error_code"], "market_closed")
        self.assertEqual(result["error"], "Market closed")
        self.assertEqual(result["retcode"], 10018)
        self.assertEqual(result["retcode_name"], "TRADE_RETCODE_MARKET_CLOSED")

    def test_invalid_stops_retcode_maps_to_product_error_code(self) -> None:
        mt5 = FakeMT5(retcode=10016, comment="Invalid stops")

        accepted, reason, result = place_order(mt5, _base_payload())

        self.assertFalse(accepted)
        self.assertEqual(reason, "invalid_stop_distance")
        self.assertEqual(result["error_code"], "invalid_stop_distance")

    def test_sell_limit_uses_trade_action_pending_and_sell_limit_type(self) -> None:
        mt5 = FakeMT5(retcode=10008)
        payload = _base_payload(
            side="sell",
            order_type="SELL_LIMIT",
            entry_price=2402.0,
            limit_price=2402.0,
            price=2402.0,
            stop_loss=2405.0,
            take_profit=2390.0,
            sl_price=2405.0,
            tp_price=2390.0,
        )

        accepted, reason, result = place_order(mt5, payload)

        self.assertTrue(accepted, reason)
        request = mt5.sent[0]
        self.assertEqual(request["action"], mt5.TRADE_ACTION_PENDING)
        self.assertEqual(request["type"], mt5.ORDER_TYPE_SELL_LIMIT)
        self.assertEqual(request["price"], 2402.0)
        self.assertEqual(result["order_type"], "SELL_LIMIT")

    def test_market_order_still_uses_trade_action_deal(self) -> None:
        mt5 = FakeMT5(retcode=10009)
        payload = {
            "symbol": "XAUUSDm",
            "side": "buy",
            "volume": 0.01,
            "magic": 123456,
            "command_id": "cmd-market-1",
        }

        accepted, reason, result = place_order(mt5, payload)

        self.assertTrue(accepted, reason)
        request = mt5.sent[0]
        self.assertEqual(request["action"], mt5.TRADE_ACTION_DEAL)
        self.assertEqual(request["type"], mt5.ORDER_TYPE_BUY)
        self.assertEqual(request["price"], mt5.ask)
        self.assertIn("type_filling", request)
        self.assertEqual(result["retcode"], 10009)

    def test_buy_market_contract_v3_price_distance_sl_tp(self) -> None:
        mt5 = FakeMT5(ask=4522.265, bid=4521.965, retcode=10009)
        payload = {
            "source": "tradingview",
            "runner_order_contract_version": 3,
            "sl_tp_unit": "price_distance",
            "legacy_sltp_aliases_unit": "price_distance",
            "legacy_sltp_aliases_are_distances": True,
            "symbol": "XAUUSDm",
            "side": "buy",
            "volume": 0.01,
            "magic": 123456,
            "command_id": "cmd-v3-buy-market",
            "entry_price": 4522.265,
            "sl_distance": 5,
            "tp_distance": 5,
        }

        accepted, reason, result = place_order(mt5, payload)

        self.assertTrue(accepted, reason)
        request = mt5.sent[0]
        self.assertEqual(request["action"], mt5.TRADE_ACTION_DEAL)
        self.assertEqual(request["type"], mt5.ORDER_TYPE_BUY)
        self.assertEqual(request["sl"], 4517.265)
        self.assertEqual(request["tp"], 4527.265)
        self.assertEqual(result["sl_tp_unit"], "price_distance")
        self.assertEqual(result["sl_distance"], 5)
        self.assertEqual(result["tp_distance"], 5)
        self.assertEqual(result["final_sl_abs"], 4517.265)
        self.assertEqual(result["final_tp_abs"], 4527.265)

    def test_sell_market_contract_v3_price_distance_sl_tp(self) -> None:
        mt5 = FakeMT5(ask=4531.770, bid=4531.470, retcode=10009)
        payload = {
            "source": "tradingview",
            "runner_order_contract_version": 3,
            "sl_tp_unit": "price_distance",
            "legacy_sltp_aliases_unit": "price_distance",
            "legacy_sltp_aliases_are_distances": True,
            "symbol": "XAUUSDm",
            "side": "sell",
            "volume": 0.01,
            "magic": 123456,
            "command_id": "cmd-v3-sell-market",
            "entry_price": 4531.470,
            "sl_distance": 5,
            "tp_distance": 5,
        }

        accepted, reason, result = place_order(mt5, payload)

        self.assertTrue(accepted, reason)
        request = mt5.sent[0]
        self.assertEqual(request["action"], mt5.TRADE_ACTION_DEAL)
        self.assertEqual(request["type"], mt5.ORDER_TYPE_SELL)
        self.assertEqual(request["sl"], 4536.470)
        self.assertEqual(request["tp"], 4526.470)
        self.assertEqual(result["final_sl_abs"], 4536.470)
        self.assertEqual(result["final_tp_abs"], 4526.470)

    def test_buy_limit_contract_v3_price_distance_sl_tp(self) -> None:
        mt5 = FakeMT5(ask=4522.265, bid=4521.965, retcode=10008)
        payload = _base_payload(
            source="tradingview",
            runner_order_contract_version=3,
            sl_tp_unit="price_distance",
            legacy_sltp_aliases_unit="price_distance",
            legacy_sltp_aliases_are_distances=True,
            command_id="cmd-v3-buy-limit",
            limit_price=4519.765,
            price=4519.765,
            entry_price=4519.765,
            sl_distance=2.5,
            tp_distance=7.5,
            stop_loss="",
            take_profit="",
            sl_price="",
            tp_price="",
            sl="",
            tp="",
        )

        accepted, reason, result = place_order(mt5, payload)

        self.assertTrue(accepted, reason)
        self.assertEqual(len(mt5.sent), 1)
        request = mt5.sent[0]
        self.assertEqual(request["action"], mt5.TRADE_ACTION_PENDING)
        self.assertEqual(request["type"], mt5.ORDER_TYPE_BUY_LIMIT)
        self.assertEqual(request["price"], 4519.765)
        self.assertEqual(request["sl"], 4517.265)
        self.assertEqual(request["tp"], 4527.265)
        self.assertEqual(result["retcode"], 10008)
        self.assertEqual(result["retcode_name"], "TRADE_RETCODE_PLACED")

    def test_sell_limit_contract_v3_price_distance_sl_tp(self) -> None:
        mt5 = FakeMT5(ask=4531.770, bid=4531.470, retcode=10008)
        payload = _base_payload(
            source="tradingview",
            runner_order_contract_version=3,
            sl_tp_unit="price_distance",
            legacy_sltp_aliases_unit="price_distance",
            legacy_sltp_aliases_are_distances=True,
            side="sell",
            order_type="SELL_LIMIT",
            command_id="cmd-v3-sell-limit",
            limit_price=4533.970,
            price=4533.970,
            entry_price=4533.970,
            sl_distance=2.5,
            tp_distance=7.5,
            stop_loss="",
            take_profit="",
            sl_price="",
            tp_price="",
            sl="",
            tp="",
        )

        accepted, reason, result = place_order(mt5, payload)

        self.assertTrue(accepted, reason)
        request = mt5.sent[0]
        self.assertEqual(request["action"], mt5.TRADE_ACTION_PENDING)
        self.assertEqual(request["type"], mt5.ORDER_TYPE_SELL_LIMIT)
        self.assertEqual(request["price"], 4533.970)
        self.assertEqual(request["sl"], 4536.470)
        self.assertEqual(request["tp"], 4526.470)
        self.assertEqual(result["final_sl_abs"], 4536.470)
        self.assertEqual(result["final_tp_abs"], 4526.470)

    def test_pending_limit_without_limit_or_entry_price_rejects_without_market_fallback(self) -> None:
        mt5 = FakeMT5(retcode=10008)
        payload = _base_payload(limit_price="", entry_price="", price="")

        accepted, reason, result = place_order(mt5, payload)

        self.assertFalse(accepted)
        self.assertEqual(reason, "missing_limit_price")
        self.assertEqual(mt5.sent, [])
        self.assertTrue(result["pending_order"])
        self.assertEqual(result["order_type"], "BUY_LIMIT")
        self.assertEqual(result["error"], "missing_limit_price")

    def test_contract_v3_sl_price_alias_is_distance_not_absolute(self) -> None:
        mt5 = FakeMT5(ask=4522.265, bid=4521.965, retcode=10009)
        payload = {
            "source": "tradingview",
            "runner_order_contract_version": 3,
            "sl_tp_unit": "price_distance",
            "legacy_sltp_aliases_unit": "price_distance",
            "legacy_sltp_aliases_are_distances": True,
            "symbol": "XAUUSDm",
            "side": "buy",
            "volume": 0.01,
            "magic": 123456,
            "command_id": "cmd-v3-legacy-alias",
            "entry_price": 4522.265,
            "sl_price": 5,
            "tp_price": 5,
        }

        accepted, reason, result = place_order(mt5, payload)

        self.assertTrue(accepted, reason)
        request = mt5.sent[0]
        self.assertNotEqual(request["sl"], 5.0)
        self.assertNotEqual(request["tp"], 5.0)
        self.assertEqual(request["sl"], 4517.265)
        self.assertEqual(request["tp"], 4527.265)
        self.assertEqual(result["sl_distance"], 5)
        self.assertEqual(result["tp_distance"], 5)

    def test_cancel_order_sends_trade_action_remove(self) -> None:
        mt5 = FakeMT5(retcode=10009)
        payload = {
            "command_id": "cmd-cancel-1",
            "order": 987654,
            "symbol": "XAUUSDm",
            "magic": 123456,
        }

        accepted, reason, result = cancel_order(mt5, payload)

        self.assertTrue(accepted, reason)
        self.assertEqual(len(mt5.sent), 1)
        request = mt5.sent[0]
        self.assertEqual(request["action"], mt5.TRADE_ACTION_REMOVE)
        self.assertEqual(request["order"], 987654)
        self.assertEqual(request["symbol"], "XAUUSDm")
        self.assertEqual(result["execution_status"], "CANCELLED")
        self.assertTrue(result["pending_order"])

    def test_cancel_all_pending_by_magic_sends_trade_action_remove(self) -> None:
        mt5 = FakeMT5(retcode=10009)
        payload = {
            "command_type": "CANCEL_ALL_PENDING_BY_MAGIC",
            "command_id": "cmd-cancel-all-1",
            "magic": 123456,
        }

        accepted, reason, result = cancel_pending_orders(mt5, payload)

        self.assertTrue(accepted, reason)
        self.assertEqual(result["execution_status"], "CANCELLED")
        self.assertEqual(result["matched_count"], 1)
        self.assertEqual(result["cancelled_count"], 1)
        self.assertEqual(len(mt5.sent), 1)
        self.assertEqual(mt5.sent[0]["action"], mt5.TRADE_ACTION_REMOVE)
        self.assertEqual(mt5.sent[0]["order"], 987654)

    def test_cancel_pending_by_symbol_requires_symbol(self) -> None:
        mt5 = FakeMT5(retcode=10009)
        payload = {
            "command_type": "CANCEL_PENDING_BY_SYMBOL_ACCOUNT",
            "command_id": "cmd-cancel-symbol-1",
        }

        accepted, reason, result = cancel_pending_orders(mt5, payload)

        self.assertFalse(accepted)
        self.assertEqual(reason, "missing_symbol")
        self.assertEqual(result, {})
        self.assertEqual(mt5.sent, [])

    def test_command_delivery_payload_keeps_pending_limit_result_fields(self) -> None:
        service = RunnerControlPlaneService.__new__(RunnerControlPlaneService)
        service._env = SimpleNamespace(node_id="runner-win-03")
        command = RunnerCommand(
            command_type=CommandType.PLACE_ORDER,
            command_id="cmd-limit-1",
            trace_id="trace-limit-1",
            account=AccountCredentials(account_id="acct-1"),
            deployment_id="dep-1",
        )

        payload = service._delivery_payload(
            command,
            result={
                "accepted": True,
                "entry_type": "limit",
                "order_type": "BUY_LIMIT",
                "pending_order": True,
                "limit_price": 2397.5,
                "order": 987654,
                "retcode": 10008,
                "slot_id": "slot-01",
            },
        )

        self.assertTrue(payload["accepted"])
        self.assertEqual(payload["entry_type"], "limit")
        self.assertEqual(payload["order_type"], "BUY_LIMIT")
        self.assertTrue(payload["pending_order"])
        self.assertEqual(payload["limit_price"], 2397.5)
        self.assertEqual(payload["order"], 987654)
        self.assertEqual(payload["retcode"], 10008)

    def test_worker_managed_adapter_normalizes_ea_bridge_market_closed(self) -> None:
        class FakeBridge:
            def request(self, *args, **kwargs):
                return BridgeResponse(
                    accepted=False,
                    reason="order_send_failed",
                    payload={
                        "result": {"retcode": 10018, "comment": "Market closed"},
                        "retcode": 10018,
                    },
                )

        adapter = WorkerManagedMT5Adapter.__new__(WorkerManagedMT5Adapter)
        adapter._bridge = FakeBridge()
        session = MT5SlotSession(
            slot_id="slot_01",
            terminal_path="terminal64.exe",
            worker_pid=1234,
            account_id="acct-1",
            deployment_id="dep-1",
        )

        result = adapter.place_order(session, {"command_id": "cmd-market-closed", "symbol": "XAUUSDm"})

        self.assertFalse(result.accepted)
        self.assertEqual(result.reason, "market_closed")
        self.assertEqual(result.payload["reason"], "market_closed")
        self.assertEqual(result.payload["error_code"], "market_closed")

    def test_ea_bridge_source_contains_pending_limit_branch(self) -> None:
        source = Path("labs/ea_bridge_minimal/mql5/Experts/CNTX/CNTX_EABridge_Lab.mq5").read_text(
            encoding="utf-8",
            errors="ignore",
        )

        self.assertIn("TRADE_ACTION_PENDING", source)
        self.assertIn("ORDER_TYPE_BUY_LIMIT", source)
        self.assertIn("ORDER_TYPE_SELL_LIMIT", source)
        self.assertIn("missing_limit_price", source)
        self.assertIn("pending_limit_orders_not_supported", source)
        self.assertIn("CANCEL_ORDER", source)
        self.assertIn("CANCEL_ALL_PENDING_BY_MAGIC", source)
        self.assertIn("CANCEL_PENDING_BY_SYMBOL_ACCOUNT", source)
        self.assertIn("TRADE_ACTION_REMOVE", source)
        self.assertIn("OrdersSnapshotJson()", source)


if __name__ == "__main__":
    unittest.main()
