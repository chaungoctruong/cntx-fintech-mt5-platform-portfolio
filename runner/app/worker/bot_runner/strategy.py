from __future__ import annotations

import contextlib
import ast
import importlib
import importlib.util
import json
import logging
import os
import sys
import threading
import inspect
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from dotenv import dotenv_values

from . import CNTX_ROOT, ensure_cntx_root_on_path
from ._deps import mt5
from .active_job_owner import can_update_active_job_from_worker, preserve_launcher_pid_on_foreign_update
from .context import StrategyContext, _StreamToLogger
from .events import _make_error_event, _push_event

try:
    from shared.logger import attach_handlers_to_named_loggers, detach_named_logger_handlers
except Exception:
    from runner.app.shared.logger import attach_handlers_to_named_loggers, detach_named_logger_handlers

try:
    from runner.runtime_launcher.snapshot_store import load_snapshot_envelope, save_snapshot_envelope
except Exception:
    _snapshot_store_path = Path(__file__).resolve().parents[3] / "runtime_launcher" / "snapshot_store.py"
    _snapshot_spec = importlib.util.spec_from_file_location(
        "runner.runtime_launcher.snapshot_store",
        str(_snapshot_store_path),
    )
    if _snapshot_spec is None or _snapshot_spec.loader is None:
        raise
    _snapshot_module = importlib.util.module_from_spec(_snapshot_spec)
    _snapshot_spec.loader.exec_module(_snapshot_module)
    load_snapshot_envelope = _snapshot_module.load_snapshot_envelope
    save_snapshot_envelope = _snapshot_module.save_snapshot_envelope


def _mirror_slot_handlers_to_loggers(slot_log: logging.Logger, *logger_names: str) -> dict[str, list[logging.Handler]]:
    """Mirror handlers from the contextual worker logger to strategy/infra loggers for one bot run."""
    try:
        return attach_handlers_to_named_loggers(slot_log, *logger_names)
    except Exception:
        return {}


def _unmirror_slot_handlers(attached: dict[str, list[logging.Handler]] | None) -> None:
    try:
        detach_named_logger_handlers(attached)
    except Exception:
        pass


def _set_attr_safe(obj: Any, name: str, value: Any, only_if_missing: bool = False) -> None:
    try:
        if only_if_missing and getattr(obj, name, None) is not None:
            return
        setattr(obj, name, value)
    except Exception:
        pass


def _runtime_has_mt5_context(job: dict[str, Any], mt5_cfg_ctx: Any = None) -> bool:
    if mt5_cfg_ctx is not None:
        return True
    try:
        ti_fn = getattr(mt5, "terminal_info", None)
        if callable(ti_fn) and ti_fn() is not None:
            return True
    except Exception:
        pass
    return any(
        job.get(k)
        for k in (
            "account_login",
            "login",
            "account_server",
            "server",
            "terminal_path",
            "mt5_path",
        )
    )


def _merge_bot_cfg_preserving_runtime(cfg: Any, bot_cfg: Any) -> None:
    try:
        data = dict(vars(bot_cfg))
    except Exception:
        data = dict(getattr(bot_cfg, "__dict__", {}) or {})

    protected_keys = {
        "login",
        "password",
        "server",
        "terminal_path",
        "path",
        "mt5_cfg",
        "mt5_client",
        "mt5",
        "stop_event",
        "config",
    }

    for k, v in data.items():
        if k in protected_keys:
            continue
        _set_attr_safe(cfg, k, v)


def _coerce_symbol_list(value: Any) -> list[str]:
    if isinstance(value, (list, tuple, set)):
        items = list(value)
    else:
        items = [value]

    symbols: list[str] = []
    for item in items:
        text = str(item or "").strip()
        if text and text not in symbols:
            symbols.append(text)
    return symbols


def _symbol_sources_from_hints(prefix: str, hints: Any) -> list[tuple[str, Any]]:
    if not isinstance(hints, dict):
        return []
    return [
        (f"{prefix}.symbols", hints.get("symbols")),
        (f"{prefix}.symbol", hints.get("symbol")),
        (f"{prefix}.default_symbols", hints.get("default_symbols")),
        (f"{prefix}.default_symbol", hints.get("default_symbol")),
    ]


def _read_bootstrap_resource_hints(package_root: Path) -> dict[str, Any]:
    for bootstrap_path in (
        package_root / "app" / "bootstrap.py",
        package_root / "src" / "app" / "bootstrap.py",
    ):
        if not bootstrap_path.is_file():
            continue
        try:
            tree = ast.parse(bootstrap_path.read_text(encoding="utf-8"), filename=str(bootstrap_path))
        except Exception:
            continue
        for node in tree.body:
            target_name = ""
            value_node: ast.AST | None = None
            if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
                target_name = node.targets[0].id
                value_node = node.value
            elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
                target_name = node.target.id
                value_node = node.value
            if target_name != "RESOURCE_HINTS" or value_node is None:
                continue
            try:
                value = ast.literal_eval(value_node)
            except Exception:
                return {}
            return dict(value) if isinstance(value, dict) else {}
    return {}


def _strategy_package_aliases(job: dict[str, Any]) -> list[str]:
    aliases: list[str] = []

    def add(value: Any) -> None:
        text = str(value or "").strip()
        if text and text not in aliases:
            aliases.append(text)

    for source in (
        job,
        job.get("resource_hints") if isinstance(job.get("resource_hints"), dict) else {},
        job.get("payload") if isinstance(job.get("payload"), dict) else {},
    ):
        if not isinstance(source, dict):
            continue
        add(source.get("package_dir"))
        add(source.get("package"))
        add(source.get("package_name"))
        add(source.get("bot_code"))
        add(source.get("bot_slug"))
        add(source.get("strategy_id"))
        add(source.get("bot_name"))
        nested_hints = source.get("resource_hints")
        if isinstance(nested_hints, dict):
            add(nested_hints.get("package_dir"))
            add(nested_hints.get("package"))
            add(nested_hints.get("package_name"))
            add(nested_hints.get("bot_code"))
            add(nested_hints.get("bot_slug"))
    return aliases


def _resolve_strategy_symbol(job: dict[str, Any], package_root: Path) -> tuple[str, str]:
    payload = job.get("payload") if isinstance(job.get("payload"), dict) else {}
    strategy_params = job.get("strategy_params") if isinstance(job.get("strategy_params"), dict) else {}
    config = job.get("config") if isinstance(job.get("config"), dict) else {}

    sources: list[tuple[str, Any]] = [
        ("job.symbol", job.get("symbol")),
        ("job.symbols", job.get("symbols")),
        ("strategy_params.symbol", strategy_params.get("symbol")),
        ("strategy_params.symbols", strategy_params.get("symbols")),
        ("config.symbol", config.get("symbol")),
        ("config.symbols", config.get("symbols")),
        ("payload.symbol", payload.get("symbol")),
        ("payload.symbols", payload.get("symbols")),
    ]
    sources.extend(_symbol_sources_from_hints("job.resource_hints", job.get("resource_hints")))
    sources.extend(_symbol_sources_from_hints("payload.resource_hints", payload.get("resource_hints")))
    sources.extend(_symbol_sources_from_hints("bootstrap.resource_hints", _read_bootstrap_resource_hints(package_root)))

    for source_name, source_value in sources:
        symbols = _coerce_symbol_list(source_value)
        if symbols:
            return symbols[0], source_name
    return "", ""


def _active_job_path(profile_id: str) -> Path:
    return Path(CNTX_ROOT) / "runner" / "app" / "storage" / "active_jobs" / f"{profile_id}.json"


def _mark_active_job_running(job: dict[str, Any], log: logging.Logger) -> None:
    profile_id = str(job.get("profile_id") or "").strip()
    if not profile_id:
        return
    path = _active_job_path(profile_id)
    if not path.is_file():
        return
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            data = {"profile_id": profile_id}
    except Exception as e:
        log.debug("[ACTIVE_JOB] running mark read failed profile_id=%s err=%s", profile_id, e)
        data = {"profile_id": profile_id}

    my_pid = os.getpid()
    allowed, recorded_pid_int, foreign_owner = can_update_active_job_from_worker(
        data,
        profile_id=profile_id,
        slot_id=str(job.get("slot_id") or ""),
        my_pid=my_pid,
        runtime_owner_token=str(job.get("runtime_owner_token") or os.getenv("RUNNER_RUNTIME_OWNER_TOKEN") or ""),
        runtime_generation=job.get("runtime_generation") or os.getenv("RUNNER_RUNTIME_GENERATION"),
    )
    if not allowed:
        log.debug(
            "[ACTIVE_JOB] running mark skip foreign owner profile_id=%s my_pid=%s recorded_pid=%s",
            profile_id,
            my_pid,
            recorded_pid_int,
        )
        return

    now = time.time()
    preserve_launcher_pid_on_foreign_update(
        data,
        my_pid=my_pid,
        recorded_pid=recorded_pid_int,
        foreign_owner=foreign_owner,
    )
    data.update({
        "spawn_pending": False,
        "runtime_state": "running",
        "runtime_started_at": now,
        "heartbeat_at": now,
        "updated_at": now,
        "watch_mode": "",
        "slot_id": str(job.get("slot_id") or data.get("slot_id") or "").strip(),
        "terminal_path": str(job.get("terminal_path") or data.get("terminal_path") or "").strip(),
        "cmd_type": str(job.get("cmd_type") or data.get("cmd_type") or "start_bot").strip(),
        "requested_cmd_type": str(job.get("requested_cmd_type") or job.get("_incoming_cmd_type") or data.get("requested_cmd_type") or data.get("cmd_type") or "start_bot").strip(),
        "last_failure_reason": "",
        "last_failure_message": "",
        "rescue_reason": "",
    })
    for key in ("fatal_recovery_block_until", "prepared_at", "prepared_expires_at"):
        data.pop(key, None)

    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    os.replace(str(tmp), str(path))


def _mark_active_job_fatal(job: dict[str, Any], log: logging.Logger, *, reason: str, message: str = "") -> None:
    profile_id = str(job.get("profile_id") or "").strip()
    if not profile_id:
        return
    path = _active_job_path(profile_id)
    if not path.is_file():
        return
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            data = {"profile_id": profile_id}
    except Exception as e:
        log.debug("[ACTIVE_JOB] fatal mark read failed profile_id=%s err=%s", profile_id, e)
        data = {"profile_id": profile_id}

    my_pid = os.getpid()
    allowed, recorded_pid_int, foreign_owner = can_update_active_job_from_worker(
        data,
        profile_id=profile_id,
        slot_id=str(job.get("slot_id") or ""),
        my_pid=my_pid,
        runtime_owner_token=str(job.get("runtime_owner_token") or os.getenv("RUNNER_RUNTIME_OWNER_TOKEN") or ""),
        runtime_generation=job.get("runtime_generation") or os.getenv("RUNNER_RUNTIME_GENERATION"),
    )
    if not allowed:
        log.debug(
            "[ACTIVE_JOB] fatal mark skip foreign owner profile_id=%s my_pid=%s recorded_pid=%s",
            profile_id,
            my_pid,
            recorded_pid_int,
        )
        return

    clean_reason = str(reason or "strategy_load_failed").strip() or "strategy_load_failed"
    preserve_launcher_pid_on_foreign_update(
        data,
        my_pid=my_pid,
        recorded_pid=recorded_pid_int,
        foreign_owner=foreign_owner,
    )
    data.update({
        "spawn_pending": False,
        "runtime_state": f"fatal_{clean_reason}",
        "last_failure_reason": clean_reason,
        "last_failure_message": str(message or "").strip(),
        "slot_id": str(job.get("slot_id") or data.get("slot_id") or "").strip(),
        "terminal_path": str(job.get("terminal_path") or data.get("terminal_path") or "").strip(),
        "cmd_type": str(job.get("cmd_type") or data.get("cmd_type") or "start_bot").strip(),
        "requested_cmd_type": str(
            job.get("requested_cmd_type")
            or job.get("_incoming_cmd_type")
            or data.get("requested_cmd_type")
            or data.get("cmd_type")
            or "start_bot"
        ).strip(),
    })

    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    os.replace(str(tmp), str(path))


def _build_mt5_cfg_from_job(job: dict[str, Any]) -> Any:
    term = job.get("terminal_path") or job.get("mt5_path") or ""
    login_v = job.get("account_login") or job.get("login")
    password_v = job.get("account_password") or job.get("password")
    server_v = job.get("account_server") or job.get("server")

    if not (term or login_v or password_v or server_v):
        return None

    return SimpleNamespace(
        terminal_path=term or None,
        path=term or None,
        login=login_v,
        password=password_v,
        server=server_v,
    )


def _emit_bot_event(job: dict[str, Any], event: str, status: str, **extra: Any) -> None:
    payload = {
        "event": event,
        "event_type": event,
        "cmd_id": job.get("cmd_id"),
        "cmd_type": job.get("cmd_type"),
        "requested_cmd_type": job.get("requested_cmd_type") or job.get("_incoming_cmd_type") or job.get("cmd_type"),
        "created_at": job.get("created_at"),
        "profile_id": job.get("profile_id"),
        "deployment_id": job.get("deployment_id"),
        "telegram_id": job.get("telegram_id"),
        "slot_id": job.get("slot_id"),
        "terminal_path": job.get("terminal_path"),
        "node_id": os.getenv("NODE_ID", ""),
        "status": status,
        "pid": os.getpid(),
        "strategy_id": job.get("strategy_id") or job.get("bot_code") or "",
    }
    payload.update(extra or {})
    _push_event(payload)


def _start_bot_alive_heartbeat(
    job: dict[str, Any],
    log,
    stop_event: threading.Event,
    interval_sec: float | None = None,
) -> tuple[threading.Event, threading.Thread]:
    hb_stop = threading.Event()

    interval = interval_sec
    if interval is None:
        try:
            interval = float(os.getenv("BOT_HEARTBEAT_SEC", "30") or 30.0)
        except Exception:
            interval = 30.0
    interval = max(10.0, float(interval))

    def _loop() -> None:
        log.info(
            "[RUNTIME] phase=bot_alive_heartbeat_started profile_id=%s slot_id=%s pid=%s interval_sec=%.1f",
            job.get("profile_id"),
            job.get("slot_id"),
            os.getpid(),
            interval,
        )
        while not hb_stop.is_set() and not stop_event.is_set():
            try:
                _emit_bot_event(job, event="bot_alive", status="running")
            except Exception as e:
                log.debug(
                    "[RUNTIME] bot_alive heartbeat push failed profile_id=%s slot_id=%s err=%s",
                    job.get("profile_id"),
                    job.get("slot_id"),
                    e,
                )
            hb_stop.wait(interval)

        log.info(
            "[RUNTIME] phase=bot_alive_heartbeat_stopped profile_id=%s slot_id=%s pid=%s",
            job.get("profile_id"),
            job.get("slot_id"),
            os.getpid(),
        )

    th = threading.Thread(
        target=_loop,
        name="bot_alive_%s" % (job.get("profile_id") or "unknown"),
        daemon=True,
    )
    th.start()
    return hb_stop, th


def _call_snapshot_hook(mod: Any, ctx: StrategyContext) -> Any | None:
    hook = getattr(mod, "snapshot", None)
    if callable(hook):
        try:
            return hook(ctx)
        except TypeError:
            return hook()
    for owner in (ctx, getattr(ctx, "cfg", None)):
        hook = getattr(owner, "snapshot", None)
        if callable(hook):
            try:
                return hook()
            except TypeError:
                try:
                    return hook(ctx)
                except TypeError:
                    continue
    for owner in (ctx, getattr(ctx, "cfg", None)):
        for attr in ("strategy_state", "runtime_state", "state", "bot_state"):
            if owner is None or not hasattr(owner, attr):
                continue
            value = getattr(owner, attr)
            if value is not None:
                return value
    return None


def _call_restore_hook(mod: Any, ctx: StrategyContext, snapshot_payload: Any) -> bool:
    for owner in (mod, ctx, getattr(ctx, "cfg", None)):
        hook = getattr(owner, "restore", None)
        if not callable(hook):
            continue
        try:
            signature = inspect.signature(hook)
            positional = [
                p for p in signature.parameters.values()
                if p.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
            ]
            if len(positional) >= 2:
                hook(ctx, snapshot_payload)
            else:
                hook(snapshot_payload)
            return True
        except TypeError:
            try:
                hook(snapshot_payload)
                return True
            except Exception:
                raise
    try:
        setattr(ctx, "restored_snapshot", snapshot_payload)
    except Exception:
        pass
    try:
        setattr(ctx.cfg, "restored_snapshot", snapshot_payload)
    except Exception:
        pass
    return False


def _attempt_snapshot_restore(mod: Any, ctx: StrategyContext, job: dict[str, Any], log: logging.Logger) -> dict[str, Any]:
    envelope = load_snapshot_envelope(job)
    if envelope is None:
        return {"available": False, "restored": False}
    restored = False
    error_text = ""
    try:
        restored = _call_restore_hook(mod, ctx, envelope.snapshot)
    except Exception as exc:
        error_text = str(exc)
        log.warning(
            "[SNAPSHOT] restore failed profile_id=%s slot_id=%s deployment_id=%s err=%s",
            job.get("profile_id"),
            job.get("slot_id"),
            envelope.deployment_id,
            exc,
        )
    else:
        log.info(
            "[SNAPSHOT] restore applied profile_id=%s slot_id=%s deployment_id=%s strategy_id=%s restored=%s reason=%s",
            job.get("profile_id"),
            job.get("slot_id"),
            envelope.deployment_id,
            envelope.strategy_id,
            restored,
            envelope.reason,
        )
    metadata = envelope.metadata()
    metadata["restored"] = restored
    metadata["error"] = error_text
    return metadata


def _save_runtime_snapshot(mod: Any, ctx: StrategyContext, job: dict[str, Any], log: logging.Logger, *, reason: str) -> None:
    snapshot = _call_snapshot_hook(mod, ctx)
    if snapshot in (None, "", {}, []):
        return
    envelope = save_snapshot_envelope(job, snapshot, reason=reason)
    log.info(
        "[SNAPSHOT] saved profile_id=%s slot_id=%s deployment_id=%s strategy_id=%s reason=%s path_key=%s",
        job.get("profile_id"),
        job.get("slot_id"),
        envelope.deployment_id,
        envelope.strategy_id,
        reason,
        envelope.snapshot_key,
    )


def _start_snapshot_loop(
    mod: Any,
    ctx: StrategyContext,
    job: dict[str, Any],
    log: logging.Logger,
    stop_event: threading.Event,
) -> tuple[threading.Event, threading.Thread] | tuple[None, None]:
    try:
        interval_sec = float(os.getenv("RUNNER_BOT_SNAPSHOT_SEC", "30") or 30.0)
    except Exception:
        interval_sec = 30.0
    if interval_sec <= 0:
        return None, None

    snapshot_stop = threading.Event()

    def _loop() -> None:
        while not snapshot_stop.is_set() and not stop_event.is_set():
            snapshot_stop.wait(interval_sec)
            if snapshot_stop.is_set() or stop_event.is_set():
                break
            try:
                _save_runtime_snapshot(mod, ctx, job, log, reason="periodic")
            except Exception as exc:
                log.debug(
                    "[SNAPSHOT] periodic save failed profile_id=%s slot_id=%s err=%s",
                    job.get("profile_id"),
                    job.get("slot_id"),
                    exc,
                )

    thread = threading.Thread(
        target=_loop,
        name="snapshot_%s" % (job.get("profile_id") or "unknown"),
        daemon=True,
    )
    thread.start()
    return snapshot_stop, thread


def _run_strategy(strategy_id: str, job: dict, log, stop_event: threading.Event | None = None) -> None:
    root = str(Path(CNTX_ROOT).resolve())
    if root not in sys.path:
        sys.path.insert(0, root)

    try:
        from runner.app.engine_loader import add_engine_to_syspath, get_bot_trading_dir, get_engine_src_path

        package_aliases = _strategy_package_aliases(job)
        src = add_engine_to_syspath(strategy_id, aliases=package_aliases)

        if str(src) not in sys.path:
            sys.path.insert(0, str(src))

        src_app = Path(src) / "src"
        if src_app.exists():
            sys.path.insert(0, str(src_app))

        ensure_cntx_root_on_path(root)

        run_py = Path(src) / "app" / "runner_impl.py"
        if not run_py.exists():
            run_py = Path(src) / "src" / "app" / "runner_impl.py"

        if not run_py.exists():
            log.error("[STRATEGY] missing runner_impl.py strategy_id=%s src=%s", strategy_id, src)
            _mark_active_job_fatal(
                job,
                log,
                reason="strategy_missing_runner_impl",
                message=f"missing runner_impl.py for {strategy_id}",
            )
            _push_event(
                _make_error_event(
                    job,
                    "strategy_load_failed",
                    f"missing runner_impl.py for {strategy_id}",
                    "start_bot",
                )
            )
            log.info(
                "[RUNTIME] phase=strategy_init_fail result=no_runner_impl profile_id=%s slot_id=%s pid=%s strategy_id=%s",
                job.get("profile_id"),
                job.get("slot_id"),
                os.getpid(),
                strategy_id,
            )
            return

        log.info(
            "[RUNTIME] phase=strategy_init_begin profile_id=%s slot_id=%s pid=%s strategy_id=%s",
            job.get("profile_id"),
            job.get("slot_id"),
            os.getpid(),
            strategy_id,
        )

        bot_trading_root = get_bot_trading_dir()
        bot_root = bot_trading_root.resolve()
        bot_root_str = str(bot_root)
        if bot_root_str not in sys.path:
            sys.path.insert(0, bot_root_str)

        mod_name = "bot_run_%s_%s" % (
            (strategy_id or "default").replace("-", "_").replace(".", "_")[:32],
            (str(job.get("slot_id")) or "00").replace("-", "_"),
        )

        import importlib.util

        spec = importlib.util.spec_from_file_location(mod_name, str(run_py))
        mod = importlib.util.module_from_spec(spec)
        sys.modules[mod_name] = mod
        if spec.loader is None:
            raise RuntimeError("strategy loader is None for %s" % run_py)
        spec.loader.exec_module(mod)

        if hasattr(mod, "run"):
            log.info(
                "[RUNTIME] phase=strategy_init_success profile_id=%s slot_id=%s pid=%s strategy_id=%s",
                job.get("profile_id"),
                job.get("slot_id"),
                os.getpid(),
                strategy_id,
            )
            log.info(
                "[STRATEGY] start strategy_id=%s runner=%s profile_id=%s slot_id=%s",
                strategy_id,
                run_py,
                job.get("profile_id"),
                job.get("slot_id"),
            )
            log.debug("[STRATEGY] sys.path full: %s", sys.path[:8])
            log.info(
                "[RUNTIME] phase=emit_bot_started_begin profile_id=%s slot_id=%s pid=%s",
                job.get("profile_id"),
                job.get("slot_id"),
                os.getpid(),
            )

            symbol, symbol_source = _resolve_strategy_symbol(job, Path(src))
            if not symbol:
                log.error(
                    "[STRATEGY] job missing symbol profile_id=%s strategy_id=%s",
                    job.get("profile_id"),
                    strategy_id,
                )
                _mark_active_job_fatal(job, log, reason="missing_symbol", message="job missing symbol")
                _push_event(_make_error_event(job, "missing_symbol", "job missing symbol", "start_bot"))
                return
            if symbol_source != "job.symbol":
                log.info(
                    "[STRATEGY] resolved symbol from %s symbol=%s profile_id=%s strategy_id=%s",
                    symbol_source,
                    symbol,
                    job.get("profile_id"),
                    strategy_id,
                )
            job["symbol"] = symbol
            if not _coerce_symbol_list(job.get("symbols")):
                job["symbols"] = [symbol]

            _emit_bot_event(job, event="bot_started", status="running")
            log.info(
                "[RUNTIME] phase=emit_bot_started_dispatched profile_id=%s slot_id=%s pid=%s",
                job.get("profile_id"),
                job.get("slot_id"),
                os.getpid(),
            )
            _mark_active_job_running(job, log)

            if stop_event is not None:
                stop_evt = stop_event
            else:
                stop_evt = threading.Event()
                log.debug("[STRATEGY] using new stop_event (none provided by caller)")

            sleep_sec = float(job.get("sleep_sec", 0.05)) if job.get("sleep_sec") is not None else 0.05
            cfg = SimpleNamespace(balance=0.0, equity=0.0, sleep_sec=sleep_sec)

            mt5_cfg_ctx = _build_mt5_cfg_from_job(job)
            mt5_client_ctx = mt5 if mt5 is not None else None
            runtime_has_mt5_ctx = _runtime_has_mt5_context(job, mt5_cfg_ctx)

            try:
                settings_mod = importlib.import_module("config.settings")
                bot_cfg = None
                load_bot_only = getattr(settings_mod, "load_bot_settings_only", None)
                if runtime_has_mt5_ctx and callable(load_bot_only):
                    bot_cfg = load_bot_only("bot_framework.env")
                else:
                    load_settings = getattr(settings_mod, "load_settings", None)
                    if callable(load_settings):
                        loaded = load_settings("bot_framework.env")
                        if isinstance(loaded, tuple) and len(loaded) >= 2:
                            bot_cfg = loaded[1]
                        elif loaded is not None:
                            bot_cfg = loaded

                if bot_cfg is not None:
                    _merge_bot_cfg_preserving_runtime(cfg, bot_cfg)
                    log.info(
                        "[STRATEGY] loaded strategy params from config.settings profile_id=%s strategy_id=%s",
                        job.get("profile_id"),
                        strategy_id,
                    )
            except Exception as e:
                msg = str(e or "")
                if runtime_has_mt5_ctx and (
                    "MT5_ACCOUNT" in msg
                    or "MT5_LOGIN" in msg
                    or "Missing env" in msg
                ):
                    # Expected when bot_framework.env has no MT5_*; runner attached MT5 â€” dotenv fallback below.
                    pass
                else:
                    log.debug("[STRATEGY] config.settings load skipped: %s", e)

                try:
                    env_path = Path(src).parent / "bot_framework.env"
                    if env_path.exists():
                        raw = dotenv_values(str(env_path))

                        def _to_int(v, d):
                            try:
                                return int(str(v).strip()) if v not in (None, "") else d
                            except Exception:
                                return d

                        def _to_float(v, d):
                            try:
                                return float(str(v).strip()) if v not in (None, "") else d
                            except Exception:
                                return d

                        cfg.entry_lot = _to_float(raw.get("ENTRY_LOT"), float(getattr(cfg, "entry_lot", 0.10) or 0.10))
                        cfg.entry_cooldown_sec = _to_float(
                            raw.get("ENTRY_COOLDOWN_SEC"),
                            float(getattr(cfg, "entry_cooldown_sec", 15.0) or 15.0),
                        )
                        cfg.ema_fast = _to_int(raw.get("EMA_FAST"), int(getattr(cfg, "ema_fast", 20) or 20))
                        cfg.ema_slow = _to_int(raw.get("EMA_SLOW"), int(getattr(cfg, "ema_slow", 50) or 50))
                        cfg.rsi_period = _to_int(raw.get("RSI_PERIOD"), int(getattr(cfg, "rsi_period", 14) or 14))
                        cfg.rsi_os = _to_float(raw.get("RSI_OS"), float(getattr(cfg, "rsi_os", 28.0) or 28.0))
                        cfg.rsi_ob = _to_float(raw.get("RSI_OB"), float(getattr(cfg, "rsi_ob", 72.0) or 72.0))
                        cfg.tp_money_usd = _to_float(
                            raw.get("TP_MONEY_USD"),
                            float(getattr(cfg, "tp_money_usd", 2.0) or 2.0),
                        )
                        cfg.dca_step_usd = _to_float(
                            raw.get("DCA_STEP_USD"),
                            float(getattr(cfg, "dca_step_usd", 2.0) or 2.0),
                        )
                        cfg.max_dca_orders = _to_int(
                            raw.get("MAX_DCA_ORDERS"),
                            int(getattr(cfg, "max_dca_orders", 10) or 10),
                        )
                        cfg.hedge_enabled = str(raw.get("HEDGE_ENABLED", getattr(cfg, "hedge_enabled", "1"))).strip().lower() in (
                            "1",
                            "true",
                            "yes",
                            "on",
                        )
                        cfg.hedge_dd_percent = _to_float(
                            raw.get("HEDGE_DD_PERCENT"),
                            float(getattr(cfg, "hedge_dd_percent", 15.0) or 15.0),
                        )
                        cfg.hedge_lot_multiplier = _to_float(
                            raw.get("HEDGE_LOT_MULTIPLIER"),
                            float(getattr(cfg, "hedge_lot_multiplier", 1.0) or 1.0),
                        )

                        log.info(
                            "[STRATEGY] fallback loaded strategy params from %s ; runtime MT5 context kept from job "
                            "profile_id=%s strategy_id=%s",
                            env_path,
                            job.get("profile_id"),
                            strategy_id,
                        )
                except Exception as e2:
                    log.debug("[STRATEGY] dotenv fallback skipped: %s", e2)

            try:
                if mt5 is not None and symbol:
                    base = str(symbol or "").strip()
                    candidates: list[str] = []
                    for x in (
                        base,
                        getattr(cfg, "symbol", None),
                        getattr(cfg, "symbol_mapped", None),
                        getattr(cfg, "symbol_base", None),
                    ):
                        xs = str(x or "").strip()
                        if xs and xs not in candidates:
                            candidates.append(xs)
                    if base:
                        for suf in ("m", "M"):
                            c = base + suf
                            if c not in candidates:
                                candidates.append(c)
                    info = None
                    resolved_sym = base
                    for cand in candidates:
                        try:
                            mt5.symbol_select(cand, True)
                        except Exception:
                            pass
                        inf = mt5.symbol_info(cand)
                        if inf is None:
                            continue
                        pt = float(getattr(inf, "point", 0.0) or 0.0)
                        if pt > 0.0:
                            info = inf
                            resolved_sym = cand
                            break
                        if info is None:
                            info = inf
                            resolved_sym = cand
                    if info is not None:
                        symbol = resolved_sym
                        cfg.point = float(getattr(info, "point", 0.0) or 0.0)
                        cfg.digits = int(getattr(info, "digits", 0) or 0)
                        cfg.trade_tick_size = float(getattr(info, "trade_tick_size", 0.0) or 0.0)
                        cfg.trade_tick_value = float(getattr(info, "trade_tick_value", 0.0) or 0.0)
                        cfg.trade_stops_level = int(getattr(info, "trade_stops_level", 0) or 0)
                        cfg.trade_freeze_level = int(getattr(info, "trade_freeze_level", 0) or 0)
            except Exception as e:
                log.debug("[STRATEGY] symbol_info hydrate skipped: %s", e)

            mt5_gateway = None
            infra_mt5 = None
            tried_gateway_modules = [
                "app.infra.mt5_gateway",
                "infra.mt5_gateway",
                "src.app.infra.mt5_gateway",
            ]

            for module_name in tried_gateway_modules:
                try:
                    infra_mt5 = importlib.import_module(module_name)
                    log.debug("[STRATEGY] optional MT5 gateway loaded: %s", module_name)
                    break
                except Exception:
                    continue

            if infra_mt5 is None:
                log.debug(
                    "[STRATEGY] optional MT5 gateway not used; no compatible module found in tried paths=%s",
                    tried_gateway_modules,
                )

            if infra_mt5 is not None:
                GatewayCls = getattr(infra_mt5, "MT5Gateway", None)
                if GatewayCls:
                    try:
                        gw = GatewayCls()
                        gw._initialized = True
                        mt5_gateway = gw
                    except Exception as e:
                        log.debug("[STRATEGY] MT5Gateway init skipped: %s", e)

            if mt5_cfg_ctx is None:
                mt5_cfg_ctx = _build_mt5_cfg_from_job(job)

            if mt5_client_ctx is None and mt5 is not None:
                mt5_client_ctx = mt5

            _set_attr_safe(cfg, "symbol", symbol)
            _set_attr_safe(cfg, "symbol_mapped", symbol)
            _set_attr_safe(cfg, "mt5_cfg", mt5_cfg_ctx)
            _set_attr_safe(cfg, "mt5_client", mt5_client_ctx)
            _set_attr_safe(cfg, "mt5", mt5_client_ctx, only_if_missing=True)
            _set_attr_safe(cfg, "stop_event", stop_evt, only_if_missing=True)
            _set_attr_safe(cfg, "config", cfg, only_if_missing=True)

            log.info(
                "[STRATEGY][CTX] prepared runtime context symbol=%s has_cfg=%s has_point=%s has_mt5_cfg=%s "
                "has_mt5_client=%s has_mt5=%s login=%s server=%s",
                symbol,
                cfg is not None,
                float(getattr(cfg, "point", 0.0) or 0.0) > 0.0,
                mt5_cfg_ctx is not None,
                mt5_client_ctx is not None,
                (mt5_client_ctx is not None) or (mt5 is not None),
                getattr(mt5_cfg_ctx, "login", None) if mt5_cfg_ctx is not None else None,
                getattr(mt5_cfg_ctx, "server", None) if mt5_cfg_ctx is not None else None,
            )

            ctx = StrategyContext(
                job=job,
                stop_event=stop_evt,
                symbol=symbol,
                cfg=cfg,
                mt5_gateway=mt5_gateway,
                mt5_cfg=mt5_cfg_ctx,
                mt5_client=mt5_client_ctx,
                log=log,
            )
            restore_metadata = _attempt_snapshot_restore(mod, ctx, job, log)
            job["_snapshot_restore"] = restore_metadata

            mirrored_handlers = _mirror_slot_handlers_to_loggers(
                log,
                mod_name,
                "infra.mt5_orders",
                "infra.mt5_execution_gateway",
                "infra.mt5_checks",
                "strategies.runtime",
                "strategies.ema_cross_dca.runtime",
                "strategies.ema_rescue.runtime",
            )

            _stdout = _StreamToLogger(log, "info")
            _stderr = _StreamToLogger(log, "error")
            hb_stop_evt, hb_thread = _start_bot_alive_heartbeat(job, log, stop_evt)
            snapshot_stop_evt, snapshot_thread = _start_snapshot_loop(mod, ctx, job, log, stop_evt)

            try:
                with contextlib.redirect_stdout(_stdout), contextlib.redirect_stderr(_stderr):
                    mod.run(ctx)

                log.info(
                    "[RUNTIME] phase=strategy_run_returned profile_id=%s slot_id=%s pid=%s strategy_id=%s",
                    job.get("profile_id"),
                    job.get("slot_id"),
                    os.getpid(),
                    strategy_id,
                )
                _save_runtime_snapshot(mod, ctx, job, log, reason="strategy_returned")
                _emit_bot_event(job, event="bot_stopped", status="stopped", reason="strategy_returned")
            finally:
                hb_stop_evt.set()
                if snapshot_stop_evt is not None:
                    snapshot_stop_evt.set()
                try:
                    hb_thread.join(timeout=2.0)
                except Exception:
                    pass
                if snapshot_thread is not None:
                    try:
                        snapshot_thread.join(timeout=2.0)
                    except Exception:
                        pass
                _unmirror_slot_handlers(mirrored_handlers)
                _stdout.flush()
                _stderr.flush()
        else:
            log.error("[STRATEGY] runner missing run(ctx) strategy_id=%s path=%s", strategy_id, run_py)
            _mark_active_job_fatal(
                job,
                log,
                reason="strategy_missing_run",
                message=f"runner missing run(ctx): {run_py}",
            )
            _push_event(
                _make_error_event(
                    job,
                    "strategy_load_failed",
                    f"runner missing run(ctx): {run_py}",
                    "start_bot",
                )
            )

    except Exception as e:
        try:
            ctx_for_snapshot = locals().get("ctx")
            if ctx_for_snapshot is not None and locals().get("mod") is not None:
                _save_runtime_snapshot(mod, ctx_for_snapshot, job, log, reason="strategy_exception")
        except Exception:
            pass
        _mark_active_job_fatal(job, log, reason="strategy_load_failed", message=str(e))
        log.error("[MINIAPP_LOGIN] ERROR strategy_load_failed strategy_id=%s error=%s", strategy_id, e)
        _emit_bot_event(job, event="bot_stopped", status="stopped", reason="strategy_exception", error=str(e))
        _push_event(_make_error_event(job, "strategy_load_failed", str(e), "start_bot"))
