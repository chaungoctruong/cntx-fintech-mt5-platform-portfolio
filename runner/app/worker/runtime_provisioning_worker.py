"""Worker-owned IPC_READY provisioning for MT5 runtime slots.

This module is intentionally separate from START_BOT. START consumes only
slots that have already passed provisioning; it does not turn clean slots into
runtime-ready slots as a side effect.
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
from runner.app.shared.mt5_credential_state import detect_dirty_mt5_credential_state
from runner.app.shared.terminal_ipc_lock import slot_terminal_ipc_lock
from runner.app.worker.bot_runner.mt5_core import (
    MT5IPCHealthResult,
    check_mt5_ipc_health,
    cleanup_transient_mt5_provisioning_config,
    prelaunch_mt5_with_runtime_credentials,
)
from runner.models.slot_runtime import SlotRuntimeRecord, SlotState
from runner.slot_manager.state_store import SlotStateStore


PRODUCT_DEFAULT_IPC_ATTEMPTS = 1
PRODUCT_MAX_IPC_ATTEMPTS = 2
PRODUCT_DEFAULT_IPC_TIMEOUT_SEC = 45.0
PRODUCT_MAX_IPC_TIMEOUT_SEC = 60.0


@dataclass(slots=True)
class ProvisioningResult:
    slot_id: str
    terminal_path: str
    broker: str
    server: str
    ipc_ready: bool
    state: str
    attempts: int
    status: str
    reason: str = ""
    manifest_path: str = ""

    def to_dict(self) -> dict[str, object]:
        return asdict(self)


def _mask_login(login: object) -> str:
    value = str(login or "").strip()
    if len(value) <= 4:
        return "***"
    return f"{value[:2]}***{value[-2:]}"


def _slot_dir_from_terminal(terminal_path: str) -> Path:
    return Path(terminal_path).resolve().parent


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


def _update_registry(
    env: RunnerEnv,
    *,
    slot_id: str,
    terminal_path: str = "",
    broker: str,
    server: str,
    ipc_ready: bool,
    reason: str,
    attempts: int,
    rejected: bool = False,
) -> None:
    store = SlotStateStore(env.storage_dir / "slot_registry", env.node_id, os.getenv("RUNNER_PROFILE_CLASS", "normal"))
    record = store.load(slot_id) or SlotRuntimeRecord(
        slot_id=slot_id,
        runner_id=env.node_id,
        runner_profile=os.getenv("RUNNER_PROFILE_CLASS", "normal"),
        state=SlotState.SEEDED,
    )
    if ipc_ready:
        record.state = SlotState.IPC_READY
        record.mark_ipc_ready(broker=broker, server=server, reason=reason)
        record.metadata["provision_attempts"] = int(attempts or 0)
    else:
        record.mark_ipc_not_ready(reason=reason, attempts=attempts, rejected=rejected)
        record.metadata["broker"] = str(broker or "").strip()
        record.metadata["server"] = str(server or "").strip()
    if terminal_path:
        record.terminal_path = str(terminal_path or "").strip()
    store.save(record)


def provision_slot(
    *,
    slot_id: str,
    terminal_path: str,
    broker: str,
    server: str,
    login: object,
    password: str,
    max_attempts: int = PRODUCT_DEFAULT_IPC_ATTEMPTS,
    timeout_sec: float = PRODUCT_DEFAULT_IPC_TIMEOUT_SEC,
    env: RunnerEnv | None = None,
    log: logging.Logger | None = None,
    healthcheck: Callable[..., MT5IPCHealthResult] = check_mt5_ipc_health,
    prelauncher: Callable[..., tuple[bool, str]] | None = prelaunch_mt5_with_runtime_credentials,
) -> ProvisioningResult:
    cfg = env or RunnerEnv()
    logger = log or logging.getLogger("runtime_provisioning_worker")
    terminal = str(Path(terminal_path).resolve())
    slot_dir = _slot_dir_from_terminal(terminal)
    if not Path(terminal).is_file():
        result = ProvisioningResult(slot_id, terminal, broker, server, False, SlotState.REJECTED.value, 0, "TERMINAL_MISSING", "terminal64.exe missing")
        _update_registry(cfg, slot_id=slot_id, terminal_path=terminal, broker=broker, server=server, ipc_ready=False, reason=result.reason, attempts=0, rejected=True)
        _write_manifest(slot_dir, {
            "slot_id": slot_id,
            "broker": broker,
            "server": server,
            "ipc_ready": False,
            "state": result.state,
            "reason": result.reason,
            "contains_plaintext_secret": False,
        })
        return result
    if not str(login or "").strip() or not str(password or "").strip() or not str(server or "").strip():
        result = ProvisioningResult(slot_id, terminal, broker, server, False, SlotState.REJECTED.value, 0, "MISSING_CREDENTIALS", "missing login/password/server")
        _update_registry(cfg, slot_id=slot_id, terminal_path=terminal, broker=broker, server=server, ipc_ready=False, reason=result.reason, attempts=0, rejected=True)
        _write_manifest(slot_dir, {
            "slot_id": slot_id,
            "broker": broker,
            "server": server,
            "ipc_ready": False,
            "state": result.state,
            "reason": result.reason,
            "contains_plaintext_secret": False,
        })
        return result

    dirty = detect_dirty_mt5_credential_state(slot_dir, clean_template=False)
    if dirty.is_dirty:
        reason = f"dirty_credential_state:{dirty.status}"
        _update_registry(cfg, slot_id=slot_id, terminal_path=terminal, broker=broker, server=server, ipc_ready=False, reason=reason, attempts=0, rejected=True)
        manifest = _write_manifest(slot_dir, {
            "slot_id": slot_id,
            "broker": broker,
            "server": server,
            "ipc_ready": False,
            "state": SlotState.REJECTED.value,
            "reason": reason,
            "contains_plaintext_secret": False,
        })
        return ProvisioningResult(slot_id, terminal, broker, server, False, SlotState.REJECTED.value, 0, "DIRTY_CREDENTIAL_STATE", reason, str(manifest))

    attempts = max(1, min(PRODUCT_MAX_IPC_ATTEMPTS, int(max_attempts or PRODUCT_DEFAULT_IPC_ATTEMPTS)))
    timeout_sec = max(5.0, min(PRODUCT_MAX_IPC_TIMEOUT_SEC, float(timeout_sec or PRODUCT_DEFAULT_IPC_TIMEOUT_SEC)))
    attempts_used = 0
    last = MT5IPCHealthResult(status="NOT_RUN")
    last_prelaunch_reason = ""
    recycle_existing_terminal = str(os.getenv("RUNNER_PROVISION_RECYCLE_EXISTING_TERMINAL", "1") or "1").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }
    with slot_terminal_ipc_lock(
        cfg,
        slot_id,
        terminal_path=terminal,
        timeout_sec=float(getattr(cfg, "slot_terminal_lock_timeout_sec", 15.0) or 15.0),
        stale_sec=float(getattr(cfg, "slot_terminal_lock_stale_sec", 300.0) or 300.0),
    ):
        for attempt in range(1, attempts + 1):
            attempts_used = attempt
            logger.info(
                "[IPC_PROVISION] attempt_start slot_id=%s broker=%s server=%s login=%s attempt=%s/%s",
                slot_id,
                broker,
                server,
                _mask_login(login),
                attempt,
                attempts,
            )
            if prelauncher is not None:
                if recycle_existing_terminal:
                    try:
                        from runner.app.worker.mt5_surgeon import kill_terminal_in_slot

                        kill_terminal_in_slot(terminal)
                        logger.info("[IPC_PROVISION] recycled_existing_slot_terminal slot_id=%s", slot_id)
                    except Exception as exc:
                        logger.warning("[IPC_PROVISION] recycle_existing_slot_terminal_failed slot_id=%s err=%s", slot_id, exc)
                prelaunch_ok, last_prelaunch_reason = prelauncher(
                    terminal_path=terminal,
                    login=login,
                    password=password,
                    server=server,
                    cleanup_after_spawn=False,
                    log=logger,
                )
                logger.info(
                    "[IPC_PROVISION] prelaunch_end slot_id=%s ok=%s reason=%s",
                    slot_id,
                    prelaunch_ok,
                    last_prelaunch_reason,
                )
                if not prelaunch_ok:
                    last = MT5IPCHealthResult(status=str(last_prelaunch_reason or "PRELAUNCH_FAILED").upper(), message=last_prelaunch_reason)
                    cleanup_transient_mt5_provisioning_config(terminal, logger)
                    continue
            try:
                last = healthcheck(
                    terminal_path=terminal,
                    login=login,
                    password=password,
                    server=server,
                    timeout_sec=timeout_sec,
                    max_retries=0,
                    log=logger,
                )
            finally:
                cleanup_transient_mt5_provisioning_config(terminal, logger)
            logger.info(
                "[IPC_PROVISION] attempt_end slot_id=%s status=%s terminal_info=%s account_info=%s",
                slot_id,
                last.status,
                last.terminal_info_present,
                last.account_info_present,
            )
            if last.ok:
                break
            time.sleep(min(2.0, 0.5 * attempt))

    if last.ok:
        now = time.time()
        _update_registry(cfg, slot_id=slot_id, terminal_path=terminal, broker=broker, server=server, ipc_ready=True, reason="ipc_healthcheck_pass", attempts=attempts_used)
        manifest = _write_manifest(slot_dir, {
            "slot_id": slot_id,
            "broker": broker,
            "server": server,
            "ipc_ready": True,
            "state": SlotState.IPC_READY.value,
            "provisioned_at": now,
            "provisioned_by": "runtime_provisioning_worker",
            "parking_account_masked": _mask_login(login),
            "contains_plaintext_secret": False,
            "last_ipc_healthcheck_at": now,
            "last_ipc_healthcheck_result": last.status,
            "last_prelaunch_result": last_prelaunch_reason,
            "provision_attempts": attempts_used,
        })
        return ProvisioningResult(slot_id, terminal, broker, server, True, SlotState.IPC_READY.value, attempts_used, "PASS", "", str(manifest))

    status = str(last.status or "FAIL").strip()
    reason = "BLOCKED_RUNTIME_IPC_10003" if status == "IPC_10003" else (
        "BLOCKED_RUNTIME_IPC_10005" if status == "IPC_10005" else status
    )
    _update_registry(cfg, slot_id=slot_id, terminal_path=terminal, broker=broker, server=server, ipc_ready=False, reason=reason, attempts=attempts_used)
    manifest = _write_manifest(slot_dir, {
        "slot_id": slot_id,
        "broker": broker,
        "server": server,
        "ipc_ready": False,
        "state": SlotState.DEGRADED.value,
        "reason": reason,
        "last_ipc_healthcheck_result": status,
        "last_prelaunch_result": last_prelaunch_reason,
        "provision_attempts": attempts_used,
        "contains_plaintext_secret": False,
    })
    return ProvisioningResult(slot_id, terminal, broker, server, False, SlotState.DEGRADED.value, attempts_used, status, reason, str(manifest))


def _parse_args() -> argparse.Namespace:
    ap = argparse.ArgumentParser(description="Provision one MT5 runtime slot to IPC_READY")
    ap.add_argument("--slot-id", required=True)
    ap.add_argument("--terminal-path", required=True)
    ap.add_argument("--broker", required=True)
    ap.add_argument("--server", default=os.getenv("MT5_DEMO_SERVER", ""))
    ap.add_argument("--login", default=os.getenv("MT5_DEMO_LOGIN", ""))
    ap.add_argument("--password", default=os.getenv("MT5_DEMO_PASSWORD", ""))
    ap.add_argument("--timeout-sec", type=float, default=PRODUCT_DEFAULT_IPC_TIMEOUT_SEC)
    ap.add_argument("--max-attempts", type=int, default=PRODUCT_DEFAULT_IPC_ATTEMPTS)
    return ap.parse_args()


def main() -> int:
    load_env()
    ensure_required_env()
    args = _parse_args()
    from runner.app.shared.logger import bootstrap_logging, LogContext

    env = RunnerEnv()
    bootstrap_logging(component="runtime_provisioning_worker", log_dir=env.logs_dir)
    LogContext.set(slot_id=args.slot_id)
    result = provision_slot(
        slot_id=args.slot_id,
        terminal_path=args.terminal_path,
        broker=args.broker,
        server=args.server,
        login=args.login,
        password=args.password,
        max_attempts=args.max_attempts,
        timeout_sec=args.timeout_sec,
    )
    print(json.dumps(result.to_dict(), ensure_ascii=False))
    return 0 if result.ipc_ready else 2


if __name__ == "__main__":
    raise SystemExit(main())
