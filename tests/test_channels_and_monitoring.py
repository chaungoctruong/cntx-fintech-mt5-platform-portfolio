from __future__ import annotations

import json
import time
import unittest
import urllib.request

from runner.command_channel.listener_api import CommandListenerAPI
from runner.command_channel.message_bridge import TCPMessageBridgeClient, TCPMessageBridgeServer
from runner.event_publisher.publisher import InMemoryEventPublisher
from runner.monitoring.heartbeat import HeartbeatAgent
from runner.mt5_adapter.base import MT5SlotSession
from runner.mt5_adapter.worker_managed import MockExecutionAdapter
from runner.schemas.events import EventType
from runner.state_sync.service import StateSyncService
from tests.test_support import build_command


class SequencedExecutionAdapter:
    def __init__(self) -> None:
        self.calls = 0

    def sync_state(self, session: MT5SlotSession) -> dict:
        self.calls += 1
        return {
            "terminal_running": True,
            "positions": [],
            "orders": [],
            "last_execution": {
                "execution_seq": 1,
                "trace_id": "trace-seq",
                "command_id": "cmd-seq",
                "command_type": "PLACE_ORDER",
                "event_type": "ORDER_FILLED",
                "accepted": True,
                "reason": "",
                "message": "Order filled by adapter",
                "payload": {"ticket": 101},
            },
        }


class SequencedSlotManager:
    def __init__(self, snapshots: list[dict]) -> None:
        self._snapshots = list(snapshots)
        self._index = 0

    def metrics_snapshot(self) -> dict:
        idx = min(self._index, len(self._snapshots) - 1)
        self._index += 1
        return dict(self._snapshots[idx])


class AsyncCapturePublisher:
    def __init__(self) -> None:
        self.events = []
        self.sync_calls = 0

    def publish(self, event) -> None:
        self.sync_calls += 1
        raise AssertionError("heartbeat agent should prefer publish_async when available")

    def publish_async(self, event) -> None:
        self.events.append(event)


class ChannelAndMonitoringTests(unittest.TestCase):
    def test_http_listener_forwards_command_over_tcp_bridge(self) -> None:
        received = []
        bridge = TCPMessageBridgeServer("127.0.0.1", 0, sink=lambda command: received.append(command))
        bridge.start()
        listener = CommandListenerAPI(
            "127.0.0.1",
            0,
            bridge_client=TCPMessageBridgeClient("127.0.0.1", bridge.port),
        )
        listener.start()
        try:
            command = build_command(account_id="acc-http", deployment_id="dep-http")
            body = json.dumps(command.to_payload()).encode("utf-8")
            request = urllib.request.Request(
                f"http://127.0.0.1:{listener.port}/commands",
                data=body,
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(request, timeout=5) as response:
                payload = json.loads(response.read().decode("utf-8"))
                self.assertEqual(response.status, 202)
                self.assertTrue(payload["ok"])
            for _ in range(20):
                if received:
                    break
                time.sleep(0.05)
            self.assertEqual(len(received), 1)
            self.assertEqual(received[0].account_id, "acc-http")
        finally:
            listener.stop()
            bridge.stop()

    def test_state_sync_publishes_snapshot_and_heartbeat(self) -> None:
        publisher = InMemoryEventPublisher()
        adapter = MockExecutionAdapter()
        service = StateSyncService(publisher, adapter, poll_sec=1.0, runner_id="node-sync")
        session = MT5SlotSession(
            slot_id="slot_01",
            terminal_path="C:/mock/slot_01/terminal64.exe",
            worker_pid=1234,
            account_id="acc-sync",
            deployment_id="dep-sync",
            binding_snapshot={"login": "1001", "server": "Exness-MT5"},
        )
        adapter.sessions[session.slot_id] = session
        service.watch_slot(session)
        service.start()
        try:
            time.sleep(1.2)
        finally:
            service.stop()
        event_types = [event.event_type for event in publisher.events]
        self.assertIn(EventType.POSITION_UPDATED, event_types)
        self.assertIn(EventType.HEARTBEAT, event_types)

    def test_state_sync_publishes_execution_event_and_runtime_log(self) -> None:
        publisher = InMemoryEventPublisher()
        adapter = SequencedExecutionAdapter()
        service = StateSyncService(publisher, adapter, poll_sec=1.0, runner_id="node-sync")
        session = MT5SlotSession(
            slot_id="slot_exec",
            terminal_path="C:/mock/slot_exec/terminal64.exe",
            worker_pid=3456,
            account_id="acc-exec",
            deployment_id="dep-exec",
            binding_snapshot={"login": "1002", "server": "Exness-MT5"},
        )
        service.watch_slot(session)
        service.start()
        try:
            time.sleep(1.2)
        finally:
            service.stop()
        event_types = [event.event_type for event in publisher.events]
        self.assertIn(EventType.ORDER_FILLED, event_types)
        self.assertIn(EventType.RUNTIME_LOG, event_types)

    def test_state_sync_sync_once_uses_contract_slot_id_and_command_correlation(self) -> None:
        publisher = InMemoryEventPublisher()
        adapter = MockExecutionAdapter()
        service = StateSyncService(publisher, adapter, poll_sec=1.0, runner_id="node-sync")
        session = MT5SlotSession(
            slot_id="slot_01",
            terminal_path="C:/mock/slot_01/terminal64.exe",
            worker_pid=1234,
            account_id="acc-sync",
            deployment_id="dep-sync",
            binding_snapshot={"login": "1001", "server": "Exness-MT5"},
        )

        snapshot = service.sync_once(
            session,
            trace_id="trace-sync-01",
            command_id="cmd-sync-01",
            command_type="SYNC_STATE",
            force=True,
        )

        self.assertTrue(snapshot["terminal_running"])
        position_events = [event for event in publisher.events if event.event_type == EventType.POSITION_UPDATED]
        heartbeat_events = [event for event in publisher.events if event.event_type == EventType.HEARTBEAT]
        self.assertEqual(position_events[-1].slot_id, "slot-01")
        self.assertEqual(position_events[-1].command_id, "cmd-sync-01")
        self.assertEqual(heartbeat_events[-1].slot_id, "slot-01")
        self.assertEqual(heartbeat_events[-1].command_id, "cmd-sync-01")

    def test_heartbeat_agent_emits_scale_vps_transition_log(self) -> None:
        publisher = InMemoryEventPublisher()
        slot_manager = SequencedSlotManager(
            [
                {
                    "slots_total": 15,
                    "slots_active": 12,
                    "slots_ready": 3,
                    "scale_vps": {
                        "shift_to_other_vps": False,
                        "accepting_new_accounts": True,
                        "sticky_reuse_only": False,
                        "reason": "scale_vps_capacity_available",
                    },
                },
                {
                    "slots_total": 15,
                    "slots_active": 13,
                    "slots_ready": 2,
                    "scale_vps": {
                        "shift_to_other_vps": True,
                        "accepting_new_accounts": False,
                        "sticky_reuse_only": True,
                        "reason": "scale_vps_redirect_required",
                    },
                },
            ]
        )
        agent = HeartbeatAgent(publisher, slot_manager, runner_id="node-scale", interval_sec=0.2)
        agent._interval_sec = 0.2
        agent.start()
        try:
            time.sleep(0.55)
        finally:
            agent.stop()

        runtime_logs = [event for event in publisher.events if event.event_type == EventType.RUNTIME_LOG]
        heartbeats = [event for event in publisher.events if event.event_type == EventType.HEARTBEAT]
        self.assertGreaterEqual(len(heartbeats), 2)
        self.assertTrue(any(event.message == "scale_vps_state_changed" for event in runtime_logs))
        self.assertTrue(
            any(
                event.reason == "scale_vps_redirect_required"
                and bool(event.payload.get("scale_vps", {}).get("shift_to_other_vps"))
                for event in runtime_logs
            )
        )

    def test_heartbeat_agent_prefers_async_publish_when_available(self) -> None:
        publisher = AsyncCapturePublisher()
        slot_manager = SequencedSlotManager(
            [
                {
                    "slots_total": 15,
                    "slots_active": 0,
                    "slots_ready": 10,
                }
            ]
        )
        agent = HeartbeatAgent(publisher, slot_manager, runner_id="node-async", interval_sec=0.2)
        agent._interval_sec = 0.2
        agent.start()
        try:
            time.sleep(0.25)
        finally:
            agent.stop()

        self.assertEqual(publisher.sync_calls, 0)
        self.assertTrue(any(event.event_type == EventType.HEARTBEAT for event in publisher.events))

    def test_heartbeat_agent_emits_mt5_recovery_transition_log(self) -> None:
        publisher = InMemoryEventPublisher()
        slot_manager = SequencedSlotManager(
            [
                {
                    "slots_total": 15,
                    "slots_active": 1,
                    "slots_broken": 0,
                    "mt5_recovery": {
                        "healthy_slots": 1,
                        "degraded_slots": 0,
                        "broken_slots": 0,
                        "recovering_slots": 0,
                        "failed_slots": 0,
                        "retry_pending_slots": 0,
                        "problem_slots": [],
                    },
                },
                {
                    "slots_total": 15,
                    "slots_active": 1,
                    "slots_broken": 1,
                    "mt5_recovery": {
                        "healthy_slots": 0,
                        "degraded_slots": 0,
                        "broken_slots": 1,
                        "recovering_slots": 1,
                        "failed_slots": 0,
                        "retry_pending_slots": 1,
                        "problem_slots": [
                            {
                                "slot_id": "slot-01",
                                "mt5_liveness_state": "broken",
                                "mt5_recovery_status": "recovering",
                            }
                        ],
                    },
                },
            ]
        )
        agent = HeartbeatAgent(publisher, slot_manager, runner_id="node-scale", interval_sec=0.2)
        agent._interval_sec = 0.2
        agent.start()
        try:
            time.sleep(0.55)
        finally:
            agent.stop()

        runtime_logs = [event for event in publisher.events if event.event_type == EventType.RUNTIME_LOG]
        self.assertTrue(any(event.message == "mt5_recovery_state_changed" for event in runtime_logs))
        self.assertTrue(
            any(
                event.reason == "mt5_recovery_state_changed"
                and int(event.payload.get("mt5_recovery", {}).get("recovering_slots") or 0) == 1
                for event in runtime_logs
            )
        )


if __name__ == "__main__":
    unittest.main()
