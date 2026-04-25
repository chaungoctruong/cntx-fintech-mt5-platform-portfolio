from __future__ import annotations

import json
import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

from runner.app.shared.config import RunnerEnv
from runner.app.session_shards import (
    current_report_suffix,
    current_shard_name,
    get_shard_config,
    normalize_shard_name,
    shard_slot_ids,
    shard_target_session_id,
    suffixed_path,
)


class SessionShardTests(unittest.TestCase):
    def test_normalize_shard_name_sanitizes_input(self) -> None:
        self.assertEqual(normalize_shard_name(" Session 2 / A "), "session-2-a")

    @mock.patch.dict(os.environ, {"SESSION_SHARD_ID": "session-3-a"}, clear=False)
    def test_current_shard_name_reads_session_shard_env(self) -> None:
        self.assertEqual(current_shard_name(""), "session-3-a")

    def test_suffixed_path_inserts_suffix_before_extension(self) -> None:
        path = Path(r"C:\hethongspider\spider-windows\logs\warm_guard_live.stdout.log")
        self.assertEqual(
            str(suffixed_path(path, "session-2-a")),
            r"C:\hethongspider\spider-windows\logs\warm_guard_live.stdout.session-2-a.log",
        )

    def test_manifest_helpers_resolve_slots_and_target_session(self) -> None:
        with TemporaryDirectory() as tmpdir:
            manifest_path = Path(tmpdir) / "session_shards.json"
            manifest_path.write_text(
                json.dumps(
                    {
                        "shards": [
                            {
                                "name": "session-2-a",
                                "target_session_id": 2,
                                "slot_ids": ["slot_01", "2", "slot-03"],
                            }
                        ]
                    }
                ),
                encoding="utf-8",
            )

            config = get_shard_config("session-2-a", str(manifest_path))
            self.assertEqual(config["name"], "session-2-a")
            self.assertEqual(shard_target_session_id("session-2-a", str(manifest_path)), 2)
            self.assertEqual(shard_slot_ids("session-2-a", str(manifest_path)), ["slot_01", "slot_02", "slot_03"])

    @mock.patch.dict(os.environ, {"HETHONGSPIDER_MT5_REPORT_SUFFIX": "session-4-a"}, clear=False)
    def test_current_report_suffix_uses_env(self) -> None:
        self.assertEqual(current_report_suffix(""), "session-4-a")

    def test_runner_env_loads_session_shard_manifest_fields(self) -> None:
        with TemporaryDirectory() as tmpdir:
            manifest_path = Path(tmpdir) / "session_shards.json"
            manifest_path.write_text(
                json.dumps(
                    {
                        "shards": [
                            {
                                "name": "session-2-a",
                                "target_session_id": 2,
                                "slot_ids": ["slot_01", "slot_02"],
                            }
                        ]
                    }
                ),
                encoding="utf-8",
            )
            with mock.patch.dict(
                os.environ,
                {
                    "NODE_ID": "test-node",
                    "TEMPLATES_ROOT": str(Path(tmpdir) / "templates"),
                    "RUNNER_STORAGE_DIR": str(Path(tmpdir) / "storage"),
                    "RUNNER_LOGS_DIR": str(Path(tmpdir) / "logs"),
                    "SESSION_SHARD_ID": "session-2-a",
                    "SESSION_SHARD_MANIFEST_PATH": str(manifest_path),
                },
                clear=False,
            ):
                env = RunnerEnv()

            self.assertEqual(env.session_shard_id, "session-2-a")
            self.assertEqual(env.session_shard_target_session_id, 2)
            self.assertEqual(env.session_shard_slot_ids, ["slot_01", "slot_02"])


if __name__ == "__main__":
    unittest.main()
