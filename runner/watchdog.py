import argparse
import logging
import os
import signal
import subprocess
import sys
import time
from dataclasses import dataclass


BASE_DIR = os.path.dirname(os.path.abspath(__file__))
APP_DIR = os.path.join(BASE_DIR, "app")
LOG_DIR = os.path.join(BASE_DIR, "logs")


@dataclass(frozen=True)
class RunnerComponent:
    name: str
    cmd: list[str]
    cwd: str


ALL_COMPONENTS = {
    "gateway": RunnerComponent("gateway", [sys.executable, "-m", "gateway.redis_listener"], APP_DIR),
    "orchestrator": RunnerComponent("orchestrator", [sys.executable, "-m", "orchestrator.job_watcher"], APP_DIR),
}
MODE_COMPONENT_NAMES = {
    "all": ("gateway", "orchestrator"),
    "gateway": ("gateway",),
    "orchestrator": ("orchestrator",),
}


@dataclass
class ChildState:
    component: RunnerComponent
    process: subprocess.Popen | None = None
    started_at: float = 0.0
    next_start_ts: float = 0.0
    consecutive_failures: int = 0


class EnterpriseWatchdog:
    def __init__(self, mode: str) -> None:
        if mode not in MODE_COMPONENT_NAMES:
            raise ValueError(f"Unsupported watchdog mode: {mode}")
        self.mode = mode
        self.running = True
        self.base_delay = 5.0
        self.max_delay = 60.0
        components = [ALL_COMPONENTS[name] for name in MODE_COMPONENT_NAMES[mode]]
        self.children = {component.name: ChildState(component) for component in components}
        self.log = self._build_logger()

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

    def _start_child(self, state: ChildState) -> None:
        proc = subprocess.Popen(state.component.cmd, cwd=state.component.cwd, stdout=None, stderr=None)
        state.process = proc
        state.started_at = time.monotonic()
        self.log.info(
            "Started component=%s pid=%s cmd=%s cwd=%s",
            state.component.name,
            proc.pid,
            " ".join(state.component.cmd),
            state.component.cwd,
        )

    def _handle_child_exit(self, state: ChildState) -> None:
        proc = state.process
        if proc is None:
            return
        exit_code = proc.poll()
        if exit_code is None:
            return

        uptime_sec = max(0.0, time.monotonic() - state.started_at)
        if uptime_sec >= 60.0:
            state.consecutive_failures = 0

        state.consecutive_failures += 1
        delay = min(self.base_delay * state.consecutive_failures, self.max_delay)
        self.log.warning(
            "Component exited component=%s pid=%s code=%s uptime_sec=%.1f restart_in_sec=%.1f",
            state.component.name,
            proc.pid,
            exit_code,
            uptime_sec,
            delay,
        )
        state.process = None
        state.next_start_ts = time.monotonic() + delay

    def _stop_child(self, state: ChildState) -> None:
        proc = state.process
        state.process = None
        if proc is None:
            return
        try:
            proc.terminate()
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            self.log.warning("Child did not stop in time component=%s pid=%s. Killing.", state.component.name, proc.pid)
            proc.kill()
        except Exception as exc:
            self.log.warning(
                "Child stop failed component=%s pid=%s err=%s",
                state.component.name,
                getattr(proc, "pid", "?"),
                exc,
            )

    def _stop_all_children(self) -> None:
        for state in self.children.values():
            self._stop_child(state)

    def run(self) -> None:
        signal.signal(signal.SIGINT, self.handle_shutdown)
        signal.signal(signal.SIGTERM, self.handle_shutdown)
        if hasattr(signal, "SIGBREAK"):
            signal.signal(signal.SIGBREAK, self.handle_shutdown)

        self.log.info("=== SPIDER WATCHDOG STARTED ===")
        self.log.info("Mode=%s supervising components=%s", self.mode, ", ".join(self.children.keys()))

        while self.running:
            now = time.monotonic()
            try:
                for state in self.children.values():
                    if state.process is not None:
                        self._handle_child_exit(state)
                        continue
                    if now < state.next_start_ts:
                        continue
                    self._start_child(state)
            except Exception as exc:
                self.log.exception("Watchdog loop error: %s", exc)
                time.sleep(self.base_delay)
                continue
            time.sleep(2.0)


def parse_args() -> argparse.Namespace:
    ap = argparse.ArgumentParser(description="Spider runner watchdog")
    ap.add_argument("--mode", choices=sorted(MODE_COMPONENT_NAMES.keys()), default="all")
    return ap.parse_args()


if __name__ == "__main__":
    args = parse_args()
    EnterpriseWatchdog(mode=args.mode).run()
