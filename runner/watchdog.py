"""MANDATORY: Read repository-root AGENTS.md before editing architecture, runner control flow, or execution behavior."""

import argparse
import logging
import os
import signal
import socket
import subprocess
import sys
import time
from dataclasses import dataclass
from typing import TextIO


BASE_DIR = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.dirname(BASE_DIR)
APP_DIR = os.path.join(BASE_DIR, "app")
LOG_DIR = os.path.join(BASE_DIR, "logs")


@dataclass(frozen=True)
class RunnerComponent:
    name: str
    cmd: list[str]
    cwd: str
    health_ports: tuple[tuple[str, int], ...] = ()
    startup_grace_sec: float = 0.0


def _env_float(name: str, default: float) -> float:
    value = os.getenv(name)
    if value is None:
        return default
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _env_int(name: str, default: int) -> int:
    value = os.getenv(name)
    if value is None:
        return default
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _env_bool(name: str, default: bool = False) -> bool:
    value = os.getenv(name)
    if value is None:
        return default
    text = str(value).strip().lower()
    if not text:
        return default
    return text in {"1", "true", "yes", "on"}


def _load_repo_env_for_watchdog() -> None:
    try:
        from runner.app.shared.config import load_env

        load_env()
    except Exception:
        return


def _normalize_probe_host(host: str) -> str:
    host = (host or "").strip()
    if host in {"", "0.0.0.0", "::", "[::]"}:
        return "127.0.0.1"
    return host


def _cluster_python_executable() -> str:
    configured = (
        os.getenv("RUNNER_NODE_PYTHON")
        or os.getenv("RUNNER_MT5_WORKER_PYTHON")
        or os.getenv("RUNNER_WORKER_PYTHON")
    )
    candidates = [
        configured,
        os.path.join(REPO_ROOT, ".runtime", "Python312", "python.exe"),
        sys.executable,
    ]
    for candidate in candidates:
        if candidate and os.path.isfile(candidate):
            return candidate
    return sys.executable


def _build_cluster_component() -> RunnerComponent:
    runner_profile = os.getenv("RUNNER_PROFILE_CLASS", "normal")
    api_host = os.getenv("RUNNER_API_HOST", "127.0.0.1")
    api_port = _env_int("RUNNER_API_PORT", 8811)
    bridge_host = os.getenv("RUNNER_BRIDGE_HOST", "127.0.0.1")
    bridge_port = _env_int("RUNNER_BRIDGE_PORT", 18811)
    startup_grace_sec = _env_float("WATCHDOG_CLUSTER_START_GRACE_SEC", 30.0)
    return RunnerComponent(
        "cluster",
        [
            _cluster_python_executable(),
            "-m",
            "runner.services.node_control",
            "--runner-profile",
            runner_profile,
            "--api-port",
            str(api_port),
            "--bridge-port",
            str(bridge_port),
        ],
        REPO_ROOT,
        health_ports=(
            (_normalize_probe_host(api_host), api_port),
            (_normalize_probe_host(bridge_host), bridge_port),
        ),
        startup_grace_sec=startup_grace_sec,
    )


def _build_template_verification_worker_component() -> RunnerComponent:
    return RunnerComponent(
        "template_verification_worker",
        [
            _cluster_python_executable(),
            "-m",
            "runner.app.template_verification_worker",
            "--poll-sec",
            str(_env_float("RUNNER_TEMPLATE_VERIFICATION_WORKER_POLL_SEC", 0.1)),
        ],
        REPO_ROOT,
    )


def build_component_catalog() -> dict[str, RunnerComponent]:
    _load_repo_env_for_watchdog()
    return {
        "gateway": RunnerComponent("gateway", [sys.executable, "-m", "gateway.redis_listener"], APP_DIR),
        "orchestrator": RunnerComponent("orchestrator", [sys.executable, "-m", "orchestrator.job_watcher"], APP_DIR),
        "cluster": _build_cluster_component(),
        "template_verification_worker": _build_template_verification_worker_component(),
    }


ALL_COMPONENTS = build_component_catalog()
MODE_COMPONENT_NAMES = {
    "all": ("gateway", "orchestrator"),
    "gateway": ("gateway",),
    "orchestrator": ("orchestrator",),
    "cluster": ("cluster",),
}


def _component_names_for_mode(mode: str) -> tuple[str, ...]:
    names = list(MODE_COMPONENT_NAMES[mode])
    if mode == "cluster" and _env_bool("RUNNER_TEMPLATE_VERIFICATION_WORKER_ENABLED", False):
        names.append("template_verification_worker")
    return tuple(names)


@dataclass
class ChildState:
    component: RunnerComponent
    process: subprocess.Popen | None = None
    started_at: float = 0.0
    next_start_ts: float = 0.0
    consecutive_failures: int = 0
    health_failures: int = 0
    last_exit_code: int | None = None
    last_exit_reason: str | None = None
    log_handle: TextIO | None = None


class BackendWatchdogAlertPublisher:
    def __init__(self, *, mode: str, log: logging.Logger, alert_notifier=None) -> None:
        self._mode = mode
        self._log = log
        self._timeout_sec = max(0.5, _env_float("WATCHDOG_ALERT_TIMEOUT_SEC", 3.0))
        self._alert_notifier = alert_notifier

    def publish(self, payload: dict) -> bool:
        try:
            from runner.app.shared.config import RunnerEnv
            from runner.control_plane.client import LinuxBackendClient
            from runner.schemas.events import EventType, RunnerEvent

            env = RunnerEnv()
            event = RunnerEvent(
                event_type=EventType.RUNTIME_LOG,
                runner_id=str(env.node_id or ""),
                reason="watchdog_restart_budget_exhausted",
                message="watchdog_restart_budget_exhausted",
                payload={
                    "watchdog_mode": self._mode,
                    **dict(payload or {}),
                },
            )
            if self._alert_notifier is None:
                from runner.alerts.telegram import TelegramErrorNotifier

                self._alert_notifier = TelegramErrorNotifier(env)
            self._alert_notifier.notify_event(event, source="watchdog")
            client = LinuxBackendClient(env)
            if not client.enabled:
                return False
            client.post_event(event, timeout_sec=self._timeout_sec)
            return True
        except Exception as exc:
            self._log.warning("Watchdog escalation alert publish failed err=%s", exc)
            return False


class EnterpriseWatchdog:
    def __init__(
        self,
        mode: str,
        *,
        component_catalog: dict[str, RunnerComponent] | None = None,
        clock=time.monotonic,
        sleeper=time.sleep,
        alert_publisher=None,
    ) -> None:
        if mode not in MODE_COMPONENT_NAMES:
            raise ValueError(f"Unsupported watchdog mode: {mode}")
        self.mode = mode
        self.running = True
        self.clock = clock
        self.sleep = sleeper
        self.base_delay = _env_float("WATCHDOG_BASE_DELAY_SEC", 5.0)
        self.max_delay = _env_float("WATCHDOG_MAX_DELAY_SEC", 120.0)
        self.stable_uptime_sec = _env_float("WATCHDOG_STABLE_UPTIME_SEC", 60.0)
        self.loop_sleep_sec = _env_float("WATCHDOG_LOOP_SLEEP_SEC", 2.0)
        self.stop_timeout_sec = _env_float("WATCHDOG_STOP_TIMEOUT_SEC", 10.0)
        self.probe_timeout_sec = _env_float("WATCHDOG_CLUSTER_PROBE_TIMEOUT_SEC", 1.0)
        self.health_failure_limit = max(1, _env_int("WATCHDOG_CLUSTER_HEALTH_FAILURE_LIMIT", 3))
        self.max_consecutive_failures = max(0, _env_int("WATCHDOG_MAX_CONSECUTIVE_FAILURES", 5))
        self.escalation_cooldown_sec = max(
            self.max_delay,
            _env_float("WATCHDOG_ESCALATION_COOLDOWN_SEC", 300.0),
        )
        self.child_log_max_bytes = max(0, _env_int("WATCHDOG_CHILD_LOG_MAX_BYTES", 10 * 1024 * 1024))
        self.child_log_backup_count = max(0, _env_int("WATCHDOG_CHILD_LOG_BACKUP_COUNT", 3))
        catalog = component_catalog or build_component_catalog()
        components = [catalog[name] for name in _component_names_for_mode(mode)]
        self.children = {component.name: ChildState(component) for component in components}
        self.log = self._build_logger()
        self.alert_publisher = alert_publisher if alert_publisher is not None else BackendWatchdogAlertPublisher(
            mode=self.mode,
            log=self.log,
        )

    def _build_logger(self) -> logging.Logger:
        os.makedirs(LOG_DIR, exist_ok=True)
        logger = logging.getLogger(f"watchdog.{self.mode}")
        logger.setLevel(logging.INFO)
        logger.handlers.clear()
        logger.propagate = False
        formatter = logging.Formatter(
            fmt=f"%(asctime)s | [WATCHDOG:{self.mode.upper()}] | %(levelname)s | %(message)s"
        )
        stream_handler = logging.StreamHandler(sys.stdout)
        stream_handler.setFormatter(formatter)
        file_handler = logging.FileHandler(os.path.join(LOG_DIR, f"watchdog_{self.mode}.log"), encoding="utf-8")
        file_handler.setFormatter(formatter)
        logger.addHandler(stream_handler)
        logger.addHandler(file_handler)
        return logger

    def handle_shutdown(self, signum, frame) -> None:
        self.log.info("Received shutdown signal=%s. Stopping runner children...", signum)
        self.running = False
        self._stop_all_children()
        raise SystemExit(0)

    def _child_log_path(self, component: RunnerComponent) -> str:
        return os.path.join(LOG_DIR, f"{component.name}_stdout.log")

    def _rotate_child_log_if_needed(self, path: str) -> None:
        if self.child_log_max_bytes <= 0 or self.child_log_backup_count <= 0:
            return
        if not os.path.isfile(path):
            return
        try:
            if os.path.getsize(path) < self.child_log_max_bytes:
                return
            for index in range(self.child_log_backup_count - 1, 0, -1):
                src = f"{path}.{index}"
                dst = f"{path}.{index + 1}"
                if os.path.exists(dst):
                    os.remove(dst)
                if os.path.exists(src):
                    os.replace(src, dst)
            first = f"{path}.1"
            if os.path.exists(first):
                os.remove(first)
            os.replace(path, first)
        except OSError as exc:
            self.log.warning("Child stdout log rotation failed path=%s err=%s", path, exc)

    def _open_child_log(self, state: ChildState) -> TextIO:
        os.makedirs(LOG_DIR, exist_ok=True)
        path = self._child_log_path(state.component)
        self._rotate_child_log_if_needed(path)
        return open(path, "a", encoding="utf-8", buffering=1)

    def _close_child_log(self, state: ChildState) -> None:
        handle = state.log_handle
        state.log_handle = None
        if handle is None:
            return
        try:
            handle.flush()
        except Exception:
            pass
        try:
            handle.close()
        except Exception:
            pass

    def _restart_delay(self, consecutive_failures: int) -> float:
        exponent = max(0, consecutive_failures - 1)
        return min(self.base_delay * (2**exponent), self.max_delay)

    def _start_child(self, state: ChildState) -> None:
        self._close_child_log(state)
        child_log = self._open_child_log(state)
        creationflags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) if os.name == "nt" else 0
        child_env = os.environ.copy()
        child_env.setdefault("PYTHONUNBUFFERED", "1")
        proc = subprocess.Popen(
            state.component.cmd,
            cwd=state.component.cwd,
            stdout=child_log,
            stderr=child_log,
            env=child_env,
            creationflags=creationflags,
        )
        state.log_handle = child_log
        state.process = proc
        state.started_at = self.clock()
        state.health_failures = 0
        state.next_start_ts = 0.0
        self.log.info(
            "Started component=%s pid=%s cmd=%s cwd=%s log=%s",
            state.component.name,
            proc.pid,
            " ".join(state.component.cmd),
            state.component.cwd,
            self._child_log_path(state.component),
        )

    def _transition_to_restart(self, state: ChildState, *, exit_code: int | None, reason: str) -> None:
        uptime_sec = max(0.0, self.clock() - state.started_at)
        if uptime_sec >= self.stable_uptime_sec:
            state.consecutive_failures = 0

        state.consecutive_failures += 1
        state.health_failures = 0
        state.last_exit_code = exit_code
        state.last_exit_reason = reason
        delay = self._restart_delay(state.consecutive_failures)
        if self.max_consecutive_failures and state.consecutive_failures >= self.max_consecutive_failures:
            delay = max(delay, self.escalation_cooldown_sec)
            self.log.error(
                "Component restart budget exhausted component=%s code=%s reason=%s failure_count=%s cooldown_sec=%.1f",
                state.component.name,
                exit_code,
                reason,
                state.consecutive_failures,
                delay,
            )
            self._publish_restart_budget_exhausted(
                state,
                exit_code=exit_code,
                reason=reason,
                cooldown_sec=delay,
            )
        pid = getattr(state.process, "pid", None)
        self._close_child_log(state)
        state.process = None
        state.next_start_ts = self.clock() + delay
        self.log.warning(
            "Component restart scheduled component=%s pid=%s code=%s reason=%s uptime_sec=%.1f failure_count=%s restart_in_sec=%.1f",
            state.component.name,
            pid,
            exit_code,
            reason,
            uptime_sec,
            state.consecutive_failures,
            delay,
        )

    def _publish_restart_budget_exhausted(
        self,
        state: ChildState,
        *,
        exit_code: int | None,
        reason: str,
        cooldown_sec: float,
    ) -> None:
        publisher = getattr(self, "alert_publisher", None)
        if publisher is None:
            return
        payload = {
            "component": state.component.name,
            "exit_code": exit_code,
            "reason": reason,
            "failure_count": state.consecutive_failures,
            "cooldown_sec": float(cooldown_sec),
            "health_failures": state.health_failures,
        }
        try:
            publisher.publish(payload)
        except Exception as exc:
            self.log.warning("Watchdog escalation alert publisher failed err=%s", exc)

    def _handle_child_exit(self, state: ChildState) -> bool:
        proc = state.process
        if proc is None:
            return False
        exit_code = proc.poll()
        if exit_code is None:
            return False
        self._transition_to_restart(state, exit_code=exit_code, reason="child_exit")
        return True

    def _terminate_process(self, state: ChildState, *, kill_reason: str) -> int | None:
        proc = state.process
        if proc is None:
            return None
        try:
            proc.terminate()
            proc.wait(timeout=self.stop_timeout_sec)
        except subprocess.TimeoutExpired:
            self.log.warning(
                "Child did not stop in time component=%s pid=%s reason=%s timeout_sec=%.1f. Killing.",
                state.component.name,
                proc.pid,
                kill_reason,
                self.stop_timeout_sec,
            )
            proc.kill()
            proc.wait(timeout=max(1.0, self.stop_timeout_sec / 2))
        except Exception as exc:
            self.log.warning(
                "Child stop failed component=%s pid=%s reason=%s err=%s",
                state.component.name,
                getattr(proc, "pid", "?"),
                kill_reason,
                exc,
            )
        return proc.poll()

    def _stop_child(self, state: ChildState, *, schedule_restart: bool = False, reason: str = "watchdog_stop") -> None:
        if state.process is None:
            state.health_failures = 0
            self._close_child_log(state)
            return
        exit_code = self._terminate_process(state, kill_reason=reason)
        if schedule_restart:
            self._transition_to_restart(state, exit_code=exit_code, reason=reason)
            return
        state.last_exit_code = exit_code
        state.last_exit_reason = reason
        state.process = None
        state.started_at = 0.0
        state.next_start_ts = 0.0
        state.health_failures = 0
        self._close_child_log(state)

    def _probe_port(self, host: str, port: int) -> bool:
        try:
            with socket.create_connection((host, port), timeout=self.probe_timeout_sec):
                return True
        except OSError:
            return False

    def _check_child_health(self, state: ChildState, now: float) -> None:
        proc = state.process
        if proc is None:
            return
        if not state.component.health_ports:
            return
        if now - state.started_at < state.component.startup_grace_sec:
            return

        failed_targets = [
            f"{host}:{port}" for host, port in state.component.health_ports if not self._probe_port(host, port)
        ]
        if not failed_targets:
            if state.health_failures:
                self.log.info(
                    "Component health recovered component=%s pid=%s failures_before_recovery=%s",
                    state.component.name,
                    proc.pid,
                    state.health_failures,
                )
            state.health_failures = 0
            return

        state.health_failures += 1
        self.log.warning(
            "Component health probe failed component=%s pid=%s failed_targets=%s failure_count=%s threshold=%s",
            state.component.name,
            proc.pid,
            ",".join(failed_targets),
            state.health_failures,
            self.health_failure_limit,
        )
        if state.health_failures < self.health_failure_limit:
            return

        self.log.error(
            "Component unhealthy threshold reached component=%s pid=%s failed_targets=%s. Recycling child.",
            state.component.name,
            proc.pid,
            ",".join(failed_targets),
        )
        self._stop_child(state, schedule_restart=True, reason=f"healthcheck_failed:{','.join(failed_targets)}")

    def _stop_all_children(self) -> None:
        for state in self.children.values():
            self._stop_child(state)

    def run(self) -> None:
        signal.signal(signal.SIGINT, self.handle_shutdown)
        signal.signal(signal.SIGTERM, self.handle_shutdown)
        if hasattr(signal, "SIGBREAK"):
            signal.signal(signal.SIGBREAK, self.handle_shutdown)

        self.log.info("=== CNTX WATCHDOG STARTED ===")
        self.log.info(
            "Mode=%s supervising components=%s base_delay_sec=%.1f max_delay_sec=%.1f stable_uptime_sec=%.1f health_failure_limit=%s max_consecutive_failures=%s escalation_cooldown_sec=%.1f",
            self.mode,
            ", ".join(self.children.keys()),
            self.base_delay,
            self.max_delay,
            self.stable_uptime_sec,
            self.health_failure_limit,
            self.max_consecutive_failures,
            self.escalation_cooldown_sec,
        )

        while self.running:
            now = self.clock()
            try:
                for state in self.children.values():
                    if state.process is not None:
                        if self._handle_child_exit(state):
                            continue
                        self._check_child_health(state, now)
                        continue
                    if now < state.next_start_ts:
                        continue
                    self._start_child(state)
            except Exception as exc:
                self.log.exception("Watchdog loop error: %s", exc)
                self.sleep(self.base_delay)
                continue
            self.sleep(self.loop_sleep_sec)


def parse_args() -> argparse.Namespace:
    ap = argparse.ArgumentParser(description="CNTx labs runner watchdog")
    ap.add_argument("--mode", choices=sorted(MODE_COMPONENT_NAMES.keys()), default="cluster")
    return ap.parse_args()


if __name__ == "__main__":
    args = parse_args()
    EnterpriseWatchdog(mode=args.mode).run()
