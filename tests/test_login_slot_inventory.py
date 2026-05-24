import threading
import unittest

from runner.models.slot_contract import slot_inventory_entry
from runner.models.slot_runtime import RunnerProfileClass, SlotBinding, SlotRuntimeRecord, SlotState
from runner.slot_manager.manager import SlotManager


def _login_binding() -> SlotBinding:
    return SlotBinding(
        account_id="54",
        deployment_id="",
        login="463420478",
        server="Exness-MT5Trial17",
        bot_name="prepare_account",
        bot_version="",
        runtime_language="python",
        entrypoint="prepare_account",
        config_path="",
        command_id="cmd-login-slot",
    )


def _login_record(metadata: dict | None = None, *, worker_pid: int | None = 8220) -> SlotRuntimeRecord:
    return SlotRuntimeRecord(
        slot_id="slot_11",
        runner_id="runner-win-test",
        runner_profile=RunnerProfileClass.NORMAL,
        state=SlotState.PREPARING,
        sticky_account_id="54",
        binding=_login_binding(),
        worker_pid=worker_pid,
        terminal_path="C:/mt5/slot_11/terminal64.exe",
        metadata={
            "prepare_account_pending": True,
            "login_reservation_id": "reservation-54",
            "reservation_id": "reservation-54",
            "binding_id": "binding-54",
            "login_slot_ttl_sec": 300,
            "mt5_liveness": {
                "state": "degraded",
                "reason": "runtime_bootstrap_in_progress",
            },
            **dict(metadata or {}),
        },
    )


class LoginSlotInventoryTests(unittest.TestCase):
    def test_prepared_login_slot_is_claimable_only_for_bound_account(self) -> None:
        record = _login_record(
            {
                "login_slot_status": "prepared",
                "login_slot_claimable": True,
                "login_slot_ready_for_start": True,
                "login_slot_prepared_at": 1000.0,
                "login_slot_expires_at": 1300.0,
            }
        )

        entry = slot_inventory_entry(record, now=1010.0)

        self.assertFalse(entry["available_for_new_account"])
        self.assertTrue(entry["start_eligible"])
        self.assertEqual(entry["start_eligible_scope"], "bound_account")
        self.assertEqual(entry["start_eligible_account_id"], "54")
        self.assertEqual(entry["start_block_reason"], "")
        self.assertTrue(entry["login_slot_reserved"])
        self.assertTrue(entry["login_slot_claimable"])
        self.assertEqual(entry["login_slot_status"], "prepared")
        self.assertEqual(entry["login_reservation_id"], "reservation-54")
        self.assertEqual(entry["binding_id"], "binding-54")
        self.assertEqual(entry["control_plane_state"], "ready")
        self.assertEqual(entry["raw_control_plane_state"], "allocated")
        self.assertEqual(entry["mt5_liveness_state"], "healthy")
        self.assertEqual(entry["mt5_liveness_reason"], "login_slot_prepared")
        self.assertEqual(entry["mt5_liveness_original_state"], "degraded")
        self.assertIn("python_mt5_prepared_login_slot", entry["supported_runtime_adapters"])
        self.assertFalse(entry["requires_ipc_ready_before_start"])

    def test_login_slot_still_booting_is_not_start_eligible(self) -> None:
        record = _login_record({"login_slot_status": "preparing"})

        entry = slot_inventory_entry(record, now=1010.0)

        self.assertFalse(entry["available_for_new_account"])
        self.assertFalse(entry["start_eligible"])
        self.assertEqual(entry["start_eligible_scope"], "none")
        self.assertEqual(entry["start_block_reason"], "login_slot_preparing")
        self.assertTrue(entry["login_slot_reserved"])
        self.assertFalse(entry["login_slot_claimable"])
        self.assertEqual(entry["mt5_liveness_state"], "preparing")
        self.assertEqual(entry["mt5_liveness_reason"], "login_slot_preparing")


class _Env:
    max_slots = 1


class _StateStore:
    def __init__(self, record: SlotRuntimeRecord) -> None:
        self.record = record
        self.saved: list[SlotRuntimeRecord] = []

    def load(self, slot_id: str) -> SlotRuntimeRecord | None:
        return self.record if slot_id == self.record.slot_id else None

    def save(self, record: SlotRuntimeRecord) -> None:
        self.record = record
        self.saved.append(record.clone())


class _RuntimeLauncher:
    def load_active_job(self, account_id: str) -> dict:
        return {
            "account_id": account_id,
            "slot_id": "slot_11",
            "cmd_type": "prepare_account",
            "runtime_state": "prepared_waiting",
            "prepared_at": 1000,
            "prepared_expires_at": 1300,
        }


class LoginSlotManagerRefreshTests(unittest.TestCase):
    def test_manager_marks_login_slot_claimable_from_prepared_active_job(self) -> None:
        record = _login_record({"login_slot_status": "preparing"})
        manager = SlotManager.__new__(SlotManager)
        manager._env = _Env()
        manager._records = {"slot_01": record}
        manager._lock = threading.RLock()
        manager._state_store = _StateStore(record)
        manager._runtime_launcher = _RuntimeLauncher()
        manager._log = None

        manager._refresh_login_slot_statuses_from_active_jobs()

        self.assertEqual(record.metadata["login_slot_status"], "prepared")
        self.assertTrue(record.metadata["login_slot_claimable"])
        self.assertTrue(record.metadata["login_slot_ready_for_start"])
        self.assertEqual(record.metadata["login_slot_prepared_at"], 1000.0)
        self.assertEqual(record.metadata["login_slot_expires_at"], 1300.0)
        self.assertEqual(len(manager._state_store.saved), 1)


if __name__ == "__main__":
    unittest.main()
