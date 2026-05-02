from __future__ import annotations

import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from runner.app.shared.config import RunnerEnv
from runner.app.template_verification_worker import (
    _is_worker_owned_verify_terminal_path,
    _recycle_worker_terminal_enabled,
    _template_terminal_path_for_request,
)
from runner.control_plane.verification import _template_terminal_lock_path


class TemplateVerificationWorkerRoutingTests(unittest.TestCase):
    def test_dbgmarkets_request_uses_dedicated_worker_terminal(self) -> None:
        with TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            fallback = root / "verify-generic-01"
            dbgmarkets = root / "verify-dbgmarkets-01"
            fallback.mkdir(parents=True)
            dbgmarkets.mkdir(parents=True)
            (fallback / "terminal64.exe").write_text("fallback", encoding="utf-8")
            (dbgmarkets / "terminal64.exe").write_text("dbgmarkets", encoding="utf-8")
            env_patch = {
                "NODE_ID": "runner-win-01",
                "TEMPLATES_ROOT": str(fallback),
                "RUNNER_STORAGE_DIR": str(root / "storage"),
                "RUNNER_LOGS_DIR": str(root / "logs"),
                "RUNNER_TEMPLATE_TERMINAL_PATH": str(fallback / "terminal64.exe"),
                "RUNNER_TEMPLATE_TERMINAL_PATH_DBGMARKETS": str(dbgmarkets / "terminal64.exe"),
            }
            request = {
                "slot_id": "template",
                "bundle": {
                    "broker": "DBGMarkets",
                    "account": {
                        "login": "100001",
                        "server": "DBGMarkets-Live",
                    },
                },
            }

            with patch.dict(os.environ, env_patch, clear=False):
                env = RunnerEnv()
                terminal_path, source = _template_terminal_path_for_request(env, request)

        self.assertEqual(terminal_path, str((dbgmarkets / "terminal64.exe").resolve()))
        self.assertEqual(source, "RUNNER_TEMPLATE_TERMINAL_PATH_DBGMARKETS")

    def test_dbgmarkets_pool_uses_idle_lane_before_locked_lane(self) -> None:
        with TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            fallback = root / "verify-generic-01"
            lane1 = root / "verify-dbgmarkets-01"
            lane2 = root / "verify-dbgmarkets-02"
            fallback.mkdir(parents=True)
            lane1.mkdir(parents=True)
            lane2.mkdir(parents=True)
            (fallback / "terminal64.exe").write_text("fallback", encoding="utf-8")
            (lane1 / "terminal64.exe").write_text("lane1", encoding="utf-8")
            (lane2 / "terminal64.exe").write_text("lane2", encoding="utf-8")
            env_patch = {
                "NODE_ID": "runner-win-01",
                "TEMPLATES_ROOT": str(fallback),
                "RUNNER_STORAGE_DIR": str(root / "storage"),
                "RUNNER_LOGS_DIR": str(root / "logs"),
                "RUNNER_TEMPLATE_TERMINAL_PATH": str(fallback / "terminal64.exe"),
                "RUNNER_TEMPLATE_TERMINAL_PATH_POOL_DBGMARKETS": f"{lane1 / 'terminal64.exe'};{lane2 / 'terminal64.exe'}",
            }
            request = {
                "slot_id": "template",
                "bundle": {
                    "broker": "DBGMarkets",
                    "account": {
                        "login": "100001",
                        "server": "DBGMarkets-Live",
                    },
                },
            }

            with patch.dict(os.environ, env_patch, clear=False):
                env = RunnerEnv()
                _template_terminal_lock_path(env, lane1 / "terminal64.exe").parent.mkdir(parents=True, exist_ok=True)
                _template_terminal_lock_path(env, lane1 / "terminal64.exe").write_text('{"pid": 999999}', encoding="utf-8")
                terminal_path, source = _template_terminal_path_for_request(env, request)

        self.assertEqual(terminal_path, str((lane2 / "terminal64.exe").resolve()))
        self.assertEqual(source, "RUNNER_TEMPLATE_TERMINAL_PATH_POOL_DBGMARKETS")

    def test_dbgmarkets_server_prefix_routes_without_broker_field(self) -> None:
        with TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            fallback = root / "verify-generic-01"
            dbgmarkets = root / "verify-dbgmarkets-01"
            fallback.mkdir(parents=True)
            dbgmarkets.mkdir(parents=True)
            (fallback / "terminal64.exe").write_text("fallback", encoding="utf-8")
            (dbgmarkets / "terminal64.exe").write_text("dbgmarkets", encoding="utf-8")
            env_patch = {
                "NODE_ID": "runner-win-01",
                "TEMPLATES_ROOT": str(fallback),
                "RUNNER_STORAGE_DIR": str(root / "storage"),
                "RUNNER_LOGS_DIR": str(root / "logs"),
                "RUNNER_TEMPLATE_TERMINAL_PATH": str(fallback / "terminal64.exe"),
                "RUNNER_TEMPLATE_TERMINAL_PATH_DBGMARKETS": str(dbgmarkets / "terminal64.exe"),
            }
            request = {
                "slot_id": "template",
                "bundle": {
                    "account": {
                        "login": "100001",
                        "server": "DBGMarkets-Live",
                    },
                },
            }

            with patch.dict(os.environ, env_patch, clear=False):
                env = RunnerEnv()
                terminal_path, source = _template_terminal_path_for_request(env, request)

        self.assertEqual(terminal_path, str((dbgmarkets / "terminal64.exe").resolve()))
        self.assertEqual(source, "RUNNER_TEMPLATE_TERMINAL_PATH_DBGMARKETS")

    def test_other_broker_falls_back_to_global_template_terminal(self) -> None:
        with TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            fallback = root / "verify-generic-01"
            dbgmarkets = root / "verify-dbgmarkets-01"
            fallback.mkdir(parents=True)
            dbgmarkets.mkdir(parents=True)
            (fallback / "terminal64.exe").write_text("fallback", encoding="utf-8")
            (dbgmarkets / "terminal64.exe").write_text("dbgmarkets", encoding="utf-8")
            env_patch = {
                "NODE_ID": "runner-win-01",
                "TEMPLATES_ROOT": str(fallback),
                "RUNNER_STORAGE_DIR": str(root / "storage"),
                "RUNNER_LOGS_DIR": str(root / "logs"),
                "RUNNER_TEMPLATE_TERMINAL_PATH": str(fallback / "terminal64.exe"),
                "RUNNER_TEMPLATE_TERMINAL_PATH_DBGMARKETS": str(dbgmarkets / "terminal64.exe"),
            }
            request = {
                "slot_id": "template",
                "bundle": {
                    "broker": "Exness",
                    "account": {
                        "login": "463298561",
                        "server": "Exness-MT5Trial17",
                    },
                },
            }

            with patch.dict(os.environ, env_patch, clear=False):
                env = RunnerEnv()
                terminal_path, source = _template_terminal_path_for_request(env, request)

        self.assertEqual(terminal_path, str((fallback / "terminal64.exe").resolve()))
        self.assertEqual(source, "RUNNER_TEMPLATE_TERMINAL_PATH")

    def test_recycle_worker_terminal_accepts_verify_dbgmarkets_lane(self) -> None:
        with TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            lane = root / "templates" / "verify-dbgmarkets-01" / "terminal64.exe"
            runtime = root / "slots" / "slot_01" / "terminal64.exe"

            self.assertTrue(_is_worker_owned_verify_terminal_path(str(lane)))
            self.assertFalse(_is_worker_owned_verify_terminal_path(str(runtime)))

            with patch.dict(os.environ, {"RUNNER_TEMPLATE_VERIFICATION_RECYCLE_WORKER_TERMINAL": "1"}, clear=False):
                self.assertTrue(_recycle_worker_terminal_enabled(str(lane)))
                self.assertFalse(_recycle_worker_terminal_enabled(str(runtime)))

    def test_recycle_worker_terminal_stays_disabled_without_env_flag(self) -> None:
        with TemporaryDirectory() as tmpdir:
            lane = Path(tmpdir) / "templates" / "verify-dbgmarkets-01" / "terminal64.exe"
            with patch.dict(os.environ, {"RUNNER_TEMPLATE_VERIFICATION_RECYCLE_WORKER_TERMINAL": "0"}, clear=False):
                self.assertFalse(_recycle_worker_terminal_enabled(str(lane)))


if __name__ == "__main__":
    unittest.main()
