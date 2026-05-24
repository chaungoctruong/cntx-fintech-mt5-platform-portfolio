from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import sys
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse


_module_log = logging.getLogger("runner.runtime_launcher.launcher")

from runner.app.interactive_mt5_handoff import (
    clear_launch_request,
    clear_launch_response,
    load_launch_response,
    write_launch_request,
)
from runner.app.runner_live_status import _current_process_session_id, _policy_target_session_id, _session_is_allowed
from runner.app.orchestrator.process_manager import ProcessManager
from runner.app.shared.config import RunnerEnv
from runner.app.shared.event_contract import normalize_slot_id
from runner.app.shared.execution_artifacts import clear_slot_execution_artifacts
from runner.app.shared.runner_paths import canonical_broker_name
from runner.app.shared.runtime_secrets import (
    cleanup_runtime_secret_ref,
    scrub_plaintext_password_fields,
    write_runtime_password_secret,
)
from runner.app.shared.terminal_ipc_lock import slot_terminal_lock_path
from runner.app.shared.terminal_process import (
    assert_no_terminal_for_path,
    kill_exact_terminal_path,
    terminal_pids_for_path,
)
from runner.models.slot_contract import slot_contract_id
from runner.models.resource_policy import resolve_runner_resource_policy
from runner.models.slot_runtime import SlotRuntimeRecord
from runner.runtime_launcher.snapshot_store import snapshot_path_for_job
from runner.schemas.commands import RunnerCommand, RuntimeLanguage
from runner.schemas.events import EventType, RunnerEvent


@dataclass(slots=True)
class RuntimeLaunchResult:
    slot_id: str
    worker_pid: int | None
    terminal_path: str
    active_job_path: Path | None = None
    adapter_pid: int | None = None
    handoff_pending: bool = False
    attach_existing_terminal: bool = False
    target_session_id: int | None = None
    ready_timeout_sec: float | None = None


class RuntimeLauncher:
    inline_interactive_handoff_wait_enabled = True

    def __init__(self, env: RunnerEnv, process_manager: ProcessManager, log, publisher=None) -> None:
        self._env = env
        self._process_manager = process_manager
        self._log = log
        self._publisher = publisher

    def _runner_id(self) -> str:
        return str(getattr(self._env, "runner_id", getattr(self._env, "node_id", "")) or "").strip()

    def _publish_event(self, event: RunnerEvent) -> None:
        if self._publisher is None:
            return
        try:
            publish_async = getattr(self._publisher, "publish_async", None)
            if callable(publish_async):
                publish_async(event)
                return
            self._publisher.publish(event)
        except Exception as exc:
            if self._log is not None:
                self._log.debug("[RUNTIME_LAUNCH] publish_event_failed event_type=%s err=%s", event.event_type, exc)

    def _active_job_path(self, profile_id: str) -> Path:
        return self._env.active_jobs_dir().resolve() / f"{profile_id}.json"

    def _pending_start_path(self, profile_id: str) -> Path:
        return self._env.pending_jobs_dir().resolve() / f"{profile_id}.json"

    def _detach_signal_path(self, profile_id: str) -> Path:
        return self._env.detach_signals_dir().resolve() / f"{profile_id}.json"

    def _detach_ack_path(self, profile_id: str) -> Path:
        return self._env.detach_ack_dir().resolve() / f"{profile_id}.json"

    def _clear_detach_artifacts(self, profile_id: str) -> None:
        profile_id = str(profile_id or "").strip()
        if not profile_id:
            return
        for path in (self._detach_signal_path(profile_id), self._detach_ack_path(profile_id)):
            try:
                path.unlink(missing_ok=True)
            except Exception:
                pass

    def _clear_warm_registry_artifact(self, slot_id: str) -> None:
        norm = normalize_slot_id(slot_id)
        if not norm:
            return
        try:
            (self._env.warm_registry_dir().resolve() / f"{norm}.json").unlink(missing_ok=True)
        except Exception:
            pass

    def _clear_slot_terminal_lock(self, slot_id: str, *, reason: str) -> None:
        norm = normalize_slot_id(slot_id)
        if not norm:
            return
        try:
            slot_terminal_lock_path(self._env, norm).unlink(missing_ok=True)
        except Exception as exc:
            if self._log is not None:
                self._log.debug(
                    "[RUNTIME_LAUNCH] slot_terminal_lock_cleanup_failed slot_id=%s reason=%s err=%s",
                    norm,
                    reason,
                    exc,
                )

    def cleanup_account_slot(
        self,
        *,
        account_id: str,
        slot_id: str,
        deployment_id: str = "",
        bot_name: str = "",
        bot_version: str = "",
        clear_runtime_snapshot: bool = False,
    ) -> None:
        account_id = str(account_id or "").strip()
        slot_id = str(slot_id or "").strip()
        deployment_id = str(deployment_id or "").strip()
        if slot_id:
            clear_launch_request(self._env, slot_id)
            clear_launch_response(self._env, slot_id)
            clear_slot_execution_artifacts(self._env, slot_id)
            self._clear_warm_registry_artifact(slot_id)
        if account_id:
            try:
                self._active_job_path(account_id).unlink(missing_ok=True)
            except Exception:
                pass
            self._clear_detach_artifacts(account_id)
        if clear_runtime_snapshot and (deployment_id or account_id):
            try:
                runtime_snapshots_dir = (self._env.storage_dir / "runtime_snapshots").resolve()
                runtime_snapshots_dir.mkdir(parents=True, exist_ok=True)
                snapshot_path_for_job(
                    {
                        "deployment_id": deployment_id,
                        "account_id": account_id,
                        "profile_id": account_id,
                        "strategy_id": bot_name,
                        "bot_version": bot_version,
                        "slot_id": slot_id,
                    },
                    base_dir=runtime_snapshots_dir,
                ).unlink(missing_ok=True)
            except Exception:
                pass

    def _pre_start_clean_slot(self, command: RunnerCommand, record: SlotRuntimeRecord) -> None:
        if not bool(getattr(self._env, "kill_terminal_before_start", False)):
            return
        terminal_path = str(record.terminal_path or "").strip()
        started = time.time()
        base_event = {
            "trace_id": command.trace_id,
            "command_id": command.command_id,
            "account_id": command.account_id,
            "deployment_id": command.deployment_id,
            "runner_id": self._runner_id(),
            "slot_id": slot_contract_id(record.slot_id),
            "command_type": command.command_type.value,
            "state": "PREPARING",
        }
        self._publish_event(
            RunnerEvent(
                event_type=EventType.SLOT_PRE_START_CLEAN_BEGIN,
                payload={"terminal_path": terminal_path, "reason": "start_bot"},
                **base_event,
            )
        )
        if self._log is not None:
            self._log.info(
                "[SLOT_PRE_START_CLEAN_BEGIN] runner_id=%s slot_id=%s account_id=%s deployment_id=%s command_id=%s trace_id=%s terminal_path=%s reason=start_bot",
                self._runner_id(),
                record.slot_id,
                command.account_id,
                command.deployment_id,
                command.command_id,
                command.trace_id,
                terminal_path,
            )
        killed_pids = kill_exact_terminal_path(terminal_path) if terminal_path else []
        self.cleanup_account_slot(
            account_id=command.account_id,
            slot_id=record.slot_id,
            deployment_id=command.deployment_id,
            clear_runtime_snapshot=True,
        )
        terminal_gone = assert_no_terminal_for_path(terminal_path) if terminal_path else True
        duration_ms = int((time.time() - started) * 1000)
        self._publish_event(
            RunnerEvent(
                event_type=EventType.SLOT_ARTIFACT_CLEANUP_DONE,
                payload={"terminal_path": terminal_path, "reason": "start_bot"},
                **base_event,
            )
        )
        self._publish_event(
            RunnerEvent(
                event_type=EventType.SLOT_PRE_START_CLEAN_DONE,
                payload={
                    "terminal_path": terminal_path,
                    "killed_pids": killed_pids,
                    "terminal_gone": terminal_gone,
                    "duration_ms": duration_ms,
                    "reason": "start_bot",
                },
                **base_event,
            )
        )
        if self._log is not None:
            self._log.info(
                "[SLOT_ARTIFACT_CLEANUP_DONE] runner_id=%s slot_id=%s account_id=%s deployment_id=%s command_id=%s trace_id=%s terminal_path=%s reason=start_bot",
                self._runner_id(),
                record.slot_id,
                command.account_id,
                command.deployment_id,
                command.command_id,
                command.trace_id,
                terminal_path,
            )
            self._log.info(
                "[SLOT_PRE_START_CLEAN_DONE] runner_id=%s slot_id=%s account_id=%s deployment_id=%s command_id=%s trace_id=%s terminal_path=%s killed_pids=%s terminal_gone=%s duration_ms=%s reason=start_bot",
                self._runner_id(),
                record.slot_id,
                command.account_id,
                command.deployment_id,
                command.command_id,
                command.trace_id,
                terminal_path,
                killed_pids,
                terminal_gone,
                duration_ms,
            )
        if terminal_path and not terminal_gone:
            raise RuntimeError("slot_pre_start_terminal_still_running")

    def load_active_job(self, profile_id: str) -> dict[str, Any]:
        return self._read_json(self._active_job_path(profile_id))

    def save_active_job(self, profile_id: str, payload: dict[str, Any]) -> Path:
        path = self._active_job_path(profile_id)
        self._write_active_job(path, profile_id, payload)
        return path

    def _process_running(self, pid: int) -> bool:
        if pid <= 0:
            return False
        is_running = getattr(self._process_manager, "is_process_running", None)
        if callable(is_running):
            return bool(is_running(pid))
        return True

    @staticmethod
    def _slot_terminal_running(terminal_path: str) -> bool:
        terminal_path = str(terminal_path or "").strip()
        if not terminal_path:
            return False
        try:
            return bool(terminal_pids_for_path(terminal_path))
        except Exception:
            return False

    def _write_json(self, path: Path, payload: dict[str, Any]) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        body = json.dumps(payload, ensure_ascii=False, indent=2)
        last_exc: Exception | None = None
        for attempt in range(8):
            tmp = path.with_name(f"{path.name}.{os.getpid()}.{uuid.uuid4().hex}.tmp")
            try:
                tmp.write_text(body, encoding="utf-8")
                os.replace(str(tmp), str(path))
                return
            except PermissionError as exc:
                last_exc = exc
            except OSError as exc:
                last_exc = exc
                if getattr(exc, "winerror", None) not in {32, 33}:
                    raise
            finally:
                try:
                    tmp.unlink(missing_ok=True)
                except Exception:
                    pass
            time.sleep(min(0.05 * (attempt + 1), 0.4))
        raise last_exc or RuntimeError(f"failed to write json state: {path}")

    @staticmethod
    def _read_json(path: Path) -> dict[str, Any]:
        try:
            raw = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return {}
        except OSError:
            _module_log.warning(
                "active_job/snapshot read failed (OS error)",
                exc_info=True,
                extra={
                    "phase": "launcher_read_json",
                    "reason": "os_error",
                    "path": str(path),
                    "hint": "permission denied or disk error; downstream lookups will see empty payload",
                },
            )
            return {}
        try:
            payload = json.loads(raw)
        except Exception:
            _module_log.warning(
                "active_job/snapshot json invalid; treating as empty",
                exc_info=True,
                extra={
                    "phase": "launcher_read_json",
                    "reason": "json_decode_error",
                    "path": str(path),
                    "size": len(raw or ""),
                    "preview": (raw or "")[:200],
                    "hint": "writer crashed mid-write or content corrupted; check writer process logs",
                },
            )
            return {}
        if not isinstance(payload, dict):
            _module_log.warning(
                "active_job/snapshot payload is not a dict",
                extra={
                    "phase": "launcher_read_json",
                    "reason": "payload_not_dict",
                    "path": str(path),
                    "content_type": type(payload).__name__,
                },
            )
            return {}
        return dict(payload)

    def _prepare_active_job_payload(self, profile_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        prepared = dict(payload or {})
        password = str(prepared.get("account_password") or prepared.get("password") or "").strip()
        if password and not isinstance(prepared.get("credential_ref"), dict):
            prepared["credential_ref"] = write_runtime_password_secret(
                self._env,
                profile_id=str(prepared.get("profile_id") or profile_id or "").strip(),
                password=password,
                command_id=str(prepared.get("cmd_id") or "").strip(),
                trace_id=str(prepared.get("trace_id") or "").strip(),
            )
        scrub_plaintext_password_fields(prepared)
        return prepared

    def _write_active_job(self, path: Path, profile_id: str, payload: dict[str, Any]) -> None:
        prepared = self._prepare_active_job_payload(profile_id, payload)
        payload.clear()
        payload.update(prepared)
        self._write_json(path, payload)

    @staticmethod
    def _runtime_generation(value: Any) -> int:
        try:
            return int(value or 0)
        except Exception:
            return 0

    def _ensure_runtime_owner(self, payload: dict[str, Any], *, refresh: bool = False) -> None:
        token = str(payload.get("runtime_owner_token") or "").strip()
        generation = self._runtime_generation(payload.get("runtime_generation"))
        if refresh or not token:
            payload["runtime_owner_token"] = uuid.uuid4().hex
            payload["runtime_generation"] = max(1, generation + 1)
            payload["runtime_owner_issued_at"] = time.time()
        elif generation <= 0:
            payload["runtime_generation"] = 1

    @staticmethod
    def _runtime_owner_env(payload: dict[str, Any]) -> dict[str, str]:
        env: dict[str, str] = {}
        token = str(payload.get("runtime_owner_token") or "").strip()
        generation = str(payload.get("runtime_generation") or "").strip()
        if token:
            env["RUNNER_RUNTIME_OWNER_TOKEN"] = token
        if generation:
            env["RUNNER_RUNTIME_GENERATION"] = generation
        return env

    @staticmethod
    def _runtime_secret_env(payload: dict[str, Any]) -> dict[str, str]:
        ref = payload.get("credential_ref")
        if not isinstance(ref, dict):
            return {}
        env: dict[str, str] = {"RUNNER_PASSWORD_PRESENT": "1"}
        path = str(ref.get("path") or "").strip()
        secret_id = str(ref.get("secret_id") or "").strip()
        if path:
            env["RUNNER_CREDENTIAL_REF_PATH"] = path
        if secret_id:
            env["RUNNER_CREDENTIAL_SECRET_ID"] = secret_id
        return env

    @staticmethod
    def _requested_broker(command: RunnerCommand) -> str:
        broker_metadata = dict(command.broker_metadata or {})
        raw_broker = str(
            command.account.broker
            or broker_metadata.get("broker")
            or broker_metadata.get("broker_name")
            or ""
        ).strip()
        raw_server = str(
            command.server
            or broker_metadata.get("server")
            or broker_metadata.get("mt5_server")
            or ""
        ).strip()
        return canonical_broker_name(broker=raw_broker, server=raw_server)

    @staticmethod
    def _slot_broker(record: SlotRuntimeRecord) -> str:
        raw_broker = str(record.metadata.get("broker") or "").strip()
        raw_server = str(record.metadata.get("server") or "").strip()
        return canonical_broker_name(broker=raw_broker, server=raw_server)

    def _strict_db_credential_source_enabled(self) -> bool:
        return bool(getattr(self._env, "strict_db_credential_source", True))

    def _validate_runtime_credentials_for_start(self, command: RunnerCommand) -> None:
        if not self._strict_db_credential_source_enabled():
            return
        login = str(command.login or "").strip()
        password = str(command.account.password or "").strip()
        server = str(command.server or "").strip()
        try:
            login_valid = int(login) > 0
        except Exception:
            login_valid = False
        if not (login_valid and password and server):
            raise RuntimeError("missing_runtime_credentials")

    def _validate_ipc_ready_for_launch(self, command: RunnerCommand, record: SlotRuntimeRecord) -> None:
        if bool(getattr(self._env, "kill_terminal_before_start", False)):
            if record.state.value in {"DEGRADED", "BROKEN", "REJECTED", "REBUILDING"}:
                raise RuntimeError("slot_degraded" if record.state.value == "DEGRADED" else f"slot_unavailable_state:{record.state.value}")
            return
        if not bool(getattr(self._env, "require_ipc_ready_for_start", True)):
            return
        # Defense in depth for the product contract:
        # verified account credentials in PostgreSQL are not enough to START.
        # The runtime slot must already be owned by its resident worker and
        # proven IPC-ready for this broker/server before any bot process is
        # launched against the exact terminal64.exe path.
        if record.state.value in {"DEGRADED", "BROKEN", "REJECTED", "REBUILDING"}:
            raise RuntimeError("slot_degraded" if record.state.value == "DEGRADED" else f"slot_unavailable_state:{record.state.value}")
        if record.state.value not in {"IPC_READY", "WARM_IDLE", "READY", "STOPPED", "PREPARING"}:
            raise RuntimeError("slot_not_ipc_ready")
        if not bool(record.metadata.get("ipc_ready", False)):
            raise RuntimeError("slot_not_ipc_ready")
        if bool(getattr(self._env, "require_resident_worker_for_start", True)):
            if not bool(record.metadata.get("resident_worker_owner", False)):
                raise RuntimeError("slot_resident_worker_missing")
            if int(record.metadata.get("resident_worker_pid") or 0) <= 0:
                raise RuntimeError("slot_resident_worker_missing")
            freshness_sec = float(getattr(self._env, "resident_worker_freshness_sec", 0.0) or 0.0)
            if freshness_sec > 0.0:
                try:
                    heartbeat_at = float(record.metadata.get("resident_worker_heartbeat_at") or 0.0)
                except Exception:
                    heartbeat_at = 0.0
                if heartbeat_at <= 0.0 or (time.time() - heartbeat_at) > freshness_sec:
                    raise RuntimeError("slot_resident_worker_stale")
        requested_broker = self._requested_broker(command).lower()
        slot_broker = self._slot_broker(record).strip().lower()
        if requested_broker and slot_broker and requested_broker != slot_broker:
            raise RuntimeError("slot_broker_mismatch")
        requested_server = str(command.server or "").strip().lower()
        slot_server = str(record.metadata.get("server") or "").strip().lower()
        if requested_server and slot_server and requested_server != slot_server:
            raise RuntimeError("slot_broker_mismatch")
        freshness_sec = float(getattr(self._env, "ipc_ready_freshness_sec", 0.0) or 0.0)
        if freshness_sec > 0.0:
            try:
                last_health = float(record.metadata.get("last_ipc_healthcheck_at") or 0.0)
            except Exception:
                last_health = 0.0
            if last_health <= 0.0 or (time.time() - last_health) > freshness_sec:
                raise RuntimeError("slot_ipc_ready_stale")

    @staticmethod
    def _coerce_symbols(value: Any) -> list[str]:
        if isinstance(value, (list, tuple, set)):
            raw_items = list(value)
        elif isinstance(value, str):
            raw_items = re.split(r"[,;]", value)
        else:
            raw_items = [value]

        symbols: list[str] = []
        for item in raw_items:
            text = str(item or "").strip()
            if text and text not in symbols:
                symbols.append(text)
        return symbols

    def _resolve_job_symbols(self, command: RunnerCommand) -> list[str]:
        strategy_params = dict(command.strategy_params or {})
        payload = dict(command.payload or {})
        broker_metadata = dict(command.broker_metadata or {})
        resource_hints = dict(command.bot.resource_hints or {}) if command.bot is not None else {}

        for source in (
            strategy_params.get("symbols"),
            strategy_params.get("symbol"),
            payload.get("symbols"),
            payload.get("symbol"),
            broker_metadata.get("symbols"),
            broker_metadata.get("symbol"),
            resource_hints.get("symbols"),
            resource_hints.get("symbol"),
            resource_hints.get("default_symbols"),
            resource_hints.get("default_symbol"),
        ):
            symbols = self._coerce_symbols(source)
            if symbols:
                return symbols
        return []

    def _gsalgo_source_root(self, command: RunnerCommand) -> Path:
        bot = command.bot
        assert bot is not None
        command_payload = dict(command.payload or {})
        strategy_params = dict(command.strategy_params or {})
        broker_metadata = dict(command.broker_metadata or {})
        configured_source = str(
            self._first_value(
                command_payload,
                strategy_params,
                broker_metadata,
                bot.resource_hints,
                keys=(
                    "source_root",
                    "source_path",
                    "runner_uri",
                    "package_uri",
                    "package_path",
                    "gsalgo_source_root",
                    "bot_source_root",
                ),
            )
            or os.getenv("RUNNER_GSALGO_SOURCE_ROOT")
            or ""
        ).strip()
        local_root = (self._bot_trading_root() / "GsAlgo").resolve()
        if not configured_source:
            return local_root
        try:
            return self._resolve_runner_resource_uri(configured_source)
        except RuntimeError as exc:
            if "runner_uri_node_mismatch:" not in str(exc):
                raise
            if not local_root.is_dir():
                raise
            # PRODUCT LOCK: backend may still carry a package URI from a
            # sibling Windows runner. This runner must use its local GsAlgo
            # checkout instead of rejecting START_BOT for a URI node mismatch.
            try:
                self._log.warning(
                    "gsalgo_foreign_runner_uri_using_local_root source=%s local_root=%s err=%s",
                    configured_source,
                    local_root,
                    exc,
                )
            except Exception:
                pass
            return local_root

    def _resolve_gsalgo_default_symbols(self, command: RunnerCommand) -> list[str]:
        bot = command.bot
        if bot is None:
            return []
        command_payload = dict(command.payload or {})
        strategy_params = dict(command.strategy_params or {})
        broker_metadata = dict(command.broker_metadata or {})

        configured_default = self._first_value(
            command_payload,
            strategy_params,
            broker_metadata,
            bot.resource_hints,
            keys=(
                "default_symbols",
                "default_symbol",
                "gsalgo_symbols",
                "gsalgo_symbol",
                "trade_symbols",
                "trade_symbol",
            ),
        )
        for source in (
            configured_default,
            os.getenv("RUNNER_GSALGO_DEFAULT_SYMBOLS"),
            os.getenv("RUNNER_GSALGO_DEFAULT_SYMBOL"),
            os.getenv("GSALGO_SYMBOLS"),
            os.getenv("GSALGO_SYMBOL"),
        ):
            symbols = self._coerce_symbols(source)
            if symbols:
                return symbols

        broker_text = " ".join(
            str(value or "")
            for value in (
                command.server,
                getattr(command.account, "broker", ""),
                broker_metadata.get("broker"),
                broker_metadata.get("broker_name"),
            )
        ).lower()
        if "exness" in broker_text:
            return ["XAUUSDm"]

        template_path = self._gsalgo_source_root(command) / "deploy" / "worker.config.template.json"
        try:
            config = json.loads(template_path.read_text(encoding="utf-8"))
            if isinstance(config, dict):
                for source in (config.get("symbols"), config.get("symbol")):
                    symbols = self._coerce_symbols(source)
                    if symbols:
                        return symbols
        except Exception:
            pass
        return ["XAUUSD"]

    @staticmethod
    def _safe_runtime_id(value: Any, fallback: str = "runtime") -> str:
        text = str(value or "").strip()
        text = re.sub(r"[^A-Za-z0-9_]+", "_", text).strip("_")
        if not text:
            text = fallback
        if text[0].isdigit():
            text = f"r_{text}"
        return text[:48]

    @staticmethod
    def _safe_postgres_schema(*parts: Any) -> str:
        raw = "_".join(str(part or "").strip() for part in parts if str(part or "").strip())
        digest = hashlib.sha1(raw.encode("utf-8", errors="ignore")).hexdigest()[:10]
        base = RuntimeLauncher._safe_runtime_id(raw, "account")[:42]
        schema = f"gs_{base}_{digest}"
        if schema[0].isdigit():
            schema = f"gs_{schema}"
        return schema[:63]

    @staticmethod
    def _nested_config_value(source: dict[str, Any], *path: str) -> Any:
        current: Any = source
        for key in path:
            if not isinstance(current, dict):
                return None
            current = current.get(key)
        return current if current not in (None, "") else None

    @staticmethod
    def _env_bool(name: str, default: bool = False) -> bool:
        raw = str(os.getenv(name, "true" if default else "false") or "").strip().lower()
        return raw in {"1", "true", "yes", "on"}

    @staticmethod
    def _validate_gsalgo_postgres_dsn(dsn: str) -> None:
        text = str(dsn or "").strip()
        if not text:
            raise RuntimeError("missing_gsalgo_postgres_dsn")

        parsed = urlparse(text)
        if parsed.scheme not in {"postgres", "postgresql"}:
            raise RuntimeError("invalid_gsalgo_postgres_dsn")

        host = str(parsed.hostname or "").strip().lower()
        if not host:
            raise RuntimeError("invalid_gsalgo_postgres_dsn")

        local_hosts = {"localhost", "127.0.0.1", "::1", "[::1]"}
        if host in local_hosts and not RuntimeLauncher._env_bool("RUNNER_GSALGO_ALLOW_LOCAL_POSTGRES_DSN", False):
            raise RuntimeError("unsafe_gsalgo_postgres_dsn_localhost")

    def _resolve_gsalgo_postgres_dsn(
        self,
        command_payload: dict[str, Any],
        strategy_params: dict[str, Any],
        broker_metadata: dict[str, Any],
    ) -> str:
        # Product contract: GsAlgo state storage must come from the hydrated
        # backend package or runner environment.  Bot-source template defaults
        # are intentionally ignored so a VPS cannot silently fall back to
        # localhost PostgreSQL and crash after BOT_STARTED.
        for source in (command_payload, strategy_params, broker_metadata):
            value = self._first_value(
                source,
                keys=("state_dsn", "postgres_dsn", "gsalgo_postgres_dsn"),
            )
            if value not in (None, ""):
                dsn = str(value).strip()
                self._validate_gsalgo_postgres_dsn(dsn)
                return dsn
            for path in (("state", "dsn"), ("config", "state", "dsn")):
                nested = self._nested_config_value(source, *path)
                if nested not in (None, ""):
                    dsn = str(nested).strip()
                    self._validate_gsalgo_postgres_dsn(dsn)
                    return dsn

        dsn = str(os.getenv("RUNNER_GSALGO_POSTGRES_DSN") or os.getenv("GSALGO_POSTGRES_DSN") or "").strip()
        self._validate_gsalgo_postgres_dsn(dsn)
        return dsn

    def _resolve_gsalgo_state_mode(
        self,
        command_payload: dict[str, Any],
        strategy_params: dict[str, Any],
        broker_metadata: dict[str, Any],
    ) -> str:
        for source in (command_payload, strategy_params, broker_metadata):
            value = self._first_value(source, keys=("state_mode", "gsalgo_state_mode", "gsalgo_state_backend"))
            if value not in (None, ""):
                return str(value).strip().lower()
            for path in (("state", "mode"), ("config", "state", "mode")):
                nested = self._nested_config_value(source, *path)
                if nested not in (None, ""):
                    return str(nested).strip().lower()
        return str(os.getenv("RUNNER_GSALGO_STATE_MODE") or "backend_api").strip().lower()

    def _resolve_gsalgo_state_backend_url(
        self,
        command_payload: dict[str, Any],
        strategy_params: dict[str, Any],
        broker_metadata: dict[str, Any],
    ) -> str:
        for source in (command_payload, strategy_params, broker_metadata):
            value = self._first_value(
                source,
                keys=("state_backend_url", "gsalgo_state_backend_url", "backend_url"),
            )
            if value not in (None, ""):
                return str(value).strip().rstrip("/")
            for path in (("state", "backend_url"), ("config", "state", "backend_url")):
                nested = self._nested_config_value(source, *path)
                if nested not in (None, ""):
                    return str(nested).strip().rstrip("/")

        url = str(
            os.getenv("RUNNER_GSALGO_STATE_BACKEND_URL")
            or self._env.backend_url
            or os.getenv("RUNNER_CONTROL_PLANE_URL")
            or os.getenv("BACKEND_URL")
            or ""
        ).strip().rstrip("/")
        if not url:
            raise RuntimeError("missing_gsalgo_state_backend_url")
        return url

    def _resolve_gsalgo_state_api_prefix(
        self,
        command_payload: dict[str, Any],
        strategy_params: dict[str, Any],
        broker_metadata: dict[str, Any],
    ) -> str:
        for source in (command_payload, strategy_params, broker_metadata):
            value = self._first_value(source, keys=("state_api_prefix", "gsalgo_state_api_prefix"))
            if value not in (None, ""):
                return str(value).strip() or "/api/v2/runner/bot-state/gsalgo"
            for path in (("state", "api_prefix"), ("config", "state", "api_prefix")):
                nested = self._nested_config_value(source, *path)
                if nested not in (None, ""):
                    return str(nested).strip() or "/api/v2/runner/bot-state/gsalgo"
        return str(os.getenv("RUNNER_GSALGO_STATE_API_PREFIX") or f"{self._env.backend_runner_api_prefix}/bot-state/gsalgo").strip()

    def _build_gsalgo_state_config(
        self,
        command: RunnerCommand,
        record: SlotRuntimeRecord,
        command_payload: dict[str, Any],
        strategy_params: dict[str, Any],
        broker_metadata: dict[str, Any],
    ) -> dict[str, Any]:
        schema = str(
            self._first_value(
                command_payload,
                strategy_params,
                broker_metadata,
                keys=("state_schema", "postgres_schema", "gsalgo_schema"),
            )
            or self._safe_postgres_schema(command.account_id, command.login, command.server, command.deployment_id)
        )
        mode = self._resolve_gsalgo_state_mode(command_payload, strategy_params, broker_metadata)
        if mode in {"backend", "backend_api", "control_plane", "api"}:
            # Product default: Windows never gets a PostgreSQL DSN.  The Linux
            # control plane owns PostgreSQL and exposes a runner-authenticated
            # bot-state API for candles, order intents, executions, and health.
            return {
                "mode": "backend_api",
                "schema": schema,
                "backend_url": self._resolve_gsalgo_state_backend_url(command_payload, strategy_params, broker_metadata),
                "api_prefix": self._resolve_gsalgo_state_api_prefix(command_payload, strategy_params, broker_metadata),
                "api_key_env": "BACKEND_API_KEY",
                "api_key_header": self._env.backend_api_header_name,
                "auth_bearer_enabled": bool(self._env.backend_auth_bearer_enabled),
                "timeout_sec": float(getattr(self._env, "backend_http_timeout_sec", 10.0) or 10.0),
                "runner_id": command.runner_id or self._env.node_id,
                "slot_id": record.slot_id,
                "account_id": command.account_id,
                "deployment_id": command.deployment_id,
                "bot_id": "gsalgo_mt5_bot",
            }
        if mode in {"postgres", "postgresql", "direct_postgres"}:
            if not self._env_bool("RUNNER_GSALGO_ALLOW_DIRECT_POSTGRES_STATE", False):
                raise RuntimeError("direct_gsalgo_postgres_state_disabled")
            return {
                "mode": "postgres",
                "dsn": self._resolve_gsalgo_postgres_dsn(command_payload, strategy_params, broker_metadata),
                "schema": schema,
            }
        raise RuntimeError(f"unsupported_gsalgo_state_mode:{mode}")

    @staticmethod
    def _stable_magic(*parts: Any) -> int:
        raw = "|".join(str(part or "").strip() for part in parts if str(part or "").strip())
        digest = hashlib.sha1(raw.encode("utf-8", errors="ignore")).hexdigest()
        return 880000 + (int(digest[:8], 16) % 900000)

    @staticmethod
    def _first_value(*sources: dict[str, Any], keys: tuple[str, ...]) -> Any:
        for source in sources:
            for key in keys:
                if key in source and source.get(key) not in (None, ""):
                    return source.get(key)
        return None

    @staticmethod
    def _first_trading_config_value(*sources: dict[str, Any], keys: tuple[str, ...]) -> Any:
        for source in sources:
            candidates: list[dict[str, Any]] = []
            overrides = source.get("bot_config_overrides")
            if isinstance(overrides, dict) and isinstance(overrides.get("trading"), dict):
                candidates.append(dict(overrides["trading"]))
            nested_config = source.get("config")
            if isinstance(nested_config, dict) and isinstance(nested_config.get("trading"), dict):
                candidates.append(dict(nested_config["trading"]))
            if isinstance(source.get("trading"), dict):
                candidates.append(dict(source["trading"]))
            candidates.append(source)
            for candidate in candidates:
                for key in keys:
                    if key in candidate and candidate.get(key) not in (None, ""):
                        return candidate.get(key)
        return None

    @staticmethod
    def _positive_float(value: Any, field_name: str) -> float:
        try:
            parsed = float(value)
        except Exception as exc:
            raise ValueError(f"{field_name} must be a positive number.") from exc
        if parsed <= 0:
            raise ValueError(f"{field_name} must be a positive number.")
        return parsed

    @staticmethod
    def _positive_int(value: Any, field_name: str) -> int:
        try:
            parsed = int(value)
        except Exception as exc:
            raise ValueError(f"{field_name} must be a positive integer.") from exc
        if parsed <= 0:
            raise ValueError(f"{field_name} must be a positive integer.")
        return parsed

    @staticmethod
    def _bool_value(value: Any, field_name: str) -> bool:
        if isinstance(value, bool):
            return value
        if isinstance(value, (int, float)) and value in {0, 1}:
            return bool(value)
        if isinstance(value, str):
            normalized = value.strip().lower()
            if normalized in {"1", "true", "yes", "y", "on"}:
                return True
            if normalized in {"0", "false", "no", "n", "off"}:
                return False
        raise ValueError(f"{field_name} must be a boolean.")

    def _project_root(self) -> Path:
        return Path(__file__).resolve().parents[2]

    def _bot_trading_root(self) -> Path:
        configured = str(getattr(self._env, "bot_trading_root", "") or "").strip()
        if configured:
            return Path(configured).expanduser().resolve()
        return (self._project_root() / "bot-trading").resolve()

    def _resolve_runner_resource_uri(self, value: str) -> Path:
        raw = str(value or "").strip()
        parsed = urlparse(raw)
        if parsed.scheme.lower() != "runner":
            return Path(raw).expanduser().resolve()

        runner_id = str(parsed.netloc or "").strip()
        local_runner_id = str(getattr(self._env, "node_id", "") or "").strip()
        if runner_id and local_runner_id and runner_id != local_runner_id:
            raise RuntimeError(f"runner_uri_node_mismatch:{runner_id}!={local_runner_id}")

        parts = [unquote(part) for part in parsed.path.strip("/").split("/") if part]
        if not parts:
            return self._bot_trading_root()

        first = parts[0].strip()
        tail = parts[1:]
        first_key = first.lower().replace("-", "_")
        if first_key in {"bot_trading", "bots", "packages"}:
            return (self._bot_trading_root().joinpath(*tail)).resolve()
        if first_key in {"mt5", "mt5_slots", "slots"}:
            mt5_root = Path(str(getattr(self._env, "mt5_instances_dir", "") or "")).expanduser().resolve()
            return mt5_root.joinpath(*tail).resolve()
        if first_key in {"workers", "bot_runtimes", "runtime"}:
            return (self._env.storage_dir / "bot_runtimes").joinpath(*tail).resolve()

        return (self._bot_trading_root().joinpath(*parts)).resolve()

    def _is_gsalgo_external_runtime(self, command: RunnerCommand) -> bool:
        bot = command.bot
        if bot is None:
            return False
        payload = dict(command.payload or {})
        strategy_params = dict(command.strategy_params or {})
        broker_metadata = dict(command.broker_metadata or {})
        runtime_adapter = self._first_value(
            payload,
            strategy_params,
            broker_metadata,
            bot.resource_hints,
            keys=("runtime_adapter", "external_runtime", "bot_runtime"),
        )
        if str(runtime_adapter or "").strip().lower() in ("gsalgo", "gsalgo_mt5", "gsalgo_mt5_bot"):
            return True
        bot_name = str(bot.bot_name or "").strip().lower()
        if bot_name in {"gsalgo", "gsalgo_mt5", "gsalgo_mt5_bot"}:
            return True
        entrypoint = str(bot.entrypoint or "").strip().replace("\\", "/").lower()
        return "gsalgo" in entrypoint and entrypoint.endswith("bot.py")

    def _build_gsalgo_runtime_config(
        self,
        command: RunnerCommand,
        record: SlotRuntimeRecord,
        payload: dict[str, Any],
        *,
        symbols: list[str],
    ) -> dict[str, Any]:
        bot = command.bot
        assert bot is not None
        strategy_params = dict(command.strategy_params or {})
        command_payload = dict(command.payload or {})
        broker_metadata = dict(command.broker_metadata or {})

        source_root = self._gsalgo_source_root(command)
        template_path = source_root / "deploy" / "worker.config.template.json"
        try:
            config = json.loads(template_path.read_text(encoding="utf-8"))
            if not isinstance(config, dict):
                config = {}
        except Exception:
            config = {}

        config.setdefault("mode", "live_mt5")
        config.setdefault("data_source", "mt5")
        config["mode"] = "live_mt5"
        config["data_source"] = "mt5"
        if symbols:
            config["symbol"] = symbols[0]
        warmup_bars = self._first_value(
            command_payload,
            strategy_params,
            broker_metadata,
            keys=("warmup_bars", "gsalgo_warmup_bars"),
        )
        if warmup_bars in (None, ""):
            env_warmup_bars = os.getenv("RUNNER_GSALGO_DEFAULT_WARMUP_BARS")
            warmup_bars = env_warmup_bars if env_warmup_bars not in (None, "") else config.get("warmup_bars", 5000)
        config["warmup_bars"] = self._positive_int(warmup_bars, "warmup_bars")

        for key in ("trade_qty", "sl_points", "tp_points", "poll_seconds", "higher_timeframe_minutes", "mss_offset"):
            value = self._first_value(command_payload, strategy_params, broker_metadata, keys=(key,))
            if value not in (None, ""):
                config[key] = value

        trading_unit = self._first_trading_config_value(
            command_payload,
            strategy_params,
            broker_metadata,
            keys=("trading_unit", "unit"),
        )
        if trading_unit not in (None, ""):
            unit = str(trading_unit).strip().lower()
            if unit not in {"price_distance", "points"}:
                raise ValueError(f"unsupported_gsalgo_trading_unit:{trading_unit}")

        trading_overrides = (
            ("trade_qty", "config.trading.lot_size", ("lot_size",)),
            ("sl_points", "config.trading.stop_loss", ("stop_loss", "stop_loss_price_distance")),
            ("tp_points", "config.trading.take_profit", ("take_profit", "take_profit_price_distance")),
        )
        for config_key, field_name, keys in trading_overrides:
            value = self._first_trading_config_value(
                command_payload,
                strategy_params,
                broker_metadata,
                keys=keys,
            )
            if value not in (None, ""):
                config[config_key] = self._positive_float(value, field_name)

        dca_enabled = self._first_trading_config_value(
            command_payload,
            strategy_params,
            broker_metadata,
            keys=("dca_enabled", "enable_dca"),
        )
        if dca_enabled not in (None, ""):
            dca_raw = config.get("dca")
            if isinstance(dca_raw, bool):
                dca_config = {"enabled": dca_raw}
            elif isinstance(dca_raw, dict):
                dca_config = dict(dca_raw)
            else:
                dca_config = {}
            dca_config["enabled"] = self._bool_value(dca_enabled, "config.trading.dca_enabled")
            config["dca"] = dca_config

        risk = dict(config.get("risk") or {})
        spread_value = self._first_value(
            command_payload,
            strategy_params,
            broker_metadata,
            keys=("max_spread_points", "gsalgo_max_spread_points"),
        )
        explicit_spread_value = spread_value not in (None, "")
        if not explicit_spread_value:
            env_spread_value = os.getenv("RUNNER_GSALGO_MAX_SPREAD_POINTS") or os.getenv("GSALGO_MAX_SPREAD_POINTS")
            if env_spread_value not in (None, ""):
                spread_value = env_spread_value
                explicit_spread_value = True
            else:
                spread_value = risk.get("max_spread_points") or 500
        try:
            parsed_spread = float(spread_value)
        except Exception:
            parsed_spread = 500.0
        if not explicit_spread_value and parsed_spread < 500.0:
            parsed_spread = 500.0
        risk["max_spread_points"] = parsed_spread
        config["risk"] = risk

        runtime_key = self._safe_runtime_id(
            command.deployment_id or command.account_id or record.slot_id,
            "gsalgo",
        )
        runtime_root = (self._env.storage_dir / "bot_runtimes" / runtime_key).resolve()
        logs_dir = runtime_root / "logs"
        runtime_dir = runtime_root / "runtime"
        config_dir = runtime_root / "config"
        for folder in (logs_dir, runtime_dir, config_dir):
            folder.mkdir(parents=True, exist_ok=True)

        state = self._build_gsalgo_state_config(
            command,
            record,
            command_payload,
            strategy_params,
            broker_metadata,
        )
        config["state"] = state

        mt5 = dict(config.get("mt5") or {})
        mt5["terminal_path"] = str(record.terminal_path or payload.get("terminal_path") or "").strip()
        try:
            mt5["login"] = int(command.login)
        except Exception:
            mt5["login"] = command.login
        # GsAlgo still expects this config field; cleanup_slot removes the file and the marker keeps the risk explicit.
        mt5["password"] = command.account.password
        mt5["password_storage"] = "plaintext_external_runtime_config"
        mt5["server"] = command.server
        magic_value = self._first_value(command_payload, strategy_params, broker_metadata, keys=("magic", "mt5_magic"))
        try:
            mt5["magic"] = int(magic_value) if magic_value not in (None, "") else self._stable_magic(command.account_id, command.login, command.server, command.deployment_id)
        except Exception:
            mt5["magic"] = self._stable_magic(command.account_id, command.login, command.server, command.deployment_id)
        mt5["comment"] = str(mt5.get("comment") or f"GsAlgo {record.slot_id}").strip()[:31]
        config["mt5"] = mt5

        config["log_file"] = str((logs_dir / "trades.csv").resolve())
        logging_config = dict(config.get("logging") or {})
        logging_config.setdefault("level", "INFO")
        logging_config["directory"] = str(logs_dir)
        logging_config["json_file"] = str(logging_config.get("json_file") or "bot.jsonl")
        config["logging"] = logging_config

        config_path = config_dir / "config.json"
        self._write_json(config_path, config)

        configured_python = str(
            self._first_value(
                command_payload,
                strategy_params,
                broker_metadata,
                bot.resource_hints,
                keys=("python", "python_exe", "venv_python", "gsalgo_python"),
            )
            or os.getenv("RUNNER_GSALGO_PYTHON")
            or ""
        ).strip()
        default_venv_python = (self._bot_trading_root() / ".venv" / "Scripts" / "python.exe").resolve()
        python_exe = Path(configured_python).resolve() if configured_python else (default_venv_python if default_venv_python.exists() else Path(sys.executable).resolve())

        return {
            "adapter": "external_python_process",
            "bot_name": "gsalgo_mt5_bot",
            "source_root": str(source_root),
            "python": str(python_exe),
            "bot_py": str((source_root / "bot.py").resolve()),
            "config_path": str(config_path.resolve()),
            "logs_dir": str(logs_dir),
            "runtime_dir": str(runtime_dir),
            "state_schema": state["schema"],
            "magic": mt5["magic"],
        }

    def _extract_dca_enabled_update(self, command: RunnerCommand) -> bool | None:
        value = self._first_trading_config_value(
            dict(command.payload or {}),
            dict(command.strategy_params or {}),
            dict(command.broker_metadata or {}),
            keys=("dca_enabled", "enable_dca"),
        )
        if value in (None, ""):
            return None
        return self._bool_value(value, "config.trading.dca_enabled")

    def update_bot_config(self, command: RunnerCommand, record: SlotRuntimeRecord) -> dict[str, Any]:
        profile_id = str(command.account_id or record.account_id or "").strip()
        if not profile_id:
            raise RuntimeError("missing_profile_id")

        active_job_path = self._active_job_path(profile_id)
        active_job = self._read_json(active_job_path)
        if not active_job:
            raise RuntimeError("active_job_missing")

        requested_deployment = str(command.deployment_id or "").strip()
        active_deployment = str(active_job.get("deployment_id") or record.deployment_id or "").strip()
        if requested_deployment and active_deployment and requested_deployment != active_deployment:
            raise RuntimeError("active_job_deployment_mismatch")

        runtime = active_job.get("external_bot_runtime") if isinstance(active_job.get("external_bot_runtime"), dict) else {}
        config_path = Path(str(runtime.get("config_path") or active_job.get("config_path") or "").strip())
        if not str(config_path):
            raise RuntimeError("runtime_config_path_missing")
        try:
            config_path = config_path.expanduser().resolve()
        except Exception:
            config_path = Path(str(config_path))
        if not config_path.is_file():
            raise RuntimeError(f"runtime_config_missing:{config_path}")

        dca_enabled = self._extract_dca_enabled_update(command)
        if dca_enabled is None:
            raise RuntimeError("no_supported_config_update_fields")

        config = self._read_json(config_path)
        if not config:
            raise RuntimeError("runtime_config_invalid")
        dca_raw = config.get("dca")
        if isinstance(dca_raw, dict):
            dca_config = dict(dca_raw)
        elif isinstance(dca_raw, bool):
            dca_config = {"enabled": dca_raw}
        else:
            dca_config = {}
        old_dca_enabled = bool(dca_config.get("enabled", False))
        dca_config["enabled"] = bool(dca_enabled)
        config["dca"] = dca_config
        config["runtime_config_updated_at"] = time.time()
        config["runtime_config_update_command_id"] = command.command_id
        config["runtime_config_contract_version"] = int(
            self._first_value(dict(command.payload or {}), keys=("config_contract_version",)) or 1
        )
        self._write_json(config_path, config)

        now = time.time()
        active_job["runtime_config_updated_at"] = now
        active_job["runtime_config_update_command_id"] = command.command_id
        active_job["runtime_config_update_trace_id"] = command.trace_id
        active_job["runtime_config_update_deployment_id"] = command.deployment_id
        active_job["last_config_update"] = {
            "dca_enabled": bool(dca_enabled),
            "previous_dca_enabled": old_dca_enabled,
            "config_path": str(config_path),
            "updated_at": now,
        }
        self._write_active_job(active_job_path, profile_id, active_job)

        return {
            "ok": True,
            "hot_update": True,
            "requires_restart": False,
            "config_path": str(config_path),
            "fields_updated": {"dca_enabled": bool(dca_enabled)},
            "previous_values": {"dca_enabled": old_dca_enabled},
        }

    def _spawn_adapter_worker_from_payload(self, payload: dict[str, Any], record: SlotRuntimeRecord) -> int | None:
        spawn = getattr(self._process_manager, "spawn_sidecar_worker", None)
        if not callable(spawn):
            return None
        app_dir = Path(__file__).resolve().parents[1] / "app"
        broker_metadata = dict(payload.get("broker_metadata") or {})
        mode = "auto"
        if broker_metadata.get("adapter_mode"):
            mode = str(broker_metadata.get("adapter_mode") or "auto").strip().lower()
        if str(broker_metadata.get("mock_execution_adapter") or "").strip().lower() in ("1", "true", "yes", "on"):
            mode = "mock"
        attach_existing_terminal = bool(payload.get("attach_existing_terminal") or payload.get("already_initialized"))
        target_session_id = str(payload.get("interactive_mt5_target_session_id") or "").strip()
        cmd = [
            sys.executable,
            "-m",
            "worker.slot_adapter_worker",
            record.slot_id,
            str(payload.get("account_id") or record.account_id or "").strip(),
            record.terminal_path,
            "--mode",
            mode,
        ]
        return spawn(
            record.slot_id,
            "slot_adapter_worker",
            cmd,
            cwd=str(app_dir),
            extra_env={
                "RUNNER_ACCOUNT_ID": str(payload.get("account_id") or record.account_id or "").strip(),
                "RUNNER_DEPLOYMENT_ID": str(payload.get("deployment_id") or record.deployment_id or "").strip(),
                "RUNNER_TRACE_ID": str(payload.get("trace_id") or "").strip(),
                "RUNNER_TERMINAL_PATH": record.terminal_path,
                "RUNNER_ATTACH_EXISTING_TERMINAL": "1" if attach_existing_terminal else "0",
                "RUNNER_REQUIRE_INTERACTIVE_MT5_SESSION": "1" if attach_existing_terminal else "0",
                "RUNNER_MT5_TARGET_SESSION_ID": target_session_id,
                **self._runtime_secret_env(payload),
            },
        )

    def _spawn_worker_from_payload(self, payload: dict[str, Any], record: SlotRuntimeRecord) -> int | None:
        runtime_language = str(payload.get("runtime_language") or RuntimeLanguage.PYTHON.value).strip().lower()
        profile_id = str(payload.get("profile_id") or record.account_id or "").strip() or record.account_id
        if runtime_language == RuntimeLanguage.CPP.value:
            entry = Path(str(payload.get("entrypoint") or "").strip())
            cmd = [str(entry)]
            config_path = str(payload.get("config_path") or "").strip()
            if config_path:
                cmd.append(config_path)
            return self._process_manager.spawn_external_worker(
                record.slot_id,
                profile_id,
                cmd,
                extra_env={
                    "RUNNER_SLOT_ID": record.slot_id,
                    "RUNNER_ACCOUNT_ID": str(payload.get("account_id") or record.account_id or "").strip(),
                    "RUNNER_DEPLOYMENT_ID": str(payload.get("deployment_id") or record.deployment_id or "").strip(),
                    "RUNNER_TRACE_ID": str(payload.get("trace_id") or "").strip(),
                    **self._runtime_owner_env(payload),
                    **self._runtime_secret_env(payload),
                },
            )
        return self._process_manager.spawn_worker(
            record.slot_id,
            profile_id,
            extra_env={**self._runtime_owner_env(payload), **self._runtime_secret_env(payload)},
        )

    def _mt5_slot_roots(self) -> list[Path]:
        roots: list[Path] = []
        base = str(self._env.mt5_instances_dir or "").strip()
        if base:
            try:
                roots.append(Path(base).resolve())
            except Exception:
                pass
        try:
            roots.append((Path(__file__).resolve().parents[2] / "engineer" / "slots").resolve())
        except Exception:
            pass
        deduped: list[Path] = []
        seen: set[str] = set()
        for root in roots:
            key = str(root).lower()
            if key in seen:
                continue
            seen.add(key)
            deduped.append(root)
        return deduped

    def _interactive_handoff_decision(self) -> tuple[bool, int | None]:
        if not bool(getattr(self._env, "interactive_mt5_handoff_enabled", True)):
            return False, None
        current_session_id = _current_process_session_id()
        target_session_id = _policy_target_session_id(self._mt5_slot_roots())
        if current_session_id is None or int(current_session_id) <= 0:
            return True, target_session_id
        if target_session_id is None:
            return False, None
        return (not _session_is_allowed(current_session_id, target_session_id), target_session_id)

    def interactive_handoff_decision(self) -> tuple[bool, int | None]:
        return self._interactive_handoff_decision()

    def _interactive_handoff_timeout_sec(self) -> float:
        try:
            return max(0.5, float(getattr(self._env, "start_bot_interactive_handoff_timeout_sec", 2.0) or 2.0))
        except Exception:
            return 2.0

    def _interactive_handoff_final_timeout_sec(self) -> float:
        try:
            configured = float(getattr(self._env, "start_bot_interactive_handoff_final_timeout_sec", 15.0) or 15.0)
            return max(self._interactive_handoff_timeout_sec(), configured)
        except Exception:
            return max(self._interactive_handoff_timeout_sec(), 15.0)

    def _interactive_request_expiry(self, *, request_type: str = "") -> float:
        return time.time() + self._interactive_handoff_final_timeout_sec()

    def _pending_handoff_result(
        self,
        *,
        record: SlotRuntimeRecord,
        path: Path,
        payload: dict[str, Any],
        request_type: str,
        profile_id: str,
        command_id: str,
        trace_id: str,
        reason: str,
        source: str,
        target_session_id: int | None,
    ) -> RuntimeLaunchResult:
        now = time.time()
        self._ensure_runtime_owner(payload, refresh=True)
        payload.pop("pid", None)
        payload.pop("adapter_pid", None)
        clean_slot_start = bool(payload.get("clean_slot_start"))
        attach_existing_terminal = bool(
            (payload.get("attach_existing_terminal") or payload.get("already_initialized"))
            and not clean_slot_start
        )
        payload.update(
            {
                "attach_existing_terminal": attach_existing_terminal,
                "already_initialized": attach_existing_terminal,
                "spawn_pending": True,
                "runtime_state": "interactive_mt5_pending" if attach_existing_terminal else "interactive_worker_pending_clean_slot",
                "interactive_mt5_requested_at": now,
                "interactive_mt5_target_session_id": target_session_id,
                "execution_bridge_owner": "pending",
                "updated_at": now,
            }
        )
        self._write_active_job(path, profile_id, payload)
        write_launch_request(
            self._env,
            record.slot_id,
            request_type=request_type,
            profile_id=profile_id,
            command_id=command_id,
            trace_id=trace_id,
            reason=reason,
            source=source,
            target_session_id=target_session_id,
            expires_at=self._interactive_request_expiry(request_type=request_type),
        )
        if self._log is not None:
            self._log.info(
                "[RUNTIME_LAUNCH] request=%s account_id=%s deployment_id=%s slot_id=%s queued interactive handoff target_session_id=%s",
                request_type,
                str(payload.get("account_id") or "").strip(),
                str(payload.get("deployment_id") or "").strip(),
                record.slot_id,
                target_session_id,
            )
        return RuntimeLaunchResult(
            slot_id=record.slot_id,
            worker_pid=None,
            adapter_pid=None,
            terminal_path=record.terminal_path,
            active_job_path=path,
            handoff_pending=True,
            attach_existing_terminal=attach_existing_terminal,
            target_session_id=target_session_id,
        )

    def queue_interactive_handoff(
        self,
        record: SlotRuntimeRecord,
        *,
        profile_id: str,
        payload: dict[str, Any],
        request_type: str,
        command_id: str = "",
        trace_id: str = "",
        reason: str = "",
        source: str = "",
        target_session_id: int | None,
    ) -> RuntimeLaunchResult:
        return self._pending_handoff_result(
            record=record,
            path=self._active_job_path(profile_id),
            payload=dict(payload),
            request_type=request_type,
            profile_id=profile_id,
            command_id=command_id,
            trace_id=trace_id,
            reason=reason,
            source=source,
            target_session_id=target_session_id,
        )

    def _spawn_runtime_from_payload(
        self,
        *,
        payload: dict[str, Any],
        record: SlotRuntimeRecord,
        path: Path,
        attached_terminal: bool,
    ) -> RuntimeLaunchResult:
        self._ensure_runtime_owner(payload)
        profile_id = str(payload.get("profile_id") or record.account_id or "").strip() or record.account_id
        self._write_active_job(path, profile_id, payload)
        worker_pid = self._spawn_worker_from_payload(payload, record)
        if not worker_pid:
            payload["spawn_pending"] = False
            payload["runtime_state"] = (
                "fatal_spawn_worker_failed_attached_terminal"
                if attached_terminal
                else "fatal_spawn_worker_failed"
            )
            self._write_active_job(path, profile_id, payload)
            raise RuntimeError(
                "spawn_worker_failed_attached_terminal" if attached_terminal else "spawn_worker_failed"
            )

        payload["pid"] = worker_pid
        payload["spawn_pending"] = False
        payload["runtime_state"] = "bootstrapping_attached_terminal" if attached_terminal else "bootstrapping"
        payload["attach_existing_terminal"] = bool(attached_terminal)
        payload["already_initialized"] = bool(attached_terminal)
        payload["updated_at"] = time.time()
        worker_owns_mt5 = bool(getattr(self._env, "slot_worker_owns_mt5", True))
        sidecar_enabled = bool(getattr(self._env, "slot_adapter_sidecar_enabled", False))
        payload["worker_owns_mt5"] = worker_owns_mt5
        adapter_pid = None
        if sidecar_enabled and not attached_terminal and not worker_owns_mt5:
            adapter_pid = self._spawn_adapter_worker_from_payload(payload, record)
        if adapter_pid:
            payload["adapter_pid"] = adapter_pid
            payload["execution_bridge_owner"] = "slot_adapter_worker"
        else:
            payload.pop("adapter_pid", None)
            payload["execution_bridge_owner"] = "worker_inline" if worker_owns_mt5 or attached_terminal else "none"
        self._write_active_job(path, profile_id, payload)
        if self._log is not None:
            self._log.info(
                "[RUNTIME_LAUNCH] command=start_bot account_id=%s deployment_id=%s slot_id=%s pid=%s adapter_pid=%s attached_terminal=%s runtime=%s",
                str(payload.get("account_id") or record.account_id or "").strip(),
                str(payload.get("deployment_id") or record.deployment_id or "").strip(),
                record.slot_id,
                worker_pid,
                adapter_pid,
                bool(attached_terminal),
                str(payload.get("runtime_language") or RuntimeLanguage.PYTHON.value).strip().lower(),
            )
        return RuntimeLaunchResult(
            slot_id=record.slot_id,
            worker_pid=worker_pid,
            adapter_pid=adapter_pid,
            terminal_path=record.terminal_path,
            active_job_path=path,
            handoff_pending=False,
            attach_existing_terminal=bool(attached_terminal),
        )

    def _prepared_ready_timeout(self) -> float:
        try:
            return max(0.5, float(getattr(self._env, "start_bot_prepared_ready_timeout_sec", 0.0) or 0.0))
        except Exception:
            return 0.0

    def _attached_ready_timeout(self) -> float:
        try:
            return max(0.5, float(getattr(self._env, "start_bot_attached_ready_timeout_sec", 0.0) or 0.0))
        except Exception:
            return 0.0

    def _try_start_from_prepared_worker(
        self,
        *,
        command: RunnerCommand,
        record: SlotRuntimeRecord,
        payload: dict[str, Any],
    ) -> RuntimeLaunchResult | None:
        active_path = self._active_job_path(command.account_id)
        active = self._read_json(active_path)
        if not active:
            return None
        runtime_state = str(active.get("runtime_state") or "").strip().lower()
        if runtime_state != "prepared_waiting":
            active_cmd_type = str(active.get("cmd_type") or "").strip().lower()
            requested_cmd_type = str(active.get("requested_cmd_type") or "").strip().lower()
            stopped_states = {"stopped", "stopping", "detaching", "detaching_prepared"}
            prepared_owner_alive = (
                active_cmd_type == "prepare_account"
                and requested_cmd_type in {"prepare_account", "reserve_or_login_slot"}
                and runtime_state not in stopped_states
                and not runtime_state.startswith("fatal_")
            )
            if not prepared_owner_alive:
                if self._log is not None:
                    self._log.info(
                        "[RUNTIME_LAUNCH] prepared_worker_skip account_id=%s deployment_id=%s slot_id=%s state=%s cmd_type=%s requested_cmd_type=%s",
                        command.account_id,
                        command.deployment_id,
                        record.slot_id,
                        runtime_state,
                        active_cmd_type,
                        requested_cmd_type,
                    )
                return None
        try:
            worker_pid = int(active.get("pid") or 0)
        except Exception:
            worker_pid = 0
        if not self._process_running(worker_pid):
            return None
        active_slot_id = str(active.get("slot_id") or "").strip()
        if active_slot_id and active_slot_id != record.slot_id:
            return None
        try:
            expires_at = float(active.get("prepared_expires_at") or 0.0)
        except Exception:
            expires_at = 0.0
        if expires_at > 0.0 and expires_at <= time.time():
            return None

        terminal_path = str(active.get("terminal_path") or record.terminal_path or "").strip()
        if not terminal_path:
            return None
        active_owner_token = str(active.get("runtime_owner_token") or payload.get("runtime_owner_token") or "").strip()
        active_generation = active.get("runtime_generation")
        if active_generation in (None, ""):
            active_generation = payload.get("runtime_generation")
        payload.update(
            {
                "attach_existing_terminal": True,
                "already_initialized": True,
                "runtime_attach": "prepared",
                "runtime_state": "prepared_start_requested",
                "pid": worker_pid,
                "spawn_pending": False,
                "terminal_path": terminal_path,
                "runtime_owner_token": active_owner_token,
                "runtime_generation": active_generation,
            }
        )
        self._write_json(self._pending_start_path(command.account_id), payload)
        active.update(
            {
                "runtime_state": "prepared_start_requested",
                "cmd_id": command.command_id,
                "cmd_type": "start_bot",
                "requested_cmd_type": "start_bot",
                "deployment_id": command.deployment_id,
                "strategy_id": str(payload.get("strategy_id") or payload.get("bot_code") or "").strip(),
                "updated_at": time.time(),
            }
        )
        self._write_json(active_path, active)
        if self._log is not None:
            self._log.info(
                "[RUNTIME_LAUNCH] command=start_bot account_id=%s deployment_id=%s slot_id=%s pid=%s source=prepared_worker",
                command.account_id,
                command.deployment_id,
                record.slot_id,
                worker_pid,
            )
        return RuntimeLaunchResult(
            slot_id=record.slot_id,
            worker_pid=worker_pid,
            adapter_pid=None,
            terminal_path=terminal_path,
            active_job_path=active_path,
            handoff_pending=False,
            attach_existing_terminal=True,
            ready_timeout_sec=self._prepared_ready_timeout() or 2.0,
        )

    def build_job_payload(
        self,
        command: RunnerCommand,
        record: SlotRuntimeRecord,
        *,
        attach_existing_terminal: bool = False,
    ) -> dict[str, Any]:
        bot = command.bot
        assert bot is not None
        self._validate_runtime_credentials_for_start(command)
        resource_policy = resolve_runner_resource_policy(record.runner_profile, self._env.max_slots)
        symbols = self._resolve_job_symbols(command)
        bot_code = str(getattr(bot, "bot_code", "") or bot.bot_name or "").strip()
        bot_name = str(bot.bot_name or bot_code).strip()
        bot_version = str(bot.bot_version or getattr(bot, "version", "") or "").strip()
        is_gsalgo_runtime = self._is_gsalgo_external_runtime(command)
        if not symbols and is_gsalgo_runtime:
            symbols = self._resolve_gsalgo_default_symbols(command)
        bot_identifier = (bot_code or bot_name).strip()
        if not symbols and bot_identifier in {"mt5_runner_canary", "mt5_canary_noop_bot"}:
            symbols = ["XAUUSD"]
        payload = {
            "cmd_id": command.command_id,
            "trace_id": command.trace_id,
            "cmd_type": "start_bot",
            "requested_cmd_type": "start_bot",
            "created_at": int(command.requested_at),
            "profile_id": command.profile_id,
            "account_id": command.account_id,
            "deployment_id": command.deployment_id,
            "node_id": self._env.node_id,
            "runner_id": command.runner_id or self._env.node_id,
            "slot_id": record.slot_id,
            "terminal_path": record.terminal_path,
            "account_login": command.login,
            "account_server": command.server,
            "login": command.login,
            "server": command.server,
            "password_present": True,
            "account_password_present": True,
            "symbol": symbols[0] if symbols else "",
            "symbols": symbols,
            "strategy_id": bot_code or bot_name,
            "bot_id": str(getattr(bot, "bot_id", "") or bot_code or bot_name).strip(),
            "bot_code": bot_code or bot_name,
            "bot_name": bot_name,
            "bot_version": bot_version,
            "runtime_language": bot.runtime_language.value,
            "entrypoint": bot.entrypoint,
            "config_path": bot.config_path,
            "profile_class": bot.profile_class.value,
            "catalog_lane": getattr(bot, "catalog_lane", ""),
            "bot_type": bot.bot_type,
            "execution_owner": bot.execution_owner,
            "windows_role": bot.windows_role,
            "tradingview_webhook_owner": bot.tradingview_webhook_owner,
            "requires_executor_slot": bot.requires_executor_slot,
            "strategy_tags": bot.strategy_tags,
            "resource_hints": bot.resource_hints,
            "ea": getattr(bot, "ea", {}) or {},
            "platform_contract": getattr(bot, "platform_contract", {}) or {},
            "package_dir": getattr(bot, "package_dir", ""),
            "catalog_root": getattr(bot, "catalog_root", ""),
            "catalog_root_path": getattr(bot, "catalog_root_path", ""),
            "manifest_source": getattr(bot, "manifest_source", ""),
            "runner_resource_policy": resource_policy.to_dict(),
            "risk_policy": command.risk_policy.model_dump(mode="json"),
            "payload": command.payload,
            "strategy_params": command.strategy_params,
            "broker_metadata": command.broker_metadata,
            "spawn_pending": True,
            "runtime_state": "queued_by_runner_manager",
            "worker_owns_mt5": bool(getattr(self._env, "slot_worker_owns_mt5", True)),
            "runtime_generation": record.metadata.get("runtime_generation") or 0,
        }
        self._ensure_runtime_owner(payload)
        if is_gsalgo_runtime:
            external_runtime = self._build_gsalgo_runtime_config(
                command,
                record,
                payload,
                symbols=symbols,
            )
            payload["strategy_id"] = "gsalgo_mt5_bot"
            payload["bot_code"] = "gsalgo_mt5_bot"
            payload["external_bot_runtime"] = external_runtime
            payload["external_runtime_owns_mt5"] = True
            payload["config_path"] = external_runtime["config_path"]
        try:
            payload["credential_ref"] = write_runtime_password_secret(
                self._env,
                profile_id=command.profile_id,
                password=command.account.password,
                command_id=command.command_id,
                trace_id=command.trace_id,
            )
        except Exception:
            # GsAlgo currently receives a temporary external config that still
            # contains the MT5 password by contract. If secret handoff fails
            # after that config is written, remove the config before bubbling
            # the launch failure up to Linux.
            self._cleanup_external_runtime_secrets(payload)
            raise
        if attach_existing_terminal:
            payload["attach_existing_terminal"] = True
            payload["already_initialized"] = True
        scrub_plaintext_password_fields(payload)
        return payload

    def launch_start(self, command: RunnerCommand, record: SlotRuntimeRecord) -> RuntimeLaunchResult:
        self._validate_runtime_credentials_for_start(command)
        self._validate_ipc_ready_for_launch(command, record)
        profile_id = command.profile_id
        command_payload = dict(command.payload or {})
        reuse_login_slot = str(
            command_payload.get("reuse_login_slot")
            or command_payload.get("runtime_login_already_verified")
            or ""
        ).strip().lower() in {"1", "true", "yes", "on"}
        clean_slot_start = bool(getattr(self._env, "kill_terminal_before_start", False)) and not reuse_login_slot
        self._clear_detach_artifacts(profile_id)
        if clean_slot_start:
            self._pre_start_clean_slot(command, record)
        path = self._active_job_path(profile_id)
        attach_existing_terminal = (not clean_slot_start) and self._slot_terminal_running(record.terminal_path)
        prepared_payload = self.build_job_payload(
            command,
            record,
            attach_existing_terminal=attach_existing_terminal,
        )
        if reuse_login_slot:
            prepared_launch = self._try_start_from_prepared_worker(
                command=command,
                record=record,
                payload=prepared_payload,
            )
            if prepared_launch is not None:
                return prepared_launch
            raise RuntimeError("login_slot_prepared_runtime_missing")
        if clean_slot_start:
            prepared_payload["clean_slot_start"] = True
            prepared_payload["force_spawn_terminal"] = True
            prepared_payload["force_cleanup_on_ipc_retry"] = True
            prepared_payload["attach_existing_terminal"] = False
            prepared_payload["already_initialized"] = False
        elif not attach_existing_terminal:
            prepared_payload["force_spawn_terminal"] = True
            prepared_payload["force_cleanup_on_ipc_retry"] = True
            prepared_payload["attach_existing_terminal"] = False
            prepared_payload["already_initialized"] = False
        else:
            prepared_launch = self._try_start_from_prepared_worker(
                command=command,
                record=record,
                payload=prepared_payload,
            )
            if prepared_launch is not None:
                return prepared_launch

        handoff_required, target_session_id = self._interactive_handoff_decision()
        if handoff_required:
            payload = prepared_payload
            return self.queue_interactive_handoff(
                record=record,
                profile_id=profile_id,
                payload=payload,
                request_type="start_bot",
                command_id=command.command_id,
                trace_id=command.trace_id,
                reason="cluster_start_bot",
                source="runtime_launcher.launch_start",
                target_session_id=target_session_id,
            )

        # Start fresh when no exact slot terminal is already running; otherwise attach.
        payload = prepared_payload
        self._write_json(path, payload)
        try:
            return self._spawn_runtime_from_payload(
                payload=payload,
                record=record,
                path=path,
                attached_terminal=attach_existing_terminal,
            )
        except Exception:
            cleanup_runtime_secret_ref(self._env, payload.get("credential_ref"))
            try:
                path.unlink(missing_ok=True)
            except Exception:
                pass
            raise

    def restart_from_active_job(
        self,
        record: SlotRuntimeRecord,
        *,
        attached_terminal: bool,
        payload_updates: dict[str, Any] | None = None,
    ) -> RuntimeLaunchResult:
        path = self._active_job_path(record.account_id)
        payload = self._read_json(path)
        if not payload:
            raise RuntimeError("interactive_handoff_missing_active_job")
        runtime_state = str(payload.get("runtime_state") or "").strip().lower()
        if runtime_state.startswith("fatal_"):
            raise RuntimeError(f"slot_bootstrap_failed:{runtime_state}")
        if payload_updates:
            payload.update(dict(payload_updates))
        self._ensure_runtime_owner(payload, refresh=True)
        payload["attach_existing_terminal"] = bool(attached_terminal)
        payload["already_initialized"] = bool(attached_terminal)
        return self._spawn_runtime_from_payload(
            payload=payload,
            record=record,
            path=path,
            attached_terminal=attached_terminal,
        )

    def _resume_from_interactive_worker_response(
        self,
        record: SlotRuntimeRecord,
        response: dict[str, Any],
    ) -> RuntimeLaunchResult | None:
        try:
            worker_pid = int(response.get("worker_pid") or 0)
        except Exception:
            worker_pid = 0
        if worker_pid <= 0:
            return None
        is_running = getattr(self._process_manager, "is_process_running", None)
        if callable(is_running) and not bool(is_running(worker_pid)):
            raise RuntimeError("interactive_start_worker_not_running")

        path = self._active_job_path(record.account_id)
        payload = self._read_json(path)
        if not payload:
            raise RuntimeError("interactive_handoff_missing_active_job")
        runtime_state = str(payload.get("runtime_state") or "").strip().lower()
        if runtime_state.startswith("fatal_"):
            raise RuntimeError(f"slot_bootstrap_failed:{runtime_state}")
        attach_existing_terminal = bool(
            (payload.get("attach_existing_terminal") or payload.get("already_initialized"))
            and not payload.get("force_spawn_terminal")
        )
        if runtime_state != "running":
            payload["runtime_state"] = "bootstrapping_attached_terminal" if attach_existing_terminal else "bootstrapping"
        payload["pid"] = worker_pid
        payload["spawn_pending"] = False
        payload["attach_existing_terminal"] = attach_existing_terminal
        payload["already_initialized"] = attach_existing_terminal
        payload["execution_bridge_owner"] = "worker_inline"
        payload["interactive_worker_spawned"] = True
        payload["interactive_worker_pid"] = worker_pid
        payload["interactive_worker_status"] = str(response.get("worker_status") or "").strip()
        if response.get("target_session_id") is not None:
            payload["interactive_mt5_target_session_id"] = response.get("target_session_id")
        self._write_json(path, payload)
        if self._log is not None:
            self._log.info(
                "[RUNTIME_LAUNCH] command=start_bot account_id=%s deployment_id=%s slot_id=%s pid=%s attached_terminal=%s source=interactive_worker",
                str(payload.get("account_id") or record.account_id or "").strip(),
                str(payload.get("deployment_id") or record.deployment_id or "").strip(),
                record.slot_id,
                worker_pid,
                attach_existing_terminal,
            )
        try:
            ready_timeout_sec = (
                self._attached_ready_timeout()
                if attach_existing_terminal
                else float(getattr(self._env, "mt5_boot_timeout_sec", 30.0) or 30.0)
            )
        except Exception:
            ready_timeout_sec = 30.0
        return RuntimeLaunchResult(
            slot_id=record.slot_id,
            worker_pid=worker_pid,
            adapter_pid=None,
            terminal_path=str(payload.get("terminal_path") or record.terminal_path or "").strip(),
            active_job_path=path,
            handoff_pending=False,
            attach_existing_terminal=attach_existing_terminal,
            target_session_id=response.get("target_session_id"),
            ready_timeout_sec=ready_timeout_sec,
        )

    def resume_interactive_start(self, record: SlotRuntimeRecord) -> RuntimeLaunchResult:
        response = load_launch_response(self._env, record.slot_id)
        from_response = self._resume_from_interactive_worker_response(record, response)
        if from_response is not None:
            return from_response
        raise RuntimeError("interactive_start_worker_missing")

    def _request_soft_stop(
        self,
        record: SlotRuntimeRecord,
        *,
        stop_command: RunnerCommand | None = None,
    ) -> dict[str, Any] | bool | None:
        if not bool(getattr(self._env, "stop_bot_use_soft_detach", True)):
            return None
        profile_id = str(record.account_id or "").strip()
        if not profile_id:
            return None
        worker_pid = int(record.worker_pid or 0)
        active = self._read_json(self._active_job_path(profile_id))
        if worker_pid <= 0:
            try:
                worker_pid = int(active.get("pid") or 0)
            except Exception:
                worker_pid = 0
        if not self._process_running(worker_pid):
            return None

        signal_path = self._detach_signal_path(profile_id)
        ack_path = self._detach_ack_path(profile_id)
        try:
            ack_path.unlink(missing_ok=True)
        except Exception:
            pass
        binding = record.binding.to_dict() if record.binding else {}
        if stop_command is not None:
            binding.update(
                {
                    "cmd_id": stop_command.command_id,
                    "command_id": stop_command.command_id,
                    "trace_id": stop_command.trace_id,
                    "command_type": stop_command.command_type.value,
                    "deployment_id": stop_command.deployment_id or binding.get("deployment_id"),
                    "account_id": stop_command.account_id or profile_id,
                }
            )
        payload = {
            **binding,
            "profile_id": profile_id,
            "account_id": profile_id,
            "slot_id": record.slot_id,
            "pid": worker_pid,
            "terminal_path": record.terminal_path or active.get("terminal_path") or "",
            "cmd_type": "stop_bot",
            "requested_cmd_type": "stop_bot",
            "keep_prepared_session": bool(getattr(self._env, "stop_bot_keep_prepared_session", False)),
            "kill_terminal_on_stop": bool(getattr(self._env, "kill_terminal_on_stop", False)),
            "kill_terminal_on_detach": bool(getattr(self._env, "kill_terminal_on_detach", False)),
            "strategy_join_timeout_sec": float(getattr(self._env, "stop_bot_strategy_join_timeout_sec", 1.0) or 1.0),
            "requested_at": time.time(),
        }
        self._write_json(signal_path, payload)
        timeout_sec = max(0.5, float(getattr(self._env, "stop_bot_soft_detach_timeout_sec", 2.0) or 2.0))
        deadline = time.time() + timeout_sec
        while time.time() < deadline:
            ack = self._read_json(ack_path)
            if ack:
                ok = bool(ack.get("ok"))
                if self._log is not None:
                    self._log.info(
                        "[RUNTIME_LAUNCH] soft_stop_ack account_id=%s slot_id=%s pid=%s ok=%s mode=%s reason=%s",
                        profile_id,
                        record.slot_id,
                        worker_pid,
                        ok,
                        str(ack.get("slot_release_mode") or ""),
                        str(ack.get("reason") or ""),
                    )
                return dict(ack) if ok else False
            time.sleep(0.1)
        if self._log is not None:
            self._log.warning(
                "[RUNTIME_LAUNCH] soft_stop_timeout account_id=%s slot_id=%s pid=%s timeout_sec=%s",
                profile_id,
                record.slot_id,
                worker_pid,
                timeout_sec,
            )
        return False

    def stop(
        self,
        record: SlotRuntimeRecord,
        *,
        keep_sticky: bool = True,
        stop_command: RunnerCommand | None = None,
    ) -> bool:
        soft_result = self._request_soft_stop(record, stop_command=stop_command)
        if isinstance(soft_result, dict):
            clear_launch_request(self._env, record.slot_id)
            clear_launch_response(self._env, record.slot_id)
            slot_mode = str(soft_result.get("slot_release_mode") or "").strip().lower()
            if slot_mode in {"terminal_only", "worker_stopped", "mt5_kept", "free", "terminal_killed"}:
                forget_profile = getattr(self._process_manager, "forget_profile", None)
                if callable(forget_profile) and record.account_id:
                    forget_profile(record.account_id)
                self.cleanup_slot(record)
                if slot_mode in {"free", "terminal_killed"}:
                    self._stop_slot_terminal_if_configured(record, stop_command=stop_command)
            return True
        if soft_result:
            clear_launch_request(self._env, record.slot_id)
            clear_launch_response(self._env, record.slot_id)
            return True
        if soft_result is False and not bool(getattr(self._env, "stop_bot_hard_kill_on_soft_timeout", True)):
            return False
        stopped = self._process_manager.stop_by_profile(
            record.account_id,
            slot_id_override=record.slot_id,
            pid_override=record.worker_pid,
            clear_sticky=not keep_sticky,
        )
        adapter_pid = int(record.metadata.get("adapter_pid") or 0)
        if adapter_pid:
            try:
                self._process_manager.stop_pid(adapter_pid)
            except Exception:
                pass
        self._stop_slot_terminal_if_configured(record, stop_command=stop_command)
        self.cleanup_slot(record)
        return stopped

    def _stop_slot_terminal_if_configured(
        self,
        record: SlotRuntimeRecord,
        *,
        force: bool = False,
        reason: str = "stop_bot",
        stop_command: RunnerCommand | None = None,
    ) -> None:
        reason = str(reason or "stop_bot").strip() or "stop_bot"
        if not force and not bool(getattr(self._env, "kill_terminal_on_stop", False)):
            return
        checker = getattr(self._env, "slot_is_always_on", None)
        if callable(checker) and not force:
            try:
                if bool(checker(record.slot_id)):
                    if self._log is not None:
                        self._log.info(
                            "[RUNTIME_LAUNCH] terminal_stop_skipped slot_id=%s reason=always_on",
                            record.slot_id,
                        )
                    return
            except Exception:
                pass
        terminal_path = str(record.terminal_path or "").strip()
        binding = record.binding
        command_id = str(
            getattr(stop_command, "command_id", "") or getattr(binding, "command_id", "") or ""
        ).strip()
        trace_id = str(getattr(stop_command, "trace_id", "") or getattr(binding, "trace_id", "") or "").strip()
        command_type = str(
            getattr(getattr(stop_command, "command_type", None), "value", "")
            or getattr(binding, "command_type", "")
            or "STOP_BOT"
        ).strip()
        base_event = {
            "trace_id": trace_id,
            "command_id": command_id,
            "account_id": record.account_id,
            "deployment_id": record.deployment_id,
            "runner_id": self._runner_id(),
            "slot_id": slot_contract_id(record.slot_id),
            "command_type": command_type,
            "state": "STOPPING",
        }
        started = time.time()
        self._publish_event(
            RunnerEvent(
                event_type=EventType.SLOT_TERMINAL_KILL_BEGIN,
                payload={"terminal_path": terminal_path, "reason": reason},
                **base_event,
            )
        )
        if self._log is not None:
            self._log.info(
                "[SLOT_TERMINAL_KILL_BEGIN] runner_id=%s slot_id=%s account_id=%s deployment_id=%s terminal_path=%s reason=%s",
                self._runner_id(),
                record.slot_id,
                record.account_id,
                record.deployment_id,
                terminal_path,
                reason,
            )
        killed_pids = kill_exact_terminal_path(terminal_path) if terminal_path else []
        remaining_pids = terminal_pids_for_path(terminal_path) if terminal_path else []
        duration_ms = int((time.time() - started) * 1000)
        terminal_gone = not bool(remaining_pids)
        done_event_type = EventType.SLOT_TERMINAL_KILL_DONE if not remaining_pids else EventType.SLOT_TERMINAL_KILL_FAILED
        self._publish_event(
            RunnerEvent(
                event_type=done_event_type,
                payload={
                    "terminal_path": terminal_path,
                    "killed_pids": killed_pids,
                    "remaining_pids": remaining_pids,
                    "terminal_gone": terminal_gone,
                    "duration_ms": duration_ms,
                    "reason": reason,
                },
                **base_event,
            )
        )
        if self._log is not None:
            level = self._log.info if not remaining_pids else self._log.error
            level(
                "[SLOT_TERMINAL_KILL_DONE] runner_id=%s slot_id=%s account_id=%s deployment_id=%s terminal_path=%s killed_pids=%s remaining_pids=%s duration_ms=%s reason=%s",
                self._runner_id(),
                record.slot_id,
                record.account_id,
                record.deployment_id,
                terminal_path,
                killed_pids,
                remaining_pids,
                duration_ms,
                reason,
            )
        if remaining_pids:
            if self._log is not None:
                self._log.error(
                    "[SLOT_TERMINAL_KILL_FAILED] runner_id=%s slot_id=%s account_id=%s deployment_id=%s terminal_path=%s remaining_pids=%s duration_ms=%s reason=%s",
                    self._runner_id(),
                    record.slot_id,
                    record.account_id,
                    record.deployment_id,
                    terminal_path,
                    remaining_pids,
                    duration_ms,
                    reason,
                )
            raise RuntimeError("slot_terminal_kill_failed")
        self._clear_slot_terminal_lock(record.slot_id, reason=reason)

    def cleanup_failed_start_slot(self, record: SlotRuntimeRecord, *, reason: str = "start_bot_failed") -> None:
        try:
            self._stop_slot_terminal_if_configured(record, force=True, reason=reason)
        finally:
            self.cleanup_slot(record, clear_runtime_snapshot=True)

    def cleanup_slot(self, record: SlotRuntimeRecord, *, clear_runtime_snapshot: bool = False) -> None:
        binding = record.binding
        self.cleanup_account_slot(
            account_id=record.account_id,
            slot_id=record.slot_id,
            deployment_id=record.deployment_id,
            bot_name=str(getattr(binding, "bot_name", "") or "") if binding else "",
            bot_version=str(getattr(binding, "bot_version", "") or "") if binding else "",
            clear_runtime_snapshot=clear_runtime_snapshot,
        )
