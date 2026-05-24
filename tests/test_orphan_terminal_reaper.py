from __future__ import annotations

import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from runner.app.orphan_terminal_reaper import find_orphan_slot_terminals, reap_orphan_slot_terminals
from runner.app.warm_slot_guard import _missing_repair_candidates
from runner.models.slot_runtime import SlotRuntimeRecord, SlotState
from runner.slot_manager.state_store import SlotStateStore


class DummyEnv:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.storage_dir = root / "storage"
        self.node_id = "runner-win-01"
        self.max_slots = 2
        self.mt5_instances_dir = str(root / "slots")
        for directory in (
            self.active_jobs_dir(),
            self.pending_jobs_dir(),
            self.warm_registry_dir(),
            self.execution_requests_dir(),
            self.execution_responses_dir(),
            self.execution_snapshots_dir(),
            self.interactive_launch_requests_dir(),
            self.interactive_launch_responses_dir(),
            self.storage_dir / "slot_registry",
        ):
            directory.mkdir(parents=True, exist_ok=True)

    def active_jobs_dir(self) -> Path:
        return self.storage_dir / "active_jobs"

    def pending_jobs_dir(self) -> Path:
        return self.storage_dir / "pending_jobs"

    def warm_registry_dir(self) -> Path:
        return self.storage_dir / "warm_registry"

    def execution_requests_dir(self, slot_id: str | None = None) -> Path:
        base = self.storage_dir / "execution_requests"
        return base / slot_id if slot_id else base

    def execution_responses_dir(self, slot_id: str | None = None) -> Path:
        base = self.storage_dir / "execution_responses"
        return base / slot_id if slot_id else base

    def execution_snapshots_dir(self) -> Path:
        return self.storage_dir / "execution_snapshots"

    def interactive_launch_requests_dir(self) -> Path:
        return self.storage_dir / "interactive_launch_requests"

    def interactive_launch_responses_dir(self) -> Path:
        return self.storage_dir / "interactive_launch_responses"


def _store(env: DummyEnv) -> SlotStateStore:
    return SlotStateStore(env.storage_dir / "slot_registry", env.node_id, "normal")


def _save_record(env: DummyEnv, record: SlotRuntimeRecord) -> None:
    _store(env).save(record)


def _write_active_job(env: DummyEnv, account_id: str, *, slot_id: str, deployment_id: str = "839") -> None:
    path = env.active_jobs_dir() / f"{account_id}.json"
    path.write_text(
        json.dumps(
            {
                "account_id": account_id,
                "deployment_id": deployment_id,
                "slot_id": slot_id,
                "runtime_state": "running",
            }
        ),
        encoding="utf-8",
    )


class OrphanTerminalReaperTests(unittest.TestCase):
    def test_detects_idle_terminal_when_same_account_runs_elsewhere(self) -> None:
        with TemporaryDirectory() as tmp:
            env = DummyEnv(Path(tmp))
            _save_record(
                env,
                SlotRuntimeRecord(
                    slot_id="slot_01",
                    runner_id=env.node_id,
                    runner_profile="normal",
                    state=SlotState.READY,
                    sticky_account_id="132",
                    metadata={"execution_snapshot_stale_recovered_at": 123.0},
                ),
            )
            _write_active_job(env, "132", slot_id="slot_02")

            with patch("runner.app.orphan_terminal_reaper.terminal_pids_for_path", return_value=[111]):
                candidates, skipped = find_orphan_slot_terminals(env, selected_slots=["slot_01"])

            self.assertEqual(len(candidates), 1)
            self.assertEqual(candidates[0].slot_id, "slot_01")
            self.assertEqual(candidates[0].reason, "account_active_elsewhere")
            self.assertEqual(candidates[0].active_elsewhere_slot_id, "slot_02")
            self.assertNotIn("slot_01", skipped)

    def test_keeps_resident_or_ipc_warm_slot(self) -> None:
        with TemporaryDirectory() as tmp:
            env = DummyEnv(Path(tmp))
            _save_record(
                env,
                SlotRuntimeRecord(
                    slot_id="slot_01",
                    runner_id=env.node_id,
                    runner_profile="normal",
                    state=SlotState.READY,
                    sticky_account_id="132",
                    metadata={"ipc_ready": True, "resident_worker_owner": True},
                ),
            )

            with patch("runner.app.orphan_terminal_reaper.terminal_pids_for_path", return_value=[111]):
                candidates, skipped = find_orphan_slot_terminals(env, selected_slots=["slot_01"])

            self.assertEqual(candidates, [])
            self.assertEqual(skipped["slot_01"], "resident_or_ipc_warm_slot")

    def test_reap_kills_exact_terminal_and_marks_slot_record(self) -> None:
        with TemporaryDirectory() as tmp:
            env = DummyEnv(Path(tmp))
            _save_record(
                env,
                SlotRuntimeRecord(
                    slot_id="slot_01",
                    runner_id=env.node_id,
                    runner_profile="normal",
                    state=SlotState.READY,
                    sticky_account_id="132",
                    metadata={"execution_snapshot_stale_recovered_at": 123.0},
                ),
            )

            with (
                patch("runner.app.orphan_terminal_reaper.terminal_pids_for_path", side_effect=[[111], []]),
                patch("runner.app.orphan_terminal_reaper.kill_exact_terminal_path", return_value=[111]) as kill_mock,
            ):
                result = reap_orphan_slot_terminals(env, selected_slots=["slot_01"])

            self.assertEqual(result.reaped_count, 1)
            self.assertEqual(result.actions[0].killed_pids, [111])
            kill_mock.assert_called_once()
            record = _store(env).load("slot_01")
            self.assertIsNotNone(record)
            assert record is not None
            self.assertEqual(record.last_reason, "orphan_terminal_reaped")
            self.assertEqual(record.metadata["orphan_terminal_reaped_reason"], "stale_execution_snapshot_recovered")
            self.assertEqual(record.terminal_path, "")

    def test_active_job_on_same_slot_blocks_reap(self) -> None:
        with TemporaryDirectory() as tmp:
            env = DummyEnv(Path(tmp))
            _save_record(
                env,
                SlotRuntimeRecord(
                    slot_id="slot_01",
                    runner_id=env.node_id,
                    runner_profile="normal",
                    state=SlotState.READY,
                    sticky_account_id="132",
                    metadata={"execution_snapshot_stale_recovered_at": 123.0},
                ),
            )
            _write_active_job(env, "132", slot_id="slot_01")

            with patch("runner.app.orphan_terminal_reaper.terminal_pids_for_path", return_value=[111]):
                candidates, skipped = find_orphan_slot_terminals(env, selected_slots=["slot_01"])

            self.assertEqual(candidates, [])
            self.assertEqual(skipped["slot_01"], "active_job_present_for_slot")

    def test_duplicate_metadata_alone_is_not_enough_to_reap(self) -> None:
        with TemporaryDirectory() as tmp:
            env = DummyEnv(Path(tmp))
            _save_record(
                env,
                SlotRuntimeRecord(
                    slot_id="slot_01",
                    runner_id=env.node_id,
                    runner_profile="normal",
                    state=SlotState.READY,
                    sticky_account_id="132",
                    metadata={"duplicate_terminal_pids": [111, 222]},
                ),
            )

            with patch("runner.app.orphan_terminal_reaper.terminal_pids_for_path", return_value=[111]):
                candidates, skipped = find_orphan_slot_terminals(env, selected_slots=["slot_01"])

            self.assertEqual(candidates, [])
            self.assertEqual(skipped["slot_01"], "no_high_confidence_orphan_signal")

    def test_warm_guard_does_not_auto_repair_reaped_orphan(self) -> None:
        candidates, skipped = _missing_repair_candidates(
            [
                {
                    "slot_id": "slot_01",
                    "running": False,
                    "active_job": False,
                    "has_binding": False,
                    "mode": "warm",
                    "slot_state": "READY",
                    "last_reason": "orphan_terminal_reaped",
                }
            ],
            ["slot_01"],
        )

        self.assertEqual(candidates, [])
        self.assertEqual(skipped["slot_01"], "orphan_terminal_reaped")


if __name__ == "__main__":
    unittest.main()
