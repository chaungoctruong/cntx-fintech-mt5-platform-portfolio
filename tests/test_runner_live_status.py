from __future__ import annotations

import os
import unittest
from pathlib import Path
from unittest import mock

from runner.app.runner_live_status import _is_runner_owned_terminal, _policy_target_session_id, _session_is_allowed


class RunnerLiveStatusTests(unittest.TestCase):
    def test_runner_owned_terminal_matches_configured_root(self) -> None:
        roots = [Path("C:/hethongspider/spider-windows/engineer/slots").resolve()]

        self.assertTrue(
            _is_runner_owned_terminal(
                "C:/hethongspider/spider-windows/engineer/slots/slot_01/terminal64.exe",
                roots,
            )
        )

    def test_foreign_terminal_is_not_runner_owned(self) -> None:
        roots = [Path("C:/hethongspider/spider-windows/engineer/slots").resolve()]

        self.assertFalse(
            _is_runner_owned_terminal(
                "C:/mt5_leaderboard_runtime_fast/terminal64.exe",
                roots,
            )
        )

    def test_session_zero_is_never_allowed(self) -> None:
        self.assertFalse(_session_is_allowed(0, 2))
        self.assertFalse(_session_is_allowed(None, 2))

    def test_non_target_session_is_rejected_when_policy_is_set(self) -> None:
        self.assertTrue(_session_is_allowed(2, 2))
        self.assertFalse(_session_is_allowed(3, 2))
        self.assertTrue(_session_is_allowed(3, None))

    @mock.patch.dict(os.environ, {"HETHONGSPIDER_MT5_TARGET_SESSION_ID": "0"}, clear=False)
    @mock.patch("runner.app.runner_live_status._current_process_session_id", return_value=2)
    def test_policy_target_ignores_session_zero_env(self, _current_session_mock: mock.Mock) -> None:
        self.assertEqual(_policy_target_session_id(), 2)

    @mock.patch.dict(os.environ, {}, clear=False)
    @mock.patch("runner.app.runner_live_status._current_process_session_id", return_value=2)
    @mock.patch("runner.app.runner_live_status._session_policy_path")
    def test_policy_target_ignores_session_zero_file(
        self,
        policy_path_mock: mock.Mock,
        _current_session_mock: mock.Mock,
    ) -> None:
        policy_path_mock.return_value.is_file.return_value = True
        policy_path_mock.return_value.read_text.return_value = '{"target_session_id": 0}'

        self.assertEqual(_policy_target_session_id(), 2)

    @mock.patch.dict(os.environ, {}, clear=False)
    @mock.patch("runner.app.runner_live_status._infer_target_session_id", return_value=2)
    @mock.patch("runner.app.runner_live_status._current_process_session_id", return_value=0)
    @mock.patch("runner.app.runner_live_status._session_policy_path")
    def test_policy_target_falls_back_to_inferred_runner_session(
        self,
        policy_path_mock: mock.Mock,
        _current_session_mock: mock.Mock,
        infer_mock: mock.Mock,
    ) -> None:
        policy_path_mock.return_value.is_file.return_value = False
        roots = [Path("C:/hethongspider/spider-windows/engineer/slots").resolve()]

        self.assertEqual(_policy_target_session_id(roots), 2)
        infer_mock.assert_called_once_with(roots)

    @mock.patch.dict(os.environ, {"HETHONGSPIDER_MT5_TARGET_SESSION_ID": "2"}, clear=False)
    @mock.patch("runner.app.runner_live_status._current_process_session_id", return_value=5)
    @mock.patch("runner.app.runner_live_status._session_policy_path")
    def test_policy_target_prefers_valid_env_over_file_and_current(
        self,
        policy_path_mock: mock.Mock,
        _current_session_mock: mock.Mock,
    ) -> None:
        policy_path_mock.return_value.is_file.return_value = True
        policy_path_mock.return_value.read_text.return_value = '{"target_session_id": 4}'

        self.assertEqual(_policy_target_session_id(), 2)


if __name__ == "__main__":
    unittest.main()
