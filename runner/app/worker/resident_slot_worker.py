"""Resident worker ownership model for MT5 runtime slots.

This is the product-grade replacement for short-lived IPC_READY provisioning.
The resident worker owns one slot, keeps its terminal lifecycle warm, and is
the only process allowed to mark the slot IPC_READY for START_BOT selection.

Scale invariant: 1 account -> 1 slot -> 1 terminal64.exe -> 1 resident worker.
Credentials come from the secure runtime command/secret path, whose source of
truth is the control plane/PostgreSQL; do not persist plaintext passwords here.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Callable

_repo_root = Path(__file__).resolve().parents[3]
if str(_repo_root) not in sys.path:
    sys.path.insert(0, str(_repo_root))

from runner.app.shared.config import RunnerEnv, ensure_required_env, load_env
from runner.app.shared.terminal_ipc_lock import slot_terminal_ipc_lock
from runner.app.worker.bot_runner.mt5_core import (
    MT5IPCHealthResult,
    check_mt5_ipc_health,
    cleanup_transient_mt5_provisioning_config,
    prelaunch_mt5_with_runtime_credentials,
    _spawn_mt5_subprocess,
)
from runner.models.slot_runtime import SlotFailureCategory, SlotRuntimeRecord, SlotState, SlotStateMachine
from runner.slot_manager.state_store import SlotStateStore


PRODUCT_DEFAULT_IPC_ATTEMPTS = 1
PRODUCT_MAX_IPC_ATTEMPTS = 2
PRODUCT_DEFAULT_IPC_TIMEOUT_SEC = 45.0
PRODUCT_MAX_IPC_TIMEOUT_SEC = 60.0


@dataclass(slots=True)
class ResidentWorkerResult:
    slot_id: str
    terminal_path: str
    broker: str
    server: str
    state: str
    ipc_ready: bool
    attempts: int
    status: str
    reason: str = ""
    manifest_path: str = ""

    def to_dict(self) -> dict[str, object]:
        return asdict(self)


def _mask_login(login: object) -> str:
    text = str(login or "").strip()
    if len(text) <= 4:
        return "***"
    return f"{text[:2]}***{text[-2:]}"


def _manifest_path(slot_dir: Path) -> Path:
    return slot_dir / "slot_manifest.json"


def _write_manifest(slot_dir: Path, payload: dict[str, object]) -> Path:
    path = _manifest_path(slot_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    current: dict[str, object] = {}
    if path.is_file():
        try:
            loaded = json.loads(path.read_text(encoding="utf-8-sig"))
            if isinstance(loaded, dict):
                current = loaded
        except Exception:
            current = {}
    current.update(payload)
    path.write_text(json.dumps(current, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def _store_for(env: RunnerEnv) -> SlotStateStore:
    return SlotStateStore(env.storage_dir / "slot_registry", env.node_id, os.getenv("RUNNER_PROFILE_CLASS", "normal"))


def _transition_or_set(record: SlotRuntimeRecord, state: SlotState, *, store: SlotStateStore, reason: str = "", error: str = "") -> None:
    machine = SlotStateMachine(record, persist=store.save)
    if machine.can_transition(state):
        machine.transition(state, reason=reason, error=error)
        return
    record.state = state
    record.last_reason = reason
    record.last_error = error
    record.updated_at = time.time()
    record.state_version += 1
    store.save(record)


class ResidentSlotWorker:
    def __init__(
        self,
        *,
        env: RunnerEnv,
        slot_id: str,
        terminal_path: str,
        broker: str,
        server: str,
        login: object,
        password: str,
        max_attempts: int = PRODUCT_DEFAULT_IPC_ATTEMPTS,
        timeout_sec: float = PRODUCT_DEFAULT_IPC_TIMEOUT_SEC,
        healthcheck: Callable[..., MT5IPCHealthResult] = check_mt5_ipc_health,
        prelauncher: Callable[..., tuple[bool, str]] | None = None,
        prelaunch_mode: str = "auto",
        log: logging.Logger | None = None,
    ) -> None:
        self.env = env
        self.slot_id = slot_id
        self.terminal_path = str(Path(terminal_path).resolve())
        self.slot_dir = Path(self.terminal_path).parent
        self.broker = str(broker or "").strip()
        self.server = str(server or "").strip()
        self.login = login
        self.password = str(password or "")
        self.max_attempts = max(1, min(PRODUCT_MAX_IPC_ATTEMPTS, int(max_attempts or PRODUCT_DEFAULT_IPC_ATTEMPTS)))
        self.timeout_sec = max(5.0, min(PRODUCT_MAX_IPC_TIMEOUT_SEC, float(timeout_sec or PRODUCT_DEFAULT_IPC_TIMEOUT_SEC)))
        self.healthcheck = healthcheck
        self.prelauncher = prelauncher
        self.prelaunch_mode = str(prelaunch_mode or "auto").strip().lower()
        self.log = log or logging.getLogger("resident_slot_worker")
        self.store = _store_for(env)

    def _has_warm_account_state(self) -> bool:
        for config_dir in ("Config", "config"):
            if (self.slot_dir / config_dir / "accounts.dat").is_file():
                return True
        return False

    def _slot_config_path(self) -> Path:
        for config_dir in ("config", "Config"):
            path = self.slot_dir / config_dir / "config.ini"
            if path.is_file():
                return path
        return self.slot_dir / "config" / "config.ini"

    def _prelaunch_with_slot_config(self) -> tuple[bool, str]:
        config_path = self._slot_config_path()
        if not config_path.is_file():
            return False, "slot_config_missing"
        ok = _spawn_mt5_subprocess(
            self.terminal_path,
            str(self.slot_dir),
            str(config_path),
            self.log,
        )
        if not ok:
            return False, "slot_config_spawn_failed"
        delay = max(0.0, min(float(os.getenv("MT5_WARM_CONFIG_PRELAUNCH_WAIT_SEC", "8") or 8), 20.0))
        if delay:
            time.sleep(delay)
        return True, "terminal_prelaunched_with_warm_slot_config"

    def _run_prelauncher(self) -> tuple[bool, str]:
        if self.prelauncher is not None:
            return self.prelauncher(
                terminal_path=self.terminal_path,
                login=self.login,
                password=self.password,
                server=self.server,
                cleanup_after_spawn=False,
                log=self.log,
            )
        mode = self.prelaunch_mode
        if mode == "auto":
            mode = "slot-config" if self._has_warm_account_state() else "transient-credentials"
        if mode in {"slot-config", "warm-config", "config"}:
            return self._prelaunch_with_slot_config()
        if mode in {"none", "skip"}:
            return True, "prelaunch_skipped"
        return prelaunch_mt5_with_runtime_credentials(
            terminal_path=self.terminal_path,
            login=self.login,
            password=self.password,
            server=self.server,
            cleanup_after_spawn=False,
            log=self.log,
        )

    def _load_record(self) -> SlotRuntimeRecord:
        return self.store.load(self.slot_id) or SlotRuntimeRecord(
            slot_id=self.slot_id,
            runner_id=self.env.node_id,
            runner_profile=os.getenv("RUNNER_PROFILE_CLASS", "normal"),
            state=SlotState.SEEDED,
            terminal_path=self.terminal_path,
        )

    def _fail(self, record: SlotRuntimeRecord, *, attempts: int, status: str, reason: str) -> ResidentWorkerResult:
        record.mark_ipc_not_ready(reason=reason, attempts=attempts, rejected=False)
        record.clear_resident_owner(reason=reason)
        record.terminal_path = self.terminal_path
        record.metadata["broker"] = self.broker
        record.metadata["server"] = self.server
        record.failure_category = SlotFailureCategory.MT5
        self.store.save(record)
        manifest = _write_manifest(
            self.slot_dir,
            {
                "slot_id": self.slot_id,
                "broker": self.broker,
                "server": self.server,
                "state": SlotState.DEGRADED.value,
                "ipc_ready": False,
                "resident_worker_owner": False,
                "resident_worker_pid": os.getpid(),
                "last_ipc_healthcheck_result": status,
                "reason": reason,
                "resident_attempts": attempts,
                "contains_plaintext_secret": False,
            },
        )
        return ResidentWorkerResult(
            self.slot_id,
            self.terminal_path,
            self.broker,
            self.server,
            SlotState.DEGRADED.value,
            False,
            attempts,
            status,
            reason,
            str(manifest),
        )

    def run_once(self) -> ResidentWorkerResult:
        if not Path(self.terminal_path).is_file():
            record = self._load_record()
            return self._fail(record, attempts=0, status="TERMINAL_MISSING", reason="terminal64.exe missing")
        if not str(self.login or "").strip() or not self.password.strip() or not self.server:
            record = self._load_record()
            return self._fail(record, attempts=0, status="MISSING_CREDENTIALS", reason="missing login/password/server")

        attempts = 0
        last = MT5IPCHealthResult(status="NOT_RUN")
        prelaunch_reason = ""
        with slot_terminal_ipc_lock(
            self.env,
            self.slot_id,
            terminal_path=self.terminal_path,
            timeout_sec=float(getattr(self.env, "slot_terminal_lock_timeout_sec", 15.0) or 15.0),
            stale_sec=float(getattr(self.env, "slot_terminal_lock_stale_sec", 300.0) or 300.0),
        ):
            record = self._load_record()
            had_ready_ipc = (
                record.state in {SlotState.IPC_READY, SlotState.WARM_IDLE, SlotState.READY, SlotState.STOPPED}
                and bool(record.metadata.get("ipc_ready", False))
            )
            record.terminal_path = self.terminal_path
            record.metadata["broker"] = self.broker
            record.metadata["server"] = self.server
            if had_ready_ipc:
                # Periodic resident health refresh must not briefly remove an
                # already-certified slot from the START pool. A failed refresh
                # still marks the slot degraded through _fail() below.
                record.mark_resident_owner(worker_pid=os.getpid(), status="resident_healthcheck_refresh")
            else:
                _transition_or_set(record, SlotState.RESIDENT_STARTING, store=self.store, reason="resident_worker_starting")
                record.mark_resident_owner(worker_pid=os.getpid(), status="resident_starting")
            self.store.save(record)

            try:
                ok, prelaunch_reason = self._run_prelauncher()
                if not ok:
                    return self._fail(record, attempts=0, status=str(prelaunch_reason or "PRELAUNCH_FAILED").upper(), reason=str(prelaunch_reason or "prelaunch_failed"))
                if not had_ready_ipc:
                    _transition_or_set(record, SlotState.TERMINAL_LAUNCHED, store=self.store, reason="resident_terminal_launched")

                for attempt in range(1, self.max_attempts + 1):
                    attempts = attempt
                    if had_ready_ipc:
                        record.mark_resident_owner(worker_pid=os.getpid(), status="resident_healthcheck_refresh")
                        self.store.save(record)
                    else:
                        _transition_or_set(record, SlotState.IPC_CHECKING, store=self.store, reason="resident_ipc_checking")
                    self.log.info(
                        "[RESIDENT_SLOT] ipc_health_start slot_id=%s attempt=%s/%s login=%s server=%s",
                        self.slot_id,
                        attempt,
                        self.max_attempts,
                        _mask_login(self.login),
                        self.server,
                    )
                    last = self.healthcheck(
                        terminal_path=self.terminal_path,
                        login=self.login,
                        password=self.password,
                        server=self.server,
                        timeout_sec=self.timeout_sec,
                        max_retries=0,
                        log=self.log,
                    )
                    record.mark_resident_owner(worker_pid=os.getpid(), status="resident_healthcheck")
                    self.store.save(record)
                    if last.ok:
                        break
                    time.sleep(min(2.0, 0.5 * attempt))
            finally:
                cleanup_transient_mt5_provisioning_config(self.terminal_path, self.log)

        if not last.ok:
            status = str(last.status or "FAIL")
            reason = "BLOCKED_RUNTIME_IPC_10003" if status == "IPC_10003" else (
                "BLOCKED_RUNTIME_IPC_10005" if status == "IPC_10005" else status
            )
            return self._fail(record, attempts=attempts, status=status, reason=reason)

        now = time.time()
        record.mark_ipc_ready(broker=self.broker, server=self.server, reason="resident_ipc_healthcheck_pass", now=now)
        record.mark_resident_owner(worker_pid=os.getpid(), terminal_pid=0, status="resident_ipc_ready", now=now)
        _transition_or_set(record, SlotState.IPC_READY, store=self.store, reason="resident_ipc_ready")
        manifest = _write_manifest(
            self.slot_dir,
            {
                "slot_id": self.slot_id,
                "broker": self.broker,
                "server": self.server,
                "state": SlotState.IPC_READY.value,
                "ipc_ready": True,
                "resident_worker_owner": True,
                "resident_worker_pid": os.getpid(),
                "terminal_pid": int(record.metadata.get("terminal_pid") or 0),
                "last_ipc_healthcheck_at": now,
                "last_ipc_healthcheck_result": last.status,
                "resident_worker_heartbeat_at": now,
                "resident_worker_status": "resident_ipc_ready",
                "parking_account_masked": _mask_login(self.login),
                "last_prelaunch_result": prelaunch_reason,
                "contains_plaintext_secret": False,
            },
        )
        return ResidentWorkerResult(
            self.slot_id,
            self.terminal_path,
            self.broker,
            self.server,
            SlotState.IPC_READY.value,
            True,
            attempts,
            "PASS",
            "",
            str(manifest),
        )

    def run_forever(self, *, interval_sec: float = 30.0) -> None:
        while True:
            try:
                self.run_once()
            except TimeoutError as exc:
                # START_BOT can hold the slot IPC lock while attaching the user
                # runtime. A resident health refresh must back off, not exit.
                self.log.warning(
                    "[RESIDENT_SLOT] healthcheck_lock_busy slot_id=%s reason=%s",
                    self.slot_id,
                    exc,
                )
            except Exception:
                self.log.exception("[RESIDENT_SLOT] healthcheck_loop_error slot_id=%s", self.slot_id)
            time.sleep(max(5.0, float(interval_sec or 30.0)))


def _parse_args() -> argparse.Namespace:
    ap = argparse.ArgumentParser(description="Resident MT5 slot worker")
    ap.add_argument("--slot-id", required=True)
    ap.add_argument("--terminal-path", required=True)
    ap.add_argument("--broker", required=True)
    ap.add_argument("--server", default=os.getenv("MT5_DEMO_SERVER", ""))
    ap.add_argument("--login", default=os.getenv("MT5_DEMO_LOGIN", ""))
    ap.add_argument("--password", default=os.getenv("MT5_DEMO_PASSWORD", ""))
    ap.add_argument("--timeout-sec", type=float, default=PRODUCT_DEFAULT_IPC_TIMEOUT_SEC)
    ap.add_argument("--max-attempts", type=int, default=PRODUCT_DEFAULT_IPC_ATTEMPTS)
    ap.add_argument("--prelaunch-mode", default=os.getenv("RUNNER_RESIDENT_PRELAUNCH_MODE", "auto"))
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--interval-sec", type=float, default=30.0)
    return ap.parse_args()


def main() -> int:
    load_env()
    ensure_required_env()
    args = _parse_args()
    from runner.app.shared.logger import bootstrap_logging, LogContext

    env = RunnerEnv()
    bootstrap_logging(component="resident_slot_worker", log_dir=env.logs_dir)
    LogContext.set(slot_id=args.slot_id)
    worker = ResidentSlotWorker(
        env=env,
        slot_id=args.slot_id,
        terminal_path=args.terminal_path,
        broker=args.broker,
        server=args.server,
        login=args.login,
        password=args.password,
        max_attempts=args.max_attempts,
        timeout_sec=args.timeout_sec,
        prelaunch_mode=args.prelaunch_mode,
    )
    if args.once:
        result = worker.run_once()
        print(json.dumps(result.to_dict(), ensure_ascii=False))
        return 0 if result.ipc_ready else 2
    worker.run_forever(interval_sec=args.interval_sec)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
