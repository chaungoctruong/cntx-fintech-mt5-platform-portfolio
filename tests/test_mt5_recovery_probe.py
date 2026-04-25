from __future__ import annotations

import json
import unittest
from pathlib import Path

from runner.app.mt5_recovery_probe import _find_active_job_for_slot, _guarded_terminal_dir
from tests.test_support import runner_test_env


class MT5RecoveryProbeTests(unittest.TestCase):
    def test_guarded_terminal_dir_accepts_runner_owned_slot_root(self) -> None:
        with runner_test_env(extra_env={"MT5_INSTANCES_DIR": ""}) as (env, root):
            slot_root = root / "instances" / "slot_02"
            slot_root.mkdir(parents=True, exist_ok=True)
            terminal = slot_root / "terminal64.exe"
            terminal.write_text("", encoding="utf-8")
            env.mt5_instances_dir = str((root / "instances").resolve())

            guarded = _guarded_terminal_dir(env, "slot_02", str(terminal))

            self.assertEqual(guarded, slot_root.resolve())

    def test_guarded_terminal_dir_rejects_foreign_terminal_path(self) -> None:
        with runner_test_env() as (env, root):
            env.mt5_instances_dir = str((root / "instances").resolve())
            (root / "instances" / "slot_01").mkdir(parents=True, exist_ok=True)
            foreign = root / "leaderboard" / "slot_01" / "terminal64.exe"
            foreign.parent.mkdir(parents=True, exist_ok=True)
            foreign.write_text("", encoding="utf-8")

            with self.assertRaisesRegex(RuntimeError, "terminal_outside_runner_owned_slot"):
                _guarded_terminal_dir(env, "slot_01", str(foreign))

    def test_find_active_job_for_slot_matches_storage_slot_id(self) -> None:
        with runner_test_env() as (env, _root):
            payload = {
                "profile_id": "acc-01",
                "slot_id": "slot-03",
                "deployment_id": "dep-01",
            }
            path = env.active_jobs_dir() / "acc-01.json"
            path.write_text(json.dumps(payload), encoding="utf-8")

            found_path, found_payload = _find_active_job_for_slot(env, "slot_03")

            self.assertEqual(Path(found_path).resolve(), path.resolve())
            self.assertEqual(found_payload["deployment_id"], "dep-01")


if __name__ == "__main__":
    unittest.main()
