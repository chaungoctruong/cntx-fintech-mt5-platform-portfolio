from __future__ import annotations

import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

from runner.watchdog import (
    ChildState,
    EnterpriseWatchdog,
    MODE_COMPONENT_NAMES,
    RunnerComponent,
    build_component_catalog,
)


class _Clock:
    def __init__(self, now: float = 0.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


class _FakeRunningProcess:
    def __init__(self, pid: int = 999, returncode: int = 1) -> None:
        self.pid = pid
        self.returncode = returncode
        self._poll_value = None
        self.terminated = False
        self.killed = False

    def poll(self):
        return self._poll_value

    def terminate(self) -> None:
        self.terminated = True
        self._poll_value = self.returncode

    def wait(self, timeout=None):
        self._poll_value = self.returncode
        return self.returncode

    def kill(self) -> None:
        self.killed = True
        self._poll_value = self.returncode


class _FakeExitedProcess:
    def __init__(self, pid: int = 999, returncode: int = 1) -> None:
        self.pid = pid
        self.returncode = returncode

    def poll(self):
        return self.returncode


class _CaptureAlertPublisher:
    def __init__(self) -> None:
        self.payloads = []

    def publish(self, payload: dict) -> bool:
        self.payloads.append(dict(payload))
        return True


class WatchdogTests(unittest.TestCase):
    def _make_watchdog(self, *, now: float = 100.0) -> tuple[EnterpriseWatchdog, _Clock]:
        watchdog = EnterpriseWatchdog.__new__(EnterpriseWatchdog)
        watchdog.mode = "cluster"
        watchdog.running = True
        watchdog.base_delay = 5.0
        watchdog.max_delay = 60.0
        watchdog.stable_uptime_sec = 60.0
        watchdog.loop_sleep_sec = 2.0
        watchdog.stop_timeout_sec = 10.0
        watchdog.probe_timeout_sec = 1.0
        watchdog.health_failure_limit = 2
        watchdog.max_consecutive_failures = 5
        watchdog.escalation_cooldown_sec = 300.0
        watchdog.child_log_max_bytes = 10 * 1024 * 1024
        watchdog.child_log_backup_count = 3
        watchdog.alert_publisher = None
        watchdog.log = Mock()
        clock = _Clock(now)
        watchdog.clock = clock
        watchdog.sleep = lambda _: None
        return watchdog, clock

    def test_cluster_mode_is_available(self) -> None:
        self.assertIn("cluster", MODE_COMPONENT_NAMES)

    def test_cluster_component_builds_health_ports_from_env(self) -> None:
        with patch.dict(
            os.environ,
            {
                "RUNNER_API_HOST": "0.0.0.0",
                "RUNNER_API_PORT": "9911",
                "RUNNER_BRIDGE_HOST": "0.0.0.0",
                "RUNNER_BRIDGE_PORT": "19911",
                "RUNNER_PROFILE_CLASS": "heavy",
                "WATCHDOG_CLUSTER_START_GRACE_SEC": "45",
            },
            clear=False,
        ):
            cluster = build_component_catalog()["cluster"]

        self.assertEqual(cluster.cmd[-4:], ["--api-port", "9911", "--bridge-port", "19911"])
        self.assertEqual(cluster.health_ports, (("127.0.0.1", 9911), ("127.0.0.1", 19911)))
        self.assertEqual(cluster.startup_grace_sec, 45.0)

    def test_cluster_mode_supervises_node_control_not_mt5_startup(self) -> None:
        cluster = build_component_catalog()["cluster"]
        rendered = " ".join(cluster.cmd).lower()

        self.assertIn("runner.services.node_control", rendered)
        self.assertNotIn("interactive_prewarm", rendered)
        self.assertNotIn("open_15_slots_interactive", rendered)
        self.assertNotIn("warm_guard_15_slots", rendered)
        self.assertNotIn("terminal64.exe", rendered)

    def test_child_exit_schedules_exponential_backoff_restart(self) -> None:
        watchdog, clock = self._make_watchdog(now=100.0)
        state = ChildState(
            component=RunnerComponent("cluster", ["python"], "."),
            process=_FakeExitedProcess(returncode=1),
            started_at=95.0,
            consecutive_failures=1,
        )

        handled = watchdog._handle_child_exit(state)

        self.assertTrue(handled)
        self.assertIsNone(state.process)
        self.assertEqual(state.consecutive_failures, 2)
        self.assertEqual(state.next_start_ts, clock.now + 10.0)
        self.assertEqual(state.last_exit_reason, "child_exit")

    def test_restart_budget_uses_escalation_cooldown_after_threshold(self) -> None:
        watchdog, clock = self._make_watchdog(now=100.0)
        alerts = _CaptureAlertPublisher()
        watchdog.alert_publisher = alerts
        state = ChildState(
            component=RunnerComponent("cluster", ["python"], "."),
            process=_FakeExitedProcess(returncode=3),
            started_at=95.0,
            consecutive_failures=4,
        )

        handled = watchdog._handle_child_exit(state)

        self.assertTrue(handled)
        self.assertEqual(state.consecutive_failures, 5)
        self.assertEqual(state.next_start_ts, clock.now + 300.0)
        self.assertEqual(state.last_exit_reason, "child_exit")
        watchdog.log.error.assert_called()
        self.assertEqual(len(alerts.payloads), 1)
        self.assertEqual(alerts.payloads[0]["component"], "cluster")
        self.assertEqual(alerts.payloads[0]["reason"], "child_exit")
        self.assertEqual(alerts.payloads[0]["failure_count"], 5)

    def test_stable_uptime_resets_restart_budget_before_next_failure(self) -> None:
        watchdog, clock = self._make_watchdog(now=200.0)
        state = ChildState(
            component=RunnerComponent("cluster", ["python"], "."),
            process=_FakeExitedProcess(returncode=2),
            started_at=100.0,
            consecutive_failures=4,
        )

        handled = watchdog._handle_child_exit(state)

        self.assertTrue(handled)
        self.assertEqual(state.consecutive_failures, 1)
        self.assertEqual(state.next_start_ts, clock.now + 5.0)
        watchdog.log.error.assert_not_called()

    def test_cluster_health_probe_respects_startup_grace(self) -> None:
        watchdog, clock = self._make_watchdog(now=10.0)
        watchdog._probe_port = Mock(return_value=False)
        process = _FakeRunningProcess()
        state = ChildState(
            component=RunnerComponent(
                "cluster",
                ["python"],
                ".",
                health_ports=(("127.0.0.1", 8811),),
                startup_grace_sec=30.0,
            ),
            process=process,
            started_at=0.0,
        )

        watchdog._check_child_health(state, clock.now)

        watchdog._probe_port.assert_not_called()
        self.assertIs(state.process, process)
        self.assertEqual(state.health_failures, 0)

    def test_cluster_health_probe_recycles_after_threshold(self) -> None:
        watchdog, clock = self._make_watchdog(now=100.0)
        watchdog._probe_port = Mock(return_value=False)
        state = ChildState(
            component=RunnerComponent(
                "cluster",
                ["python"],
                ".",
                health_ports=(("127.0.0.1", 8811),),
                startup_grace_sec=0.0,
            ),
            process=_FakeRunningProcess(pid=777, returncode=9),
            started_at=0.0,
        )

        watchdog._check_child_health(state, clock.now)
        self.assertIsNotNone(state.process)
        self.assertEqual(state.health_failures, 1)

        watchdog._check_child_health(state, clock.now)

        self.assertIsNone(state.process)
        self.assertEqual(state.consecutive_failures, 1)
        self.assertEqual(state.last_exit_reason, "healthcheck_failed:127.0.0.1:8811")
        self.assertEqual(state.next_start_ts, clock.now + 5.0)

    def test_cluster_health_recovery_clears_failure_counter(self) -> None:
        watchdog, clock = self._make_watchdog(now=100.0)
        watchdog._probe_port = Mock(return_value=True)
        process = _FakeRunningProcess(pid=888, returncode=0)
        state = ChildState(
            component=RunnerComponent(
                "cluster",
                ["python"],
                ".",
                health_ports=(("127.0.0.1", 8811),),
                startup_grace_sec=0.0,
            ),
            process=process,
            started_at=0.0,
            health_failures=1,
        )

        watchdog._check_child_health(state, clock.now)

        self.assertIs(state.process, process)
        self.assertEqual(state.health_failures, 0)

    def test_child_stdout_log_rotates_before_append(self) -> None:
        watchdog, _clock = self._make_watchdog(now=100.0)
        watchdog.child_log_max_bytes = 8
        watchdog.child_log_backup_count = 2
        component = RunnerComponent("cluster", ["python"], ".")
        state = ChildState(component=component)
        with tempfile.TemporaryDirectory() as tmp:
            with patch("runner.watchdog.LOG_DIR", tmp):
                log_path = Path(tmp) / "cluster_stdout.log"
                log_path.write_text("0123456789", encoding="utf-8")

                handle = watchdog._open_child_log(state)
                handle.write("new\n")
                handle.close()

                self.assertEqual((Path(tmp) / "cluster_stdout.log.1").read_text(encoding="utf-8"), "0123456789")
                self.assertEqual(log_path.read_text(encoding="utf-8"), "new\n")


if __name__ == "__main__":
    unittest.main()
