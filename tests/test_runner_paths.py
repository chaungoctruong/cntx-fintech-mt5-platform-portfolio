from __future__ import annotations

import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from runner.app.shared.runner_paths import (
    canonical_broker_name,
    load_broker_configs,
    load_runner_path_config,
    resolve_broker_config,
    scan_slots,
)


class RunnerPathConfigTests(unittest.TestCase):
    def test_runner_paths_prefer_runner_env_names(self) -> None:
        with TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            env = {
                "RUNNER_ID": "runner-vps-new",
                "RUNNER_BROKER": "DBGMarkets",
                "RUNNER_SLOTS_ROOT": "portable-slots",
                "RUNNER_TEMPLATES_ROOT": "portable-templates",
                "RUNNER_PACKAGES_ROOT": "portable-packages",
                "RUNNER_VERIFY_ROOT": "portable-verify",
                "RUNNER_OPS_ROOT": "portable-ops",
                "RUNNER_MAX_SLOTS": "15",
                "RUNNER_VERIFY_WORKERS_PER_BROKER": "2",
                "RUNNER_INTERACTIVE_SESSION_REQUIRED": "true",
                "MT5_INSTANCES_DIR": "legacy-slots",
            }

            cfg = load_runner_path_config(env, project_root=root)

            self.assertEqual(cfg.runner_id, "runner-vps-new")
            self.assertEqual(cfg.broker, "DBGMarkets")
            self.assertEqual(cfg.slots_root, (root / "portable-slots").resolve())
            self.assertEqual(cfg.templates_root, (root / "portable-templates").resolve())
            self.assertEqual(cfg.packages_root, (root / "portable-packages").resolve())
            self.assertEqual(cfg.verify_root, (root / "portable-verify").resolve())
            self.assertEqual(cfg.ops_root, (root / "portable-ops").resolve())
            self.assertEqual(cfg.max_slots, 15)
            self.assertEqual(cfg.verify_workers_per_broker, 2)
            self.assertTrue(cfg.interactive_session_required)

    def test_broker_config_resolves_by_broker_or_server(self) -> None:
        with TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            config_path = root / "brokers.json"
            config_path.write_text(
                json.dumps(
                    {
                        "DBGMarkets": {
                            "servers": ["DBGMarkets-Live"],
                            "package_path": "packages/dbg",
                            "verify_workers": ["verify/dbg-01"],
                            "slots_root": "slots/dbg",
                        },
                        "Exness": {
                            "servers": ["Exness-MT5Trial17"],
                            "package_path": "packages/exness",
                            "verify_workers": [],
                            "slots_root": "slots/exness",
                        },
                    }
                ),
                encoding="utf-8",
            )

            configs = load_broker_configs({}, project_root=root, config_path=config_path)
            by_broker = resolve_broker_config(broker="DBG Markets", configs=configs)
            by_server = resolve_broker_config(server="Exness-MT5Trial17", configs=configs)

            self.assertIsNotNone(by_broker)
            self.assertEqual(by_broker.name, "DBGMarkets")
            self.assertEqual(by_broker.package_path, (root / "packages" / "dbg").resolve())
            self.assertEqual(by_broker.verify_workers[0], (root / "verify" / "dbg-01").resolve())
            self.assertIsNotNone(by_server)
            self.assertEqual(by_server.name, "Exness")

    def test_canonical_broker_name_accepts_server_value(self) -> None:
        self.assertEqual(
            canonical_broker_name(broker="DBGMarkets-Live", server="DBGMarkets-Live"),
            "DBGMarkets",
        )
        self.assertEqual(
            canonical_broker_name(broker="", server="Exness-MT5Trial17"),
            "Exness",
        )

    def test_scan_slots_reads_manifest_and_flags_dirty_credentials(self) -> None:
        with TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            slots = root / "slots"
            slot_01 = slots / "slot_01"
            (slot_01 / "config").mkdir(parents=True)
            (slot_01 / "terminal64.exe").write_text("terminal", encoding="utf-8")
            (slot_01 / "slot_manifest.json").write_text(
                json.dumps(
                    {
                        "slot_id": "slot_01",
                        "broker": "DBGMarkets",
                        "server": "DBGMarkets-Live",
                        "state": "IPC_READY",
                        "ipc_ready": True,
                    }
                ),
                encoding="utf-8",
            )
            (slot_01 / "config" / "accounts.dat").write_text("binary-placeholder", encoding="utf-8")
            (slot_01 / "config" / "servers.dat").write_text("binary-placeholder", encoding="utf-8")
            (slot_01 / "config" / "common.ini").write_text(
                "[Common]\nLogin=123456\nPassword=\nAutoConnect=1\nServer=DBGMarkets-Live\n",
                encoding="utf-8",
            )

            entries = scan_slots(slots, slot_start=1, slot_count=2)

            self.assertEqual(entries[0].slot_id, "slot_01")
            self.assertTrue(entries[0].exists)
            self.assertTrue(entries[0].terminal_path)
            self.assertEqual(entries[0].broker, "DBGMarkets")
            self.assertEqual(entries[0].server, "DBGMarkets-Live")
            self.assertTrue(entries[0].ipc_ready)
            self.assertTrue(entries[0].accounts_dat)
            self.assertTrue(entries[0].servers_dat)
            self.assertTrue(entries[0].dirty_credential_pattern)
            self.assertEqual(entries[0].recommendation, "REBUILD_CANDIDATE")
            self.assertEqual(entries[1].slot_id, "slot_02")
            self.assertFalse(entries[1].exists)
            self.assertEqual(entries[1].recommendation, "REBUILD_CANDIDATE")

    def test_scan_slots_flags_utf16_config_ini_dirty_credentials(self) -> None:
        with TemporaryDirectory() as tmpdir:
            slots = Path(tmpdir) / "slots"
            slot_01 = slots / "slot_01"
            (slot_01 / "Config").mkdir(parents=True)
            (slot_01 / "terminal64.exe").write_text("terminal", encoding="utf-8")
            (slot_01 / "Config" / "config.ini").write_text(
                "[Common]\r\nLogin=123456\r\nPassword=\r\nAutoConnect=1\r\nServer=DBGMarkets-Live\r\n",
                encoding="utf-16le",
            )

            entries = scan_slots(slots, slot_start=1, slot_count=1)

        self.assertTrue(entries[0].dirty_credential_pattern)
        self.assertEqual(entries[0].recommendation, "REBUILD_CANDIDATE")

    def test_scan_slots_flags_password_present_autologin_as_dirty_runtime_state(self) -> None:
        with TemporaryDirectory() as tmpdir:
            slots = Path(tmpdir) / "slots"
            slot_01 = slots / "slot_01"
            (slot_01 / "Config").mkdir(parents=True)
            (slot_01 / "terminal64.exe").write_text("terminal", encoding="utf-8")
            (slot_01 / "Config" / "config.ini").write_text(
                "[Common]\r\nLogin=123456\r\nPassword=secret-value\r\nAutoConnect=1\r\nServer=DBGMarkets-Live\r\n",
                encoding="utf-16le",
            )

            entries = scan_slots(slots, slot_start=1, slot_count=1)

        self.assertTrue(entries[0].dirty_credential_pattern)
        self.assertEqual(entries[0].recommendation, "REBUILD_CANDIDATE")


if __name__ == "__main__":
    unittest.main()
