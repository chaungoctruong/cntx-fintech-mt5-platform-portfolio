from __future__ import annotations

import argparse
import json
import logging
import os
import time
from pathlib import Path
from typing import Any

from runner.app.interactive_verification_handoff import (
    clear_verification_request,
    load_verification_request,
    write_verification_response,
)
from runner.app.runner_live_status import _current_process_session_id
from runner.app.shared.config import RunnerEnv, ensure_required_env, load_env
from runner.control_plane.verification import AccountVerifier
from runner.models.slot_contract import slot_storage_id
from runner.mt5_adapter.worker_managed import WorkerManagedMT5Adapter

log = logging.getLogger("runner.interactive_verification_worker")


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Process one interactive MT5 verification request.")
    parser.add_argument("--job-id", required=True)
    return parser.parse_args()


def _status_path(env: RunnerEnv, job_id: str) -> Path:
    path = env.storage_dir / "interactive_verification_worker_status"
    path.mkdir(parents=True, exist_ok=True)
    return path / f"{str(job_id or '').strip()}.json"


def _terminal_path_for_request(env: RunnerEnv, request: dict[str, Any]) -> str:
    slot_id = str(request.get("slot_id") or "").strip()
    if not slot_id:
        bundle = dict(request.get("bundle") or {})
        sticky = dict(bundle.get("sticky_binding") or {})
        slot_id = str(sticky.get("slot_id") or bundle.get("slot_id") or "").strip()
    if not slot_id:
        return ""
    try:
        return WorkerManagedMT5Adapter(env).resolve_terminal_path(slot_id)
    except Exception:
        return ""


def _safe_request_summary(request: dict[str, Any]) -> dict[str, Any]:
    bundle = dict(request.get("bundle") or {})
    account = dict(bundle.get("account") or {})
    return {
        "account_id": str(request.get("account_id") or bundle.get("account_id") or "").strip(),
        "slot_id": str(request.get("slot_id") or (bundle.get("sticky_binding") or {}).get("slot_id") or "").strip(),
        "runner_id": str(request.get("runner_id") or bundle.get("runner_id") or "").strip(),
        "login": str(account.get("login") or bundle.get("login") or "").strip(),
        "server": str(account.get("server") or bundle.get("server") or "").strip(),
        "broker": str(account.get("broker") or bundle.get("broker") or "").strip(),
    }


def _write_status(
    env: RunnerEnv,
    job_id: str,
    phase: str,
    *,
    started_at: float,
    current_session_id: int | None,
    target_session_id: Any = None,
    request: dict[str, Any] | None = None,
    **extra: Any,
) -> None:
    payload: dict[str, Any] = {
        "job_id": str(job_id),
        "phase": str(phase or "").strip(),
        "pid": os.getpid(),
        "current_session_id": current_session_id,
        "target_session_id": target_session_id,
        "updated_at": time.time(),
        "elapsed_ms": int((time.monotonic() - started_at) * 1000),
    }
    if request:
        payload.update(_safe_request_summary(request))
        terminal_path = str(extra.pop("terminal_path", "") or _terminal_path_for_request(env, request)).strip()
        if terminal_path:
            payload["terminal_path"] = terminal_path
    payload.update(extra)
    try:
        _status_path(env, job_id).write_text(json.dumps(payload, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    except Exception:
        pass
    try:
        print(json.dumps(payload, ensure_ascii=False, default=str), flush=True)
    except Exception:
        pass


def _failed_result(request: dict[str, Any], env: RunnerEnv, reason: str) -> dict[str, Any]:
    return {
        "account_id": str(request.get("account_id") or ""),
        "slot_id": str(request.get("slot_id") or ""),
        "runner_id": env.node_id,
        "verified": False,
        "reason": str(reason or "interactive_verification_worker_failed"),
        "phase": "interactive_verification_worker_failed",
    }


def _template_verification_request(env: RunnerEnv, request: dict[str, Any], result: dict[str, Any] | None = None) -> bool:
    if not bool(getattr(env, "verification_use_template", False)):
        return False
    template_slot = str(getattr(env, "verification_template_slot_id", "template") or "template").strip().lower()
    bundle = dict(request.get("bundle") or {})
    slot_id = str(
        (result or {}).get("slot_id")
        or request.get("slot_id")
        or bundle.get("slot_id")
        or ""
    ).strip().lower()
    return bool(template_slot and slot_id == template_slot)


def _restore_parking_after_response(
    env: RunnerEnv,
    job_id: str,
    request: dict[str, Any],
    result: dict[str, Any],
    *,
    started_at: float,
    current_session_id: int | None,
    target_session_id: Any,
) -> None:
    slot_id = str(request.get("slot_id") or result.get("slot_id") or "").strip()
    terminal_path = str(result.get("terminal_path") or _terminal_path_for_request(env, request)).strip()
    if not slot_id or not terminal_path:
        _write_status(
            env,
            job_id,
            "parking_restore_skipped",
            started_at=started_at,
            current_session_id=current_session_id,
            target_session_id=target_session_id,
            request=request,
            reason="slot_or_terminal_missing",
        )
        return
    if not bool(getattr(env, "parking_enabled", True)):
        _write_status(
            env,
            job_id,
            "parking_restore_skipped",
            started_at=started_at,
            current_session_id=current_session_id,
            target_session_id=target_session_id,
            request=request,
            reason="parking_disabled",
            terminal_path=terminal_path,
        )
        return
    if int(getattr(env, "parking_login", 0) or 0) <= 0 or not str(getattr(env, "parking_password", "") or "").strip():
        _write_status(
            env,
            job_id,
            "parking_restore_skipped",
            started_at=started_at,
            current_session_id=current_session_id,
            target_session_id=target_session_id,
            request=request,
            reason="parking_credentials_missing",
            terminal_path=terminal_path,
        )
        return
    try:
        from runner.app.shared.mt5_bootstrap_contract import initialize_mt5_with_retry
        from runner.app.worker.mt5_parking import login_parking_for_warm_boot, verify_parking_account_matches_cfg
        from runner.app.worker.parking_policy import record_parking_state

        slot_dir = str(Path(terminal_path).resolve().parent)
        config_path = str((Path(slot_dir) / "config" / "config.ini").resolve())
        _write_status(
            env,
            job_id,
            "parking_restore_start",
            started_at=started_at,
            current_session_id=current_session_id,
            target_session_id=target_session_id,
            request=request,
            terminal_path=terminal_path,
        )
        init_ok = initialize_mt5_with_retry(
            terminal_path=terminal_path,
            slot_dir=slot_dir,
            timeout_sec=min(5.0, float(getattr(env, "verification_mt5_init_timeout_sec", 5.0))),
            config_path=config_path,
            log=log,
            boot_wait_sec=0.0,
            max_retries=0,
            kill_terminal_on_retry=False,
            cleanup_on_ipc_retry=False,
            spawn_terminal=False,
            login=int(getattr(env, "parking_login", 0) or 0),
            password=str(getattr(env, "parking_password", "") or ""),
            server=str(getattr(env, "parking_server", "") or ""),
        )
        if not init_ok:
            _write_status(
                env,
                job_id,
                "parking_restore_failed",
                started_at=started_at,
                current_session_id=current_session_id,
                target_session_id=target_session_id,
                request=request,
                terminal_path=terminal_path,
                reason="parking_initialize_failed",
            )
            return
        if not login_parking_for_warm_boot(log, env):
            _write_status(
                env,
                job_id,
                "parking_restore_failed",
                started_at=started_at,
                current_session_id=current_session_id,
                target_session_id=target_session_id,
                request=request,
                terminal_path=terminal_path,
                reason="parking_login_failed",
            )
            return
        if not verify_parking_account_matches_cfg(log, env):
            _write_status(
                env,
                job_id,
                "parking_restore_failed",
                started_at=started_at,
                current_session_id=current_session_id,
                target_session_id=target_session_id,
                request=request,
                terminal_path=terminal_path,
                reason="parking_verify_failed",
            )
            return
        record_parking_state(env, slot_storage_id(slot_id), "logged_in", reason="verification_post_response", terminal_path=terminal_path)
        _write_status(
            env,
            job_id,
            "parking_restore_done",
            started_at=started_at,
            current_session_id=current_session_id,
            target_session_id=target_session_id,
            request=request,
            terminal_path=terminal_path,
        )
    except Exception as exc:
        _write_status(
            env,
            job_id,
            "parking_restore_exception",
            started_at=started_at,
            current_session_id=current_session_id,
            target_session_id=target_session_id,
            request=request,
            terminal_path=terminal_path,
            error_type=type(exc).__name__,
            error=str(exc),
        )
    finally:
        try:
            import MetaTrader5 as mt5

            mt5.shutdown()
        except Exception:
            pass


def main() -> int:
    started_at = time.monotonic()
    args = _parse_args()
    load_env()
    ensure_required_env()
    env = RunnerEnv()
    current_session_id = _current_process_session_id()
    _write_status(
        env,
        args.job_id,
        "worker_started",
        started_at=started_at,
        current_session_id=current_session_id,
    )
    request = load_verification_request(env, args.job_id)
    target_session_id = request.get("target_session_id")
    if not request:
        _write_status(
            env,
            args.job_id,
            "request_missing",
            started_at=started_at,
            current_session_id=current_session_id,
            target_session_id=target_session_id,
        )
        write_verification_response(
            env,
            args.job_id,
            accepted=False,
            result={},
            error="interactive_verification_request_missing",
            current_session_id=current_session_id,
            target_session_id=target_session_id,
        )
        return 2

    bundle = dict(request.get("bundle") or {})
    _write_status(
        env,
        args.job_id,
        "request_loaded",
        started_at=started_at,
        current_session_id=current_session_id,
        target_session_id=target_session_id,
        request=request,
    )
    if not bundle:
        _write_status(
            env,
            args.job_id,
            "bundle_missing",
            started_at=started_at,
            current_session_id=current_session_id,
            target_session_id=target_session_id,
            request=request,
        )
        write_verification_response(
            env,
            args.job_id,
            accepted=True,
            result=_failed_result(request, env, "verification_bundle_missing"),
            error="",
            current_session_id=current_session_id,
            target_session_id=target_session_id,
        )
        clear_verification_request(env, args.job_id)
        return 0

    try:
        terminal_path = _terminal_path_for_request(env, request)
        _write_status(
            env,
            args.job_id,
            "verifier_start",
            started_at=started_at,
            current_session_id=current_session_id,
            target_session_id=target_session_id,
            request=request,
            terminal_path=terminal_path,
        )
        verifier = AccountVerifier(
            env,
            execution_adapter=WorkerManagedMT5Adapter(env),
            slot_manager=None,
            interactive_consumer=True,
        )
        result = dict(verifier.verify(bundle))
        _write_status(
            env,
            args.job_id,
            "verifier_end",
            started_at=started_at,
            current_session_id=current_session_id,
            target_session_id=target_session_id,
            request=request,
            verified=bool(result.get("verified")),
            result_phase=str(result.get("phase") or ""),
            result_reason=str(result.get("reason") or ""),
            terminal_path=str(result.get("terminal_path") or terminal_path),
        )
        accepted = True
        error = ""
    except Exception as exc:
        result = _failed_result(request, env, str(exc) or "interactive_verification_failed")
        _write_status(
            env,
            args.job_id,
            "verifier_exception",
            started_at=started_at,
            current_session_id=current_session_id,
            target_session_id=target_session_id,
            request=request,
            error_type=type(exc).__name__,
            error=str(exc),
        )
        accepted = True
        error = ""

    write_verification_response(
        env,
        args.job_id,
        accepted=accepted,
        result=result,
        error=error,
        current_session_id=current_session_id,
        target_session_id=target_session_id,
    )
    _write_status(
        env,
        args.job_id,
        "response_written",
        started_at=started_at,
        current_session_id=current_session_id,
        target_session_id=target_session_id,
        request=request,
        accepted=accepted,
        result_phase=str(result.get("phase") or ""),
        result_reason=str(result.get("reason") or ""),
        terminal_path=str(result.get("terminal_path") or ""),
    )
    if _template_verification_request(env, request, result):
        _write_status(
            env,
            args.job_id,
            "parking_restore_skipped",
            started_at=started_at,
            current_session_id=current_session_id,
            target_session_id=target_session_id,
            request=request,
            reason="template_verification_no_parking",
        )
    else:
        _restore_parking_after_response(
            env,
            args.job_id,
            request,
            result,
            started_at=started_at,
            current_session_id=current_session_id,
            target_session_id=target_session_id,
        )
    clear_verification_request(env, args.job_id)
    _write_status(
        env,
        args.job_id,
        "request_cleared",
        started_at=started_at,
        current_session_id=current_session_id,
        target_session_id=target_session_id,
        request=request,
        accepted=accepted,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
