from __future__ import annotations

import json
import logging
import threading
import time
from dataclasses import dataclass
from typing import Any

try:
    import redis as redis_lib
except ImportError:
    redis_lib = None

from runner.app.runner_live_status import policy_target_session_id
from runner.app.shared.broker_routing import (
    broker_capabilities_payload,
    command_broker_key,
    command_server,
    runner_supports_command_broker,
)
from runner.app.shared.config import RunnerEnv
from runner.alerts.telegram import TelegramErrorNotifier
from runner.control_plane.client import LinuxBackendClient, hydrate_start_command, resolve_runner_command
from runner.control_plane.idempotency import FileBackedIdempotencyStore
from runner.models.slot_contract import slot_contract_id, slot_control_plane_state
from runner.models.slot_runtime import SlotState
from runner.schemas.commands import AccountCredentials, CommandType, RunnerCommand
from runner.schemas.events import EventType, RunnerEvent

log = logging.getLogger("runner.control_plane")

_QUEUE_STREAM_KEY_FIELD = "__runner_queue_stream_key__"
_QUEUE_STREAM_ID_FIELD = "__runner_queue_stream_id__"
_QUEUE_LIST_PROCESSING_KEY_FIELD = "__runner_queue_processing_key__"
_QUEUE_LIST_RAW_FIELD = "__runner_queue_raw__"
_EVENT_RETRY_QUICK_SCAN_LIMIT = 500
_EVENT_RETRY_FULL_SCAN_INTERVAL_SEC = 300.0
_EVENT_RETRY_FULL_SCAN_LIMIT = 5000
_EVENT_STORE_PRUNE_INTERVAL_SEC = 60.0
_EVENT_STORE_PUBLISHED_RETENTION_SEC = 3600.0
_EVENT_STORE_PUBLISHED_MAX_RECORDS = 2000
_EVENT_STORE_PRUNE_SCAN_LIMIT = 5000
_BACKEND_INACTIVE_DEPLOYMENT_STATES = frozenset({"stopped", "cancelled", "canceled", "failed"})
_BACKEND_RELEASED_BINDING_STATES = frozenset({"released", "stopped", "cancelled", "canceled", "failed"})
_IMMEDIATE_BACKEND_EVENT_TYPES = frozenset(
    {
        EventType.BOT_STARTED,
        EventType.BOT_STOPPED,
        EventType.BOT_STOP_REQUESTED,
        EventType.BOT_WORKER_STOPPED,
        EventType.COMMAND_REJECTED,
        EventType.ORDER_SENT,
        EventType.ORDER_FILLED,
        EventType.ORDER_REJECTED,
        EventType.POSITION_UPDATED,
        EventType.SLOT_BROKEN,
        EventType.SLOT_DEGRADED,
        EventType.SLOT_TERMINAL_KILL_BEGIN,
        EventType.SLOT_TERMINAL_KILL_DONE,
        EventType.SLOT_TERMINAL_KILL_FAILED,
        EventType.SLOT_IPC_READY,
    }
)
_BROKER_GUARDED_COMMAND_TYPES = frozenset({CommandType.START_BOT, CommandType.RESERVE_OR_LOGIN_SLOT})

globals()["_" + "policy_target_session_id"] = policy_target_session_id


def _is_non_retryable_backend_event_error(error: str) -> bool:
    return str(error or "").startswith(
        (
            "backend_http_400:",
            "backend_http_404:",
            "backend_http_409:",
            "backend_http_422:",
        )
    )


def _is_transient_backend_delivery_error(error: str) -> bool:
    return str(error or "").startswith(
        (
            "backend_unreachable:",
            "backend_http_500:",
            "backend_http_502:",
            "backend_http_503:",
            "backend_http_504:",
        )
    )


@dataclass(slots=True)
class DeliveryResult:
    status: str
    payload: dict[str, Any]


class BackendIntegratedEventPublisher:
    def __init__(
        self,
        env: RunnerEnv,
        backend_client: LinuxBackendClient,
        *,
        stream_publisher=None,
        event_store: FileBackedIdempotencyStore | None = None,
        alert_notifier: TelegramErrorNotifier | None = None,
    ) -> None:
        self._env = env
        self._backend_client = backend_client
        self._stream_publisher = stream_publisher
        self._event_store = event_store or FileBackedIdempotencyStore(env.storage_dir / "control_plane", "events")
        self._alert_notifier = alert_notifier or TelegramErrorNotifier(env)
        self._retry_interval_sec = max(1.0, float(getattr(env, "runner_event_retry_sec", 5.0) or 5.0))
        self._event_store_prune_interval_sec = max(
            10.0,
            float(getattr(env, "runner_event_store_prune_interval_sec", _EVENT_STORE_PRUNE_INTERVAL_SEC) or _EVENT_STORE_PRUNE_INTERVAL_SEC),
        )
        self._event_store_published_retention_sec = max(
            60.0,
            float(getattr(env, "runner_event_store_published_retention_sec", _EVENT_STORE_PUBLISHED_RETENTION_SEC) or _EVENT_STORE_PUBLISHED_RETENTION_SEC),
        )
        self._event_store_published_max_records = max(
            100,
            int(getattr(env, "runner_event_store_published_max_records", _EVENT_STORE_PUBLISHED_MAX_RECORDS) or _EVENT_STORE_PUBLISHED_MAX_RECORDS),
        )
        self._event_store_prune_scan_limit = max(
            100,
            int(getattr(env, "runner_event_store_prune_scan_limit", _EVENT_STORE_PRUNE_SCAN_LIMIT) or _EVENT_STORE_PRUNE_SCAN_LIMIT),
        )
        self._stop = threading.Event()
        self._retry_wake = threading.Event()
        self._retry_thread: threading.Thread | None = None
        self._last_full_retry_scan_at = time.time()
        self._last_event_store_prune_at = 0.0

    def _ensure_retry_thread(self) -> None:
        if not bool(self._backend_client.enabled):
            return
        if self._retry_thread and self._retry_thread.is_alive():
            return
        self._stop.clear()
        self._retry_thread = threading.Thread(target=self._retry_loop, daemon=True, name="runner_backend_event_retry")
        self._retry_thread.start()

    def start(self) -> None:
        if not bool(self._backend_client.enabled):
            return
        self._ensure_retry_thread()
        self._maybe_prune_event_store(force=True)

    def stop(self) -> None:
        self._stop.set()
        self._retry_wake.set()
        if self._retry_thread is not None:
            self._retry_thread.join(timeout=5.0)
        self._retry_thread = None

    @staticmethod
    def _event_record_base(event: RunnerEvent) -> dict[str, Any]:
        return {
            "event_id": event.event_id,
            "event_type": event.event_type.value,
            "runner_id": event.runner_id,
            "command_id": event.command_id,
            "account_id": event.account_id,
            "deployment_id": event.deployment_id,
            "event": event.model_dump(mode="json"),
        }

    @staticmethod
    def _event_from_record(record: dict[str, Any]) -> RunnerEvent | None:
        payload = dict(record.get("event") or {})
        if not payload:
            return None
        try:
            return RunnerEvent.model_validate(payload)
        except Exception:
            return None

    def _publish_attempt(self, event: RunnerEvent, *, existing: dict[str, Any] | None = None) -> dict[str, Any]:
        record = dict(existing or {})
        record.update(self._event_record_base(event))
        stream_published = bool(record.get("stream_published"))
        backend_published = bool(record.get("backend_published"))
        last_error = ""

        if self._stream_publisher is not None and not stream_published:
            try:
                self._stream_publisher.publish(event)
                stream_published = True
            except Exception:
                log.warning(
                    "stream publish failed",
                    exc_info=True,
                    extra={"event_id": event.event_id, "event_type": str(event.event_type)},
                )

        if self._backend_client.enabled and not backend_published:
            try:
                self._backend_client.post_event(event)
                backend_published = True
            except Exception as exc:
                last_error = str(exc)
                log.warning(
                    "backend event post failed",
                    exc_info=True,
                    extra={"event_id": event.event_id, "event_type": str(event.event_type)},
                )

        attempts = int(record.get("attempts") or 0) + 1
        delivered = backend_published if self._backend_client.enabled else bool(stream_published)
        dropped_non_retryable = bool(not delivered and _is_non_retryable_backend_event_error(last_error))
        updated = {
            **record,
            "stream_published": stream_published,
            "backend_published": backend_published,
            "attempts": attempts,
            "published": bool(delivered or dropped_non_retryable),
            "updated_at": time.time(),
        }
        if delivered:
            updated["published_at"] = time.time()
            updated["next_retry_at"] = 0.0
            updated["last_error"] = ""
        elif dropped_non_retryable:
            updated["dropped_non_retryable"] = True
            updated["dropped_at"] = time.time()
            updated["next_retry_at"] = 0.0
            updated["last_error"] = last_error
            log.error(
                "backend event dropped after non-retryable response event_id=%s event_type=%s err=%s",
                event.event_id,
                event.event_type.value,
                last_error,
            )
        else:
            updated["next_retry_at"] = time.time() + self._retry_interval_sec
            updated["last_error"] = last_error
        self._event_store.put(event.event_id, updated)
        try:
            if last_error:
                self._alert_notifier.notify_backend_delivery_failure(event, last_error)
            self._alert_notifier.notify_event(event)
        except Exception:
            log.debug("backend event notifier failed event_id=%s", event.event_id, exc_info=True)
        return updated

    def retry_pending_once(self) -> int:
        if not bool(self._backend_client.enabled):
            return 0
        self._maybe_prune_event_store()
        now = time.time()
        full_scan = now - self._last_full_retry_scan_at >= _EVENT_RETRY_FULL_SCAN_INTERVAL_SEC
        if full_scan:
            self._last_full_retry_scan_at = now
        retried = 0
        for event_id, record in self._event_store.iter_records(
            newest_first=not full_scan,
            limit=_EVENT_RETRY_FULL_SCAN_LIMIT if full_scan else _EVENT_RETRY_QUICK_SCAN_LIMIT,
        ):
            if bool(record.get("published")):
                continue
            next_retry_at = float(record.get("next_retry_at") or 0.0)
            if next_retry_at > now:
                continue
            event = self._event_from_record(record)
            if event is None:
                continue
            self._publish_attempt(event, existing=record)
            retried += 1
        return retried

    def _maybe_prune_event_store(self, *, force: bool = False) -> None:
        now = time.time()
        if not force and now - self._last_event_store_prune_at < self._event_store_prune_interval_sec:
            return
        self._last_event_store_prune_at = now
        try:
            deleted = self._event_store.prune(
                max_age_sec=self._event_store_published_retention_sec,
                max_records=self._event_store_published_max_records,
                published_only=True,
                now=now,
                scan_limit=self._event_store_prune_scan_limit,
            )
            if deleted:
                log.info(
                    "control_plane_event_store_pruned deleted=%s published_retention_sec=%s published_max_records=%s",
                    deleted,
                    self._event_store_published_retention_sec,
                    self._event_store_published_max_records,
                )
        except Exception as exc:
            log.debug("control_plane_event_store_prune_failed err=%s", exc, exc_info=True)

    def _publish_immediate_async(self, event: RunnerEvent, existing: dict[str, Any]) -> None:
        thread = threading.Thread(
            target=self._publish_attempt,
            kwargs={"event": event, "existing": existing},
            daemon=True,
            name=f"runner_backend_event_{event.event_type.value.lower()}",
        )
        thread.start()

    def _retry_loop(self) -> None:
        while not self._stop.is_set():
            self._retry_wake.clear()
            try:
                self.retry_pending_once()
            except Exception as exc:
                log.warning("backend event retry failed err=%s", exc)
            if self._stop.wait(0):
                break
            self._retry_wake.wait(self._retry_interval_sec)

    def publish(self, event: RunnerEvent) -> None:
        record = self._event_store.get(event.event_id)
        if record and bool(record.get("published")):
            return
        self._publish_attempt(event, existing=record)

    def publish_async(self, event: RunnerEvent) -> None:
        """Persist an event for retry delivery without blocking the caller on backend HTTP."""
        self._ensure_retry_thread()
        record = self._event_store.get(event.event_id)
        if record and bool(record.get("published")):
            return
        if not bool(self._backend_client.enabled):
            self.publish(event)
            return
        updated = {
            **dict(record or {}),
            **self._event_record_base(event),
            "stream_published": bool((record or {}).get("stream_published")),
            "backend_published": bool((record or {}).get("backend_published")),
            "attempts": int((record or {}).get("attempts") or 0),
            "published": False,
            "next_retry_at": 0.0,
            "last_error": str((record or {}).get("last_error") or ""),
            "updated_at": time.time(),
        }
        self._event_store.put(event.event_id, updated)
        if event.event_type in _IMMEDIATE_BACKEND_EVENT_TYPES:
            self._publish_immediate_async(event, updated)
            return
        self._retry_wake.set()


class RunnerControlPlaneService:
    def __init__(
        self,
        env: RunnerEnv,
        manager,
        *,
        backend_client: LinuxBackendClient | None = None,
        publisher=None,
        command_store: FileBackedIdempotencyStore | None = None,
    ) -> None:
        self._env = env
        self._manager = manager
        self._backend_client = backend_client or LinuxBackendClient(env)
        self._publisher = publisher
        self._command_store = command_store or FileBackedIdempotencyStore(env.storage_dir / "control_plane", "commands")
        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []
        self._backend_reconcile_lock = threading.Lock()
        self._stream_offsets = {
            self._env.runner_command_queue_key: "$",
        }
        self._redis_lock = threading.Lock()
        self._redis = None
        self._redis = self._new_redis_client()

    @staticmethod
    def _consumer_failure_backoff_sec(consecutive_failures: int) -> float:
        failures = max(1, int(consecutive_failures or 1))
        return min(15.0, 0.5 * (2 ** (failures - 1)))

    def _new_redis_client(self):
        if redis_lib is None:
            return None
        try:
            return redis_lib.from_url(
                self._env.redis_url,
                decode_responses=True,
                socket_connect_timeout=2,
                socket_timeout=5,
                health_check_interval=30,
                retry_on_timeout=True,
            )
        except Exception as exc:
            log.warning("control plane redis client init failed err=%s", exc)
            return None

    def _reset_redis_client(self) -> None:
        with self._redis_lock:
            try:
                if self._redis is not None:
                    self._redis.close()
            except Exception:
                pass
            self._redis = self._new_redis_client()

    @staticmethod
    def _processing_queue_key(key: str) -> str:
        return key if str(key).endswith(":processing") else f"{key}:processing"

    def _recover_processing_queue(self, key: str) -> None:
        if self._redis is None:
            return
        processing_key = self._processing_queue_key(key)
        moved = 0
        while moved < 1000:
            raw = self._redis.rpoplpush(processing_key, key)
            if raw is None:
                break
            moved += 1
        if moved:
            log.warning("recovered redis inflight commands source=%s processing=%s moved=%s", key, processing_key, moved)

    def start(self) -> None:
        if self._redis is None:
            log.info("control plane queue consumers disabled: redis unavailable")
            return
        if self._threads:
            return
        self._release_backend_stopped_deployments("startup")
        worker_count = max(1, int(self._env.control_plane_consumer_count))
        self._recover_processing_queue(self._env.runner_command_queue_key)
        self._threads = [
            threading.Thread(target=self._command_loop, daemon=True, name=f"runner_backend_command_{idx:02d}")
            for idx in range(1, worker_count + 1)
        ]
        for thread in self._threads:
            thread.start()
        log.info("control plane command transport=redis_queue consumers=%s", worker_count)

    def _backend_marks_deployment_inactive(self, deployment_id: str) -> bool:
        try:
            package = self._backend_client.fetch_deployment_package(deployment_id)
        except Exception as exc:
            log.warning("backend reconcile lookup failed deployment_id=%s err=%s", deployment_id, exc)
            return False
        data = package.get("data") if isinstance(package.get("data"), dict) else package
        deployment = dict(data.get("deployment") or {}) if isinstance(data, dict) else {}
        binding = dict(data.get("binding") or {}) if isinstance(data, dict) else {}
        states = {
            str(deployment.get(key) or "").strip().lower()
            for key in ("status", "state", "desired_state", "runtime_status")
        }
        binding_state = str(binding.get("binding_state") or binding.get("status") or "").strip().lower()
        return bool(states & _BACKEND_INACTIVE_DEPLOYMENT_STATES) or binding_state in _BACKEND_RELEASED_BINDING_STATES

    def _release_backend_stopped_deployments(self, trigger: str) -> int:
        if not self._backend_client.enabled:
            return 0
        if not self._backend_reconcile_lock.acquire(blocking=False):
            return 0
        released = 0
        try:
            records = self._manager.slot_manager.list_records()
            for record in records:
                binding = getattr(record, "binding", None)
                if not binding or record.state not in {SlotState.PREPARING, SlotState.ACTIVE, SlotState.RUNNING, SlotState.DEGRADED, SlotState.STOPPING}:
                    continue
                account_id = str(getattr(binding, "account_id", "") or getattr(record, "account_id", "") or "").strip()
                deployment_id = str(getattr(binding, "deployment_id", "") or getattr(record, "deployment_id", "") or "").strip()
                if not account_id or not deployment_id or not self._backend_marks_deployment_inactive(deployment_id):
                    continue
                command = RunnerCommand(
                    command_type=CommandType.STOP_BOT,
                    account=AccountCredentials(account_id=account_id),
                    deployment_id=deployment_id,
                    runner_id=self._env.node_id,
                    slot_id=slot_contract_id(record.slot_id),
                    trace_id=f"backend-reconcile-{deployment_id}",
                    command_id=f"backend-reconcile-stop-{deployment_id}",
                    payload={"reason": "backend_deployment_inactive", "trigger": trigger},
                )
                try:
                    self._manager.submit_and_wait(command, timeout_sec=min(30.0, float(self._env.command_execution_timeout_sec)))
                    released += 1
                    log.warning("released backend-inactive slot slot_id=%s account_id=%s deployment_id=%s trigger=%s", record.slot_id, account_id, deployment_id, trigger)
                except Exception as exc:
                    log.warning("backend-inactive slot release failed slot_id=%s account_id=%s deployment_id=%s err=%s", record.slot_id, account_id, deployment_id, exc)
            return released
        finally:
            self._backend_reconcile_lock.release()

    def stop(self) -> None:
        self._stop.set()
        for thread in self._threads:
            thread.join(timeout=5)
        self._threads = []
        if self._redis is not None:
            try:
                self._redis.close()
            except Exception:
                pass

    def _pop_queue_message(self, key: str, timeout_sec: int = 1) -> dict[str, Any] | None:
        if self._redis is None:
            return None
        try:
            key_type = str(self._redis.type(key) or "").strip().lower()
        except Exception:
            key_type = ""
        if key_type == "stream":
            items = self._redis.xread(
                {key: self._stream_offsets.get(key, "$")},
                count=1,
                block=max(1, int(timeout_sec)) * 1000,
            )
            if not items:
                return None
            _, entries = items[0]
            if not entries:
                return None
            message_id, fields = entries[0]
            self._stream_offsets[key] = str(message_id or "$")
            raw = fields.get("payload") or fields.get("data") or "{}"
            payload = json.loads(raw)
            if isinstance(payload, dict):
                payload[_QUEUE_STREAM_KEY_FIELD] = str(key)
                payload[_QUEUE_STREAM_ID_FIELD] = str(message_id or "")
                return payload
            return {"payload": payload}
        processing_key = self._processing_queue_key(key)
        raw = self._redis.brpoplpush(key, processing_key, timeout=max(1, int(timeout_sec)))
        if raw is None:
            return None
        payload = json.loads(raw)
        if isinstance(payload, dict):
            payload[_QUEUE_LIST_PROCESSING_KEY_FIELD] = processing_key
            payload[_QUEUE_LIST_RAW_FIELD] = raw
            return payload
        return {"payload": payload}

    @staticmethod
    def _strip_queue_meta(raw: dict[str, Any]) -> dict[str, Any]:
        payload = dict(raw or {})
        payload.pop(_QUEUE_STREAM_KEY_FIELD, None)
        payload.pop(_QUEUE_STREAM_ID_FIELD, None)
        payload.pop(_QUEUE_LIST_PROCESSING_KEY_FIELD, None)
        payload.pop(_QUEUE_LIST_RAW_FIELD, None)
        return payload

    def _delete_queue_message(self, raw: dict[str, Any]) -> None:
        if self._redis is None:
            return
        processing_key = str((raw or {}).get(_QUEUE_LIST_PROCESSING_KEY_FIELD) or "").strip()
        list_raw = (raw or {}).get(_QUEUE_LIST_RAW_FIELD)
        if processing_key and isinstance(list_raw, str):
            try:
                self._redis.lrem(processing_key, 1, list_raw)
            except Exception as exc:
                log.debug("queue processing ack failed key=%s err=%s", processing_key, exc)
            return
        key = str((raw or {}).get(_QUEUE_STREAM_KEY_FIELD) or "").strip()
        message_id = str((raw or {}).get(_QUEUE_STREAM_ID_FIELD) or "").strip()
        if not key or not message_id:
            return
        try:
            self._redis.xdel(key, message_id)
        except Exception as exc:
            log.debug("queue stream ack failed key=%s id=%s err=%s", key, message_id, exc)

    def _emit_failure(self, command: RunnerCommand | None, reason: str, *, command_type: str = "", payload: dict[str, Any] | None = None) -> None:
        if self._publisher is None:
            return
        publish = getattr(self._publisher, "publish_async", None)
        if not callable(publish):
            publish = self._publisher.publish
        if command is not None:
            publish(
                RunnerEvent(
                    event_type=EventType.COMMAND_REJECTED,
                    trace_id=command.trace_id,
                    command_id=command.command_id,
                    account_id=command.account_id,
                    deployment_id=command.deployment_id,
                    runner_id=self._env.node_id,
                    slot_id=command.slot_id,
                    command_type=command.command_type.value,
                    reason=reason,
                    payload=dict(payload or {}),
                )
            )
            return
        publish(
            RunnerEvent(
                event_type=EventType.RUNTIME_LOG,
                runner_id=self._env.node_id,
                command_type=command_type,
                reason=reason,
                message=reason,
                payload=dict(payload or {}),
            )
        )

    def _publish_command_trace(self, command: RunnerCommand) -> None:
        if self._redis is None or not bool(getattr(self._env, "publish_backend_stream_mirror", False)):
            return
        try:
            self._redis.xadd(
                self._env.execution_command_stream_key,
                {"payload": json.dumps(command.to_payload())},
                maxlen=100000,
            )
        except Exception as exc:
            log.debug("execution command stream publish failed command_id=%s err=%s", command.command_id, exc)

    def _resolve_command(self, raw: dict[str, Any]) -> RunnerCommand:
        try:
            return resolve_runner_command(raw)
        except Exception:
            command_id = str(raw.get("command_id") or raw.get("id") or "").strip()
            if not command_id:
                raise
            backend_payload = self._backend_client.fetch_command(command_id)
            return resolve_runner_command(raw, backend_payload)

    def _delivery_payload(self, command: RunnerCommand, *, result: Any = None, error: str = "", duplicate: bool = False) -> dict[str, Any]:
        payload = {
            "runner_id": self._env.node_id,
            "trace_id": command.trace_id,
            "account_id": command.account_id,
            "deployment_id": command.deployment_id,
            "duplicate": duplicate,
        }
        if command.slot_id:
            payload["slot_id"] = slot_contract_id(command.slot_id)
        if hasattr(result, "record") and getattr(result, "record", None) is not None:
            record = result.record
            payload["slot_id"] = slot_contract_id(record.slot_id)
            payload["state"] = slot_control_plane_state(record.state)
            payload["runner_state"] = record.state.value
        elif isinstance(result, dict):
            if result.get("slot_id"):
                payload["slot_id"] = slot_contract_id(result.get("slot_id"))
            if "accepted" in result:
                payload["accepted"] = bool(result.get("accepted"))
            for key, value in result.items():
                if key == "slot_id" or key in payload:
                    continue
                payload[key] = value
        if error:
            payload["reason"] = error
            payload["error"] = error
            payload["error_text"] = error
        return payload

    def _hydrate_account_credentials_for_guard(self, command: RunnerCommand) -> RunnerCommand:
        if command.command_type != CommandType.RESERVE_OR_LOGIN_SLOT:
            return command
        if command.account.broker or command.account.server:
            return command
        if not self._backend_client.enabled or not command.account_id:
            return command
        bundle = self._backend_client.fetch_account_bundle(command.account_id, timeout_sec=5.0)
        data = bundle.get("data") if isinstance(bundle.get("data"), dict) else bundle
        account = dict(data.get("account") or {}) if isinstance(data, dict) else {}
        login = str(account.get("login") or data.get("login") or command.login or "").strip()
        password = str(account.get("password") or data.get("password") or command.account.password or "").strip()
        server = str(account.get("server") or data.get("server") or command.server or "").strip()
        broker = str(account.get("broker") or data.get("broker") or command.account.broker or "").strip()
        if not (login or password or server or broker):
            return command
        return command.model_copy(
            update={
                "account": AccountCredentials(
                    account_id=command.account_id,
                    login=login,
                    password=password,
                    server=server,
                    broker=broker,
                )
            }
        )

    def _prepare_command_for_broker_guard(self, command: RunnerCommand) -> RunnerCommand:
        if command.command_type == CommandType.START_BOT:
            package_payload = self._backend_client.fetch_deployment_package(command.deployment_id)
            return hydrate_start_command(command, package_payload)
        if command.command_type == CommandType.RESERVE_OR_LOGIN_SLOT:
            return self._hydrate_account_credentials_for_guard(command)
        return command

    def _broker_reject_payload(self, command: RunnerCommand) -> dict[str, Any]:
        return {
            "reason": "broker_not_supported_on_runner",
            "command_type": command.command_type.value,
            "command_broker": command_broker_key(command),
            "command_server": command_server(command),
            **broker_capabilities_payload(self._env),
        }

    def _fail_command(
        self,
        command: RunnerCommand,
        reason: str,
        *,
        payload: dict[str, Any] | None = None,
    ) -> DeliveryResult:
        failed_payload = self._delivery_payload(command, error=reason)
        failed_payload.update(dict(payload or {}))
        self._command_store.put(command.command_id, {"status": "failed", "reason": reason, **failed_payload})
        self._post_command_delivery(command.command_id, "failed", failed_payload)
        self._emit_failure(command, reason, payload=failed_payload)
        return DeliveryResult("failed", failed_payload)

    def _replayed_delivery_payload(self, command: RunnerCommand, existing: dict[str, Any]) -> dict[str, Any]:
        payload = {
            key: value
            for key, value in dict(existing or {}).items()
            if key not in {"status"}
        }
        payload["runner_id"] = str(payload.get("runner_id") or self._env.node_id)
        payload["trace_id"] = str(payload.get("trace_id") or command.trace_id)
        payload["account_id"] = str(payload.get("account_id") or command.account_id)
        payload["deployment_id"] = str(payload.get("deployment_id") or command.deployment_id)
        payload["duplicate"] = True
        return payload

    def _post_command_delivery(self, command_id: str, status: str, payload: dict[str, Any]) -> bool:
        if not self._backend_client.enabled:
            return True
        try:
            self._backend_client.post_command_delivery(command_id, status, payload=payload)
            return True
        except Exception as exc:
            err = str(exc)
            if _is_transient_backend_delivery_error(err):
                log.warning(
                    "command delivery transient backend failure; preserving local result command_id=%s status=%s err=%s",
                    command_id,
                    status,
                    err,
                )
                return False
            raise

    def handle_command_message(self, raw: dict[str, Any]) -> DeliveryResult:
        command = self._resolve_command(raw)
        if command.runner_id and command.runner_id != self._env.node_id:
            return DeliveryResult("ignored", {"runner_id": self._env.node_id, "reason": "runner_id_mismatch"})
        if command.command_type == CommandType.START_BOT:
            self._release_backend_stopped_deployments("before_start")

        existing = self._command_store.get(command.command_id)
        if existing and str(existing.get("status") or "") in {"acknowledged", "failed"}:
            final_status = str(existing.get("status") or "")
            payload = self._replayed_delivery_payload(command, existing)
            self._post_command_delivery(command.command_id, final_status, payload)
            return DeliveryResult(final_status, payload)
        if existing and str(existing.get("status") or "") == "dispatched":
            updated_at = float(existing.get("updated_at") or 0.0)
            fresh_for = max(10.0, float(getattr(self._env, "command_execution_timeout_sec", 180.0) or 180.0))
            if updated_at > 0.0 and time.time() - updated_at < fresh_for:
                payload = self._replayed_delivery_payload(command, existing)
                self._post_command_delivery(command.command_id, "dispatched", payload)
                return DeliveryResult("dispatched", payload)

        try:
            command = self._prepare_command_for_broker_guard(command)
        except Exception as exc:
            reason = str(exc)
            failed_payload = self._delivery_payload(command, error=reason)
            self._command_store.put(command.command_id, {"status": "failed", "reason": reason, **failed_payload})
            self._post_command_delivery(command.command_id, "failed", failed_payload)
            self._emit_failure(command, reason, payload=failed_payload)
            return DeliveryResult("failed", failed_payload)

        if command.command_type in _BROKER_GUARDED_COMMAND_TYPES and not runner_supports_command_broker(command, self._env):
            reason = "broker_not_supported_on_runner"
            log.warning(
                "command rejected broker_not_supported_on_runner command_id=%s command_type=%s command_broker=%s command_server=%s runner_pool=%s supported_brokers=%s supported_mt5_servers=%s",
                command.command_id,
                command.command_type.value,
                command_broker_key(command),
                command_server(command),
                getattr(self._env, "runner_pool", ""),
                getattr(self._env, "supported_brokers", []),
                getattr(self._env, "supported_mt5_servers", []),
            )
            return self._fail_command(command, reason, payload=self._broker_reject_payload(command))

        self._publish_command_trace(command)
        dispatched_payload = self._delivery_payload(command)
        self._command_store.put(command.command_id, {"status": "dispatched", **dispatched_payload})
        try:
            self._post_command_delivery(command.command_id, "dispatched", dispatched_payload)
        except Exception as exc:
            reason = str(exc)
            failed_payload = self._delivery_payload(command, error=reason)
            self._command_store.put(command.command_id, {"status": "failed", "reason": reason, **failed_payload})
            self._emit_failure(command, reason, payload=failed_payload)
            return DeliveryResult("failed", failed_payload)

        try:
            result = self._manager.submit_and_wait(command, timeout_sec=self._env.command_execution_timeout_sec)
            acknowledged_payload = self._delivery_payload(command, result=result)
            self._command_store.put(command.command_id, {"status": "acknowledged", **acknowledged_payload})
            self._post_command_delivery(command.command_id, "acknowledged", acknowledged_payload)
            return DeliveryResult("acknowledged", acknowledged_payload)
        except Exception as exc:
            reason = str(exc)
            failed_payload = self._delivery_payload(command, error=reason)
            self._command_store.put(command.command_id, {"status": "failed", "reason": reason, **failed_payload})
            self._post_command_delivery(command.command_id, "failed", failed_payload)
            self._emit_failure(command, reason, payload=failed_payload)
            return DeliveryResult("failed", failed_payload)

    def _command_loop(self) -> None:
        consecutive_failures = 0
        while not self._stop.is_set():
            payload = None
            try:
                payload = self._pop_queue_message(self._env.runner_command_queue_key, timeout_sec=1)
                if payload is None:
                    consecutive_failures = 0
                    continue
                self.handle_command_message(payload)
                self._delete_queue_message(payload)
                consecutive_failures = 0
            except Exception as exc:
                consecutive_failures += 1
                log.warning("command consumer failed err=%s", exc)
                self._reset_redis_client()
                if isinstance(payload, dict):
                    clean_payload = self._strip_queue_meta(payload)
                    command_id = str(payload.get("command_id") or payload.get("id") or "").strip()
                    if command_id and self._backend_client.enabled:
                        try:
                            self._backend_client.post_command_delivery(
                                command_id,
                                "failed",
                                payload={
                                    "runner_id": self._env.node_id,
                                    "error_text": str(exc),
                                    "trace_id": str(payload.get("trace_id") or ""),
                                    "account_id": str(payload.get("account_id") or payload.get("account", {}).get("account_id") or ""),
                                    "deployment_id": str(payload.get("deployment_id") or ""),
                                },
                            )
                        except Exception:
                            pass
                    self._emit_failure(
                        None,
                        str(exc),
                        command_type=str(payload.get("command_type") or ""),
                        payload=clean_payload,
                    )
                if self._stop.wait(self._consumer_failure_backoff_sec(consecutive_failures)):
                    break
