from __future__ import annotations

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from runner.app import interactive_prewarm


class InteractivePrewarmTests(unittest.TestCase):
    def _fake_env(self) -> SimpleNamespace:
        return SimpleNamespace(
            max_slots=15,
            mt5_instances_dir=str(Path("C:/hethongspider/spider-windows/engineer/slots")),
            templates_root=str(Path("C:/hethongspider/spider-windows/engineer/templates")),
            session_shard_slot_ids=[],
        )

    def test_main_rejects_session_zero_before_any_launch(self) -> None:
        with (
            patch.object(interactive_prewarm, "load_env"),
            patch.object(interactive_prewarm, "ensure_required_env"),
            patch.object(interactive_prewarm, "RunnerEnv", return_value=self._fake_env()),
            patch.object(
                interactive_prewarm,
                "_default_slots_root",
                return_value=Path("C:/hethongspider/spider-windows/engineer/slots"),
            ),
            patch.object(interactive_prewarm, "_current_process_session_id", return_value=0),
            patch.object(interactive_prewarm, "_prepare_and_launch_slot") as launch_mock,
        ):
            with self.assertRaises(SystemExit) as raised:
                interactive_prewarm.main()

        self.assertEqual(str(raised.exception), "interactive_prewarm_requires_interactive_session")
        launch_mock.assert_not_called()

    def test_main_rejects_session_mismatch_before_any_launch(self) -> None:
        with (
            patch.object(interactive_prewarm, "load_env"),
            patch.object(interactive_prewarm, "ensure_required_env"),
            patch.object(interactive_prewarm, "RunnerEnv", return_value=self._fake_env()),
            patch.object(
                interactive_prewarm,
                "_default_slots_root",
                return_value=Path("C:/hethongspider/spider-windows/engineer/slots"),
            ),
            patch.object(interactive_prewarm, "_current_process_session_id", return_value=3),
            patch.object(interactive_prewarm, "_policy_target_session_id", return_value=2),
            patch.object(interactive_prewarm, "_prepare_and_launch_slot") as launch_mock,
        ):
            with self.assertRaises(SystemExit) as raised:
                interactive_prewarm.main()

        self.assertEqual(
            str(raised.exception),
            "interactive_prewarm_session_mismatch current=3 target=2",
        )
        launch_mock.assert_not_called()

    def test_prepare_and_launch_slot_escalates_to_template_sync_after_first_self_exit(self) -> None:
        with TemporaryDirectory() as tmpdir:
            slot_dir = Path(tmpdir) / "slot_01"
            templates_root = Path(tmpdir) / "templates"
            slot_dir.mkdir(parents=True, exist_ok=True)
            templates_root.mkdir(parents=True, exist_ok=True)
            (slot_dir / "terminal64.exe").write_text("binary", encoding="utf-8")

            sanitize_calls: list[dict[str, object]] = []

            def _capture_sanitize(*args, **kwargs):
                sanitize_calls.append(dict(kwargs))

            with (
                patch.object(interactive_prewarm, "kill_existing_terminal"),
                patch.object(interactive_prewarm, "_slot_has_core_runtime", return_value=True),
                patch.object(interactive_prewarm, "sanitize_slot_for_warm_prewarm", side_effect=_capture_sanitize),
                patch.object(interactive_prewarm, "prepare_files"),
                patch.object(interactive_prewarm, "_launch_terminal"),
                patch.object(interactive_prewarm, "_find_running_pid", side_effect=[None, 1234]),
                patch.object(interactive_prewarm.time, "sleep"),
            ):
                result = interactive_prewarm._prepare_and_launch_slot(
                    slot_dir,
                    templates_root,
                    stagger_sec=0.0,
                    settle_sec=0.0,
                    stable_sec=0.0,
                    max_attempts=2,
                )

        self.assertTrue(result.running)
        self.assertEqual(result.pid, 1234)
        self.assertEqual(len(sanitize_calls), 2)
        self.assertIsNone(sanitize_calls[0].get("templates_root"))
        self.assertEqual(sanitize_calls[1].get("templates_root"), str(templates_root))


if __name__ == "__main__":
    unittest.main()
