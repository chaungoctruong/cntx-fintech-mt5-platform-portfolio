from __future__ import annotations

import unittest

from runner.models.slot_runtime import SlotRuntimeRecord, SlotState, SlotStateMachine


class SlotStateMachineTests(unittest.TestCase):
    def test_happy_path_transitions(self) -> None:
        record = SlotRuntimeRecord(slot_id="slot_01", runner_id="node-a", runner_profile="normal")
        seen: list[tuple[str, str]] = []
        machine = SlotStateMachine(record, emit=lambda rec, prev, reason: seen.append((prev.value, rec.state.value)))

        machine.transition(SlotState.PREPARING, reason="allocate")
        machine.transition(SlotState.READY, reason="prepared")
        machine.transition(SlotState.ACTIVE, reason="started")
        machine.transition(SlotState.DEGRADED, reason="worker_missing")
        machine.transition(SlotState.ACTIVE, reason="recovered")
        machine.transition(SlotState.STOPPING, reason="stop")
        machine.transition(SlotState.STOPPED, reason="stopped")

        self.assertEqual(record.state, SlotState.STOPPED)
        self.assertEqual(record.state_version, 7)
        self.assertEqual(
            seen,
            [
                ("EMPTY", "PREPARING"),
                ("PREPARING", "READY"),
                ("READY", "ACTIVE"),
                ("ACTIVE", "DEGRADED"),
                ("DEGRADED", "ACTIVE"),
                ("ACTIVE", "STOPPING"),
                ("STOPPING", "STOPPED"),
            ],
        )

    def test_invalid_transition_raises(self) -> None:
        record = SlotRuntimeRecord(slot_id="slot_01", runner_id="node-a", runner_profile="normal")
        machine = SlotStateMachine(record)
        with self.assertRaises(ValueError):
            machine.transition(SlotState.ACTIVE, reason="invalid")

    def test_ready_can_transition_to_degraded_for_runtime_reconcile(self) -> None:
        record = SlotRuntimeRecord(slot_id="slot_01", runner_id="node-a", runner_profile="normal")
        machine = SlotStateMachine(record)

        machine.transition(SlotState.PREPARING, reason="allocate")
        machine.transition(SlotState.READY, reason="prepared")
        machine.transition(SlotState.DEGRADED, reason="terminal_missing")

        self.assertEqual(record.state, SlotState.DEGRADED)

    def test_ready_can_transition_to_preparing_for_warm_start(self) -> None:
        record = SlotRuntimeRecord(
            slot_id="slot_01",
            runner_id="node-a",
            runner_profile="normal",
            state=SlotState.READY,
        )
        machine = SlotStateMachine(record)

        machine.transition(SlotState.PREPARING, reason="start_bot_requested")

        self.assertEqual(record.state, SlotState.PREPARING)

    def test_active_stop_can_return_to_ready_warm_slot(self) -> None:
        record = SlotRuntimeRecord(
            slot_id="slot_01",
            runner_id="node-a",
            runner_profile="normal",
            state=SlotState.ACTIVE,
        )
        machine = SlotStateMachine(record)

        machine.transition(SlotState.STOPPING, reason="stop_bot_requested")
        machine.transition(SlotState.READY, reason="stop_bot_completed")

        self.assertEqual(record.state, SlotState.READY)


if __name__ == "__main__":
    unittest.main()
