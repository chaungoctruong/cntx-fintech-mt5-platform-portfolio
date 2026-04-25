from __future__ import annotations

import logging
import json
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from runner.app.worker.bot_runner import warm_pool
from tests.test_support import runner_test_env


class WarmPoolTests(unittest.TestCase):
    def test_post_job_warm_transition_rebuilds_when_parking_is_unusable(self) -> None:
        cfg = SimpleNamespace(
            warm_reinit_after_job=False,
            no_parking_mode=False,
            parking_enabled=True,
            parking_on_soft_detach=True,
            parking_login=0,
            parking_password="",
            parking_server="",
        )
        with runner_test_env() as (env, root):
            slot_dir = str((root / "instances" / "slot_01").resolve())
            with (
                patch.object(warm_pool, "_runner_env_storage", return_value=cfg),
                patch.object(warm_pool, "_rebuild_idle_warm_terminal", return_value=True) as rebuild_mock,
                patch.object(warm_pool, "prepare_files") as prepare_mock,
            ):
                ok = warm_pool._post_job_warm_transition(
                    "slot_01",
                    "slot_01",
                    slot_dir,
                    env,
                    logging.getLogger("warm-pool-test"),
                )

        self.assertTrue(ok)
        rebuild_mock.assert_called_once()
        prepare_mock.assert_not_called()

    def test_post_job_warm_transition_keeps_zero_kill_path_when_parking_is_usable(self) -> None:
        cfg = SimpleNamespace(
            warm_reinit_after_job=False,
            no_parking_mode=False,
            parking_enabled=True,
            parking_on_soft_detach=True,
            parking_login=12345,
            parking_password="secret",
            parking_server="Exness-MT5Trial17",
        )
        with runner_test_env() as (env, root):
            slot_dir = str((root / "instances" / "slot_01").resolve())
            with (
                patch.object(warm_pool, "_runner_env_storage", return_value=cfg),
                patch.object(warm_pool, "_rebuild_idle_warm_terminal", return_value=True) as rebuild_mock,
                patch.object(warm_pool, "prepare_files") as prepare_mock,
            ):
                ok = warm_pool._post_job_warm_transition(
                    "slot_01",
                    "slot_01",
                    slot_dir,
                    env,
                    logging.getLogger("warm-pool-test"),
                )

        self.assertTrue(ok)
        prepare_mock.assert_called_once()
        rebuild_mock.assert_not_called()

    def test_post_job_warm_transition_does_not_seed_parking_over_sticky_slot(self) -> None:
        cfg = SimpleNamespace(
            warm_reinit_after_job=False,
            no_parking_mode=False,
            parking_enabled=True,
            parking_on_soft_detach=True,
            parking_login=415572012,
            parking_password="secret",
            parking_server="Exness-MT5Trial14",
            parking_allow_trading=False,
        )
        with runner_test_env() as (env, root):
            cfg.storage_dir = env.storage_dir
            slot_registry = env.storage_dir / "slot_registry"
            slot_registry.mkdir(parents=True, exist_ok=True)
            (slot_registry / "slot_01.json").write_text(
                json.dumps(
                    {
                        "slot_id": "slot_01",
                        "runner_id": env.node_id,
                        "runner_profile": "normal",
                        "state": "READY",
                        "sticky_account_id": "account-user",
                        "binding": None,
                        "metadata": {},
                    }
                ),
                encoding="utf-8",
            )
            slot_dir = str((root / "instances" / "slot_01").resolve())
            with (
                patch.object(warm_pool, "_runner_env_storage", return_value=cfg),
                patch.object(warm_pool, "_rebuild_idle_warm_terminal", return_value=True) as rebuild_mock,
                patch.object(warm_pool, "prepare_files") as prepare_mock,
            ):
                ok = warm_pool._post_job_warm_transition(
                    "slot_01",
                    "slot_01",
                    slot_dir,
                    env,
                    logging.getLogger("warm-pool-test"),
                )

        self.assertTrue(ok)
        prepare_mock.assert_not_called()
        rebuild_mock.assert_not_called()

    def test_rebuild_idle_warm_terminal_starts_without_parking_credentials(self) -> None:
        cfg = SimpleNamespace(
            no_parking_mode=False,
            parking_enabled=True,
            parking_on_soft_detach=True,
            parking_login=0,
            parking_password="",
            parking_server="",
        )
        with runner_test_env() as (env, root):
            slot_dir = str((root / "instances" / "slot_01").resolve())
            with (
                patch.object(warm_pool, "_runner_env_storage", return_value=cfg),
                patch.object(warm_pool, "sanitize_slot_for_warm_prewarm") as sanitize_mock,
                patch.object(warm_pool, "prepare_files") as prepare_mock,
                patch.object(warm_pool, "_safe_mt5_init_with_retry", return_value=True) as init_mock,
            ):
                ok = warm_pool._rebuild_idle_warm_terminal(
                    "slot_01",
                    "slot_01",
                    slot_dir,
                    env,
                    logging.getLogger("warm-pool-test"),
                )

        self.assertTrue(ok)
        sanitize_mock.assert_called_once()
        prepare_mock.assert_called_once()
        init_mock.assert_called_once()

    def test_run_warm_loop_keeps_running_in_no_parking_mode(self) -> None:
        cfg = SimpleNamespace(
            disable_warm_standby=False,
            no_parking_mode=True,
        )
        with runner_test_env() as (env, root):
            templates_root = root / "templates"
            (templates_root / "terminal64.exe").write_text("template-binary", encoding="utf-8")
            (templates_root / "config").mkdir(parents=True, exist_ok=True)
            (templates_root / "config" / "servers.dat").write_text("servers", encoding="utf-8")
            with (
                patch.object(warm_pool, "_runner_env_storage", return_value=cfg),
                patch.object(warm_pool, "_rebuild_idle_warm_terminal", return_value=False) as rebuild_mock,
            ):
                warm_pool.run_warm_loop("slot_01", env, logging.getLogger("warm-pool-test"))

        rebuild_mock.assert_called_once()


if __name__ == "__main__":
    unittest.main()
