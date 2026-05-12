from __future__ import annotations

from collections import defaultdict, deque
import json
import logging
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

try:
    import redis as redis_lib
except ImportError:
    redis_lib = None

from runner.app.interactive_verification_handoff import (
    clear_verification_request,
    clear_verification_response,
    load_verification_response,
    write_verification_request,
)
from runner.app.runner_live_status import policy_target_session_id
from runner.app.shared.config import RunnerEnv
from runner.alerts.telegram import TelegramErrorNotifier
from runner.control_plane.client import LinuxBackendClient, hydrate_start_command, resolve_runner_command
from runner.control_plane.idempotency import FileBackedIdempotencyStore
from runner.control_plane.verification import AccountVerifier
from runner.models.slot_contract import slot_contract_id, slot_control_plane_state, slot_storage_id
from runner.models.slot_runtime import SlotFailureCategory, SlotState
from runner.schemas.commands import CommandType, RunnerCommand
from runner.schemas.events import EventType, RunnerEvent

log = logging.getLogger("runner.control_plane")

_IN_FLIGHT_VERIFICATION_STATUSES = frozenset({"queued", "received", "slot_locked", "bundle_fetched", "running"})
_QUEUE_STREAM_KEY_FIELD = "__runner_queue_stream_key__"
_QUEUE_STREAM_ID_FIELD = "__runner_queue_stream_id__"
_QUEUE_LIST_PROCESSING_KEY_FIELD = "__runner_queue_processing_key__"
_QUEUE_LIST_RAW_FIELD = "__runner_queue_raw__"
_EVENT_RETRY_QUICK_SCAN_LIMIT = 500
_EVENT_RETRY_FULL_SCAN_INTERVAL_SEC = 300.0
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

globals()["_" + "policy_target_session_id"] = policy_target_session_id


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
        self._stop = threading.Event()
        self._retry_wake = threading.Event()
        self._retry_thread: threading.Thread | None = None
        self._last_full_retry_scan_at = time.time()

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
        published = backend_published if self._backend_client.enabled else bool(stream_published)
        updated = {
            **record,
            "stream_published": stream_published,
            "backend_published": backend_published,
            "attempts": attempts,
            "published": published,
            "updated_at": time.time(),
        }
        if published:
            updated["published_at"] = time.time()
            updated["next_retry_at"] = 0.0
            updated["last_error"] = ""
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
        now = time.time()
        full_scan = now - self._last_full_retry_scan_at >= _EVENT_RETRY_FULL_SCAN_INTERVAL_SEC
        if full_scan:
            self._last_full_retry_scan_at = now
        retried = 0
        for event_id, record in self._event_store.iter_records(
            newest_first=not full_scan,
            limit=None if full_scan else _EVENT_RETRY_QUICK_SCAN_LIMIT,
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
        verifier: AccountVerifier | None = None,
        publisher=None,
        command_store: FileBackedIdempotencyStore | None = None,
        verification_store: FileBackedIdempotencyStore | None = None,
    ) -> None:
        self._env = env
        self._manager = manager
        self._backend_client = backend_client or LinuxBackendClient(env)
        self._publisher = publisher
        self._verifier = verifier or AccountVerifier(
            env,
            execution_adapter=getattr(manager, "execution_adapter", None),
            slot_manager=getattr(manager, "slot_manager", None),
        )
        self._command_store = command_store or FileBackedIdempotencyStore(env.storage_dir / "control_plane", "commands")
        self._verification_store = verification_store or FileBackedIdempotencyStore(env.storage_dir / "control_plane", "verifications")
        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []
        self._verification_lock = threading.RLock()
        self._verification_slot_queues: dict[str, deque[dict[str, Any]]] = defaultdict(deque)
        self._verification_busy_slots: set[str] = set()
        self._verification_running_jobs: dict[str, str] = {}
        self._verification_cleanup_lock = threading.Lock()
        self._verification_cleanup_threads: list[threading.Thread] = []
        self._verification_log_lock = threading.Lock()
        self._verification_log_threads: list[threading.Thread] = []
        self._stream_offsets = {
            self._env.runner_command_queue_key: "$",
            self._env.runner_verification_queue_key: "$",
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
        worker_count = max(1, int(self._env.control_plane_consumer_count))
        self._recover_processing_queue(self._env.runner_command_queue_key)
        self._recover_processing_queue(self._env.runner_verification_queue_key)
        self._threads = [
            threading.Thread(target=self._command_loop, daemon=True, name=f"runner_backend_command_{idx:02d}")
            for idx in range(1, worker_count + 1)
        ]
        self._threads.append(
            threading.Thread(target=self._verification_loop, daemon=True, name="runner_backend_verification")
        )
        self._threads.append(
            threading.Thread(target=self._verification_dispatch_loop, daemon=True, name="runner_backend_verification_dispatch")
        )
        self._threads.append(
            threading.Thread(target=self._verification_callback_retry_loop, daemon=True, name="runner_backend_verification_retry")
        )
        for thread in self._threads:
            thread.start()
        self._restore_pending_verifications()
        log.info("control plane command transport=redis_queue consumers=%s", worker_count)

    def stop(self) -> None:
        self._stop.set()
        for thread in self._threads:
            thread.join(timeout=5)
        self._threads = []
        self._join_verification_cleanup_for_tests(timeout=5.0)
        self._join_verification_log_threads_for_tests(timeout=5.0)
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

    def _verification_job_id(self, raw: dict[str, Any]) -> str:
        return str(raw.get("job_id") or raw.get("verification_id") or "").strip()

    def _template_verification_enabled(self) -> bool:
        return bool(getattr(self._env, "verification_use_template", False))

    def _template_verification_slot_id(self) -> str:
        return str(getattr(self._env, "verification_template_slot_id", "template") or "template").strip()

    def _verification_slot_id(self, raw: dict[str, Any]) -> str:
        if self._template_verification_enabled():
            return self._template_verification_slot_id()
        slot_id = slot_contract_id(raw.get("slot_id") or "")
        if slot_id:
            return slot_id
        return ""

    def _verification_callback_slot_id(self, raw: dict[str, Any], result: dict[str, Any], *, fallback_slot_id: str) -> str:
        if self._template_verification_enabled() and str(fallback_slot_id or "").strip() == self._template_verification_slot_id():
            nested = raw.get("payload")
            if isinstance(nested, dict):
                for key in ("slot_id", "assigned_slot_id", "runtime_slot_id"):
                    candidate = slot_contract_id(nested.get(key) or "")
                    if candidate and candidate != self._template_verification_slot_id():
                        return candidate
            for key in ("runtime_slot_id", "assigned_slot_id"):
                candidate = slot_contract_id(raw.get(key) or "")
                if candidate and candidate != self._template_verification_slot_id():
                    return candidate
        return slot_contract_id(result.get("slot_id") or fallback_slot_id)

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
            log.debug("verification queue cleanup failed key=%s id=%s err=%s", key, message_id, exc)

    def _verification_status(self, job_id: str, **fields: Any) -> dict[str, Any]:
        payload = {k: v for k, v in fields.items() if v is not None}
        payload["updated_at"] = time.time()
        return self._verification_store.merge(job_id, payload)

    def _verification_callback_guard_sec(self) -> float:
        return max(35.0, float(self._env.verification_callback_retry_sec) * 2.0)

    def _verification_hard_cap_sec(self) -> float:
        return max(1.0, float(getattr(self._env, "verification_hard_cap_sec", 10.0) or 10.0))

    def _verification_deadline_at(self, job_id: str, *, fallback_start_at: float | None = None) -> float:
        record = self._verification_store.get(job_id) or {}
        try:
            existing = float(record.get("hard_deadline_at") or 0.0)
        except Exception:
            existing = 0.0
        if existing > 0.0:
            return existing
        start_at = 0.0
        for key in ("received_at", "dispatch_started_at", "updated_at"):
            try:
                start_at = float(record.get(key) or 0.0)
            except Exception:
                start_at = 0.0
            if start_at > 0.0:
                break
        if start_at <= 0.0:
            start_at = float(fallback_start_at or time.time())
        deadline_at = start_at + self._verification_hard_cap_sec()
        self._verification_status(
            job_id,
            hard_cap_sec=self._verification_hard_cap_sec(),
            hard_deadline_at=deadline_at,
        )
        return deadline_at

    def _verification_remaining_sec(self, job_id: str, *, reserve_sec: float = 0.0) -> float:
        return max(0.0, self._verification_deadline_at(job_id) - time.time() - max(0.0, float(reserve_sec)))

    def _raise_if_verification_deadline_expired(self, job_id: str, phase: str, *, reserve_sec: float = 0.0) -> None:
        remaining = self._verification_remaining_sec(job_id, reserve_sec=reserve_sec)
        if remaining <= 0.0:
            raise TimeoutError(f"verification_hard_timeout:{phase}")

    def _interactive_verification_handoff_required(self, slot_id: str = "") -> tuple[bool, int | None]:
        if not bool(getattr(self._env, "interactive_verification_handoff_enabled", False)):
            return False, None
        # Verification should stay owned by the interactive consumer whenever this
        # feature is enabled, even if node_control happens to share the same session.
        return True, policy_target_session_id([])

    def _verify_via_interactive_handoff(
        self,
        *,
        job_id: str,
        slot_id: str,
        account_id: str,
        trace_id: str,
        bundle: dict[str, Any],
        target_session_id: int | None,
        target_deadline_at: float,
    ) -> dict[str, Any]:
        if target_deadline_at <= time.time():
            raise TimeoutError("verification_hard_timeout:interactive_handoff")
        clear_verification_response(self._env, job_id)
        request = write_verification_request(
            self._env,
            job_id,
            slot_id=slot_id,
            account_id=account_id,
            trace_id=trace_id,
            bundle=bundle,
            source="control_plane.service",
            target_session_id=target_session_id,
            expires_at=target_deadline_at,
        )
        self._verification_status(
            job_id,
            interactive_request_created_at=float(request.get("requested_at") or time.time()),
        )
        deadline = time.monotonic() + max(0.1, target_deadline_at - time.time())
        while time.monotonic() < deadline:
            response = load_verification_response(self._env, job_id)
            if response:
                self._verification_status(
                    job_id,
                    verification_response_written_at=float(response.get("processed_at") or time.time()),
                )
                clear_verification_request(self._env, job_id)
                clear_verification_response(self._env, job_id)
                if not bool(response.get("accepted")):
                    error = str(response.get("error") or "interactive_verification_rejected").strip()
                    raise RuntimeError(error)
                result = dict(response.get("result") or {})
                if result:
                    return result
                raise RuntimeError("interactive_verification_missing_result")
            time.sleep(min(0.05, max(0.01, deadline - time.monotonic())))
        clear_verification_request(self._env, job_id)
        raise TimeoutError("interactive_verification_timeout")

    def _emit_verification_log(
        self,
        *,
        message: str,
        job_id: str,
        account_id: str,
        slot_id: str,
        trace_id: str = "",
        attempt: int = 0,
        reason: str = "",
        status: str = "",
        payload: dict[str, Any] | None = None,
    ) -> None:
        if self._publisher is None:
            return
        meta = dict(payload or {})
        meta.update(
            {
                "job_id": job_id,
                "account_id": account_id,
                "runner_id": self._env.node_id,
                "slot_id": slot_contract_id(slot_id),
                "attempt": int(attempt or 0),
            }
        )
        event = RunnerEvent(
            event_type=EventType.RUNTIME_LOG,
            runner_id=self._env.node_id,
            slot_id=slot_contract_id(slot_id),
            trace_id=trace_id,
            account_id=account_id,
            status=status,
            reason=reason,
            message=message,
            payload=meta,
        )

        def _publish() -> None:
            try:
                self._publisher.publish(event)
            except Exception as exc:
                log.debug("verification runtime log publish failed job_id=%s message=%s err=%s", job_id, message, exc)

        thread = threading.Thread(
            target=_publish,
            daemon=True,
            name=f"verification_log_{str(job_id or 'unknown')}_{str(message or 'event')[:32]}",
        )
        with self._verification_log_lock:
            self._verification_log_threads = [t for t in self._verification_log_threads if t.is_alive()]
            self._verification_log_threads.append(thread)
        thread.start()

    def _join_verification_log_threads_for_tests(self, timeout: float = 2.0) -> None:
        deadline = time.monotonic() + max(0.0, float(timeout))
        while True:
            with self._verification_log_lock:
                threads = list(self._verification_log_threads)
            if not threads:
                return
            for thread in threads:
                remaining = max(0.0, deadline - time.monotonic())
                thread.join(timeout=remaining)
            with self._verification_log_lock:
                self._verification_log_threads = [t for t in self._verification_log_threads if t.is_alive()]
                if not self._verification_log_threads:
                    return
            if time.monotonic() >= deadline:
                return

    def _restore_pending_verifications(self) -> None:
        for _, record in self._verification_store.iter_records():
            status = str(record.get("status") or "").strip().lower()
            if status in {"completed", "failed"}:
                continue
            if status in {"callback_pending", "completed_local"}:
                continue
            raw = dict(record.get("queue_payload") or {})
            if not raw:
                continue
            self._queue_verification_message(raw, restored=True)

    def _queue_verification_message(self, raw: dict[str, Any], *, restored: bool = False) -> dict[str, Any]:
        queue_ref = dict(raw or {})
        raw = self._strip_queue_meta(raw)
        account_id = str(raw.get("account_id") or "").strip()
        job_id = self._verification_job_id(raw)
        slot_id = self._verification_slot_id(raw)
        if not account_id or not job_id or not slot_id:
            raise RuntimeError("verification_payload_incomplete")
        trace_id = str(raw.get("trace_id") or "").strip()
        queue_payload = dict(raw)
        queue_payload["slot_id"] = slot_id
        record: dict[str, Any] = {}
        emit_queue_popped = False
        persisted_status = "queued"
        with self._verification_lock:
            existing = self._verification_store.get(job_id) or {}
            status = str(existing.get("status") or "").strip().lower()
            storage_slot_id = slot_storage_id(slot_id)
            queue = self._verification_slot_queues.get(storage_slot_id)
            already_queued = any(self._verification_job_id(item) == job_id for item in list(queue or ()))
            already_running = self._verification_running_jobs.get(storage_slot_id) == job_id
            if status in {"completed_local", "callback_pending", "completed"}:
                return existing
            if status in {"queued", "received", "bundle_fetched", "slot_locked", "running"} and not restored:
                return existing
            if already_queued or already_running:
                return existing
            persisted_status = status if restored and status in {"received", "slot_locked", "bundle_fetched", "running"} else "queued"
            received_at = float(existing.get("received_at") or time.time())
            record = self._verification_status(
                job_id,
                verification_job_id=int(job_id) if job_id.isdigit() else job_id,
                account_id=account_id,
                slot_id=slot_id,
                trace_id=trace_id,
                status=persisted_status,
                queue_payload=queue_payload,
                callback_attempts=int(existing.get("callback_attempts") or 0),
                verification_attempt=max(1, int(existing.get("verification_attempt") or 0)),
                received_at=received_at,
                hard_cap_sec=self._verification_hard_cap_sec(),
                hard_deadline_at=float(existing.get("hard_deadline_at") or (received_at + self._verification_hard_cap_sec())),
                restored=bool(restored),
                restored_at=time.time() if restored else float(existing.get("restored_at") or 0.0),
            )
            self._verification_slot_queues[storage_slot_id].append(queue_payload)
            self._delete_queue_message(queue_ref)
            emit_queue_popped = True
        if emit_queue_popped:
            self._emit_verification_log(
                message="verification_queue_popped",
                job_id=job_id,
                account_id=account_id,
                slot_id=slot_id,
                trace_id=trace_id,
                attempt=int(record.get("verification_attempt") or 0),
                status=persisted_status,
                payload={"restored": bool(restored)},
            )
        return record

    @staticmethod
    def _verification_age_sec(record: dict[str, Any], *, now: float) -> float:
        for key in ("started_at", "received_at", "updated_at", "restored_at"):
            try:
                value = float(record.get(key) or 0.0)
            except Exception:
                value = 0.0
            if value > 0:
                return max(0.0, now - value)
        return 0.0

    def _recover_verification_slot(
        self,
        *,
        slot_id: str,
        job_id: str = "",
        reason: str,
        error: str = "",
    ) -> bool:
        slot_manager = getattr(self._manager, "slot_manager", None)
        if slot_manager is None:
            return False
        recover = getattr(slot_manager, "recover_verification", None)
        if not callable(recover):
            return False
        record = recover(slot_id=slot_id, job_id=job_id, reason=reason, error=error)
        return record is not None

    def _recover_orphaned_verifications_once(self) -> int:
        slot_manager = getattr(self._manager, "slot_manager", None)
        if slot_manager is None or self._template_verification_enabled():
            return 0
        now = time.time()
        timeout_sec = float(self._env.verification_execution_timeout_sec)
        with self._verification_lock:
            busy_slots = set(self._verification_busy_slots)
        store_records = {
            str(key or ""): dict(record)
            for key, record in self._verification_store.iter_records()
        }
        recovered = 0

        for key, record in store_records.items():
            status = str(record.get("status") or "").strip().lower()
            if status not in _IN_FLIGHT_VERIFICATION_STATUSES:
                continue
            slot_id = self._verification_slot_id(record)
            if not slot_id:
                continue
            storage_slot_id = slot_storage_id(slot_id)
            if storage_slot_id in busy_slots:
                continue
            raw = dict(record.get("queue_payload") or {})
            restored = bool(record.get("restored"))
            age_sec = self._verification_age_sec(record, now=now)
            reason = ""
            if status == "queued":
                reason = "verification_queue_recovered"
            elif restored:
                reason = "verification_restored_after_restart"
            elif age_sec >= timeout_sec:
                reason = "verification_execution_timeout_recovered"
            if not reason:
                continue
            if not self._recover_verification_slot(slot_id=slot_id, job_id=key, reason=reason):
                continue
            recovered += 1
            if raw:
                self._verification_status(
                    key,
                    status="queued",
                    recovered=True,
                    recovered_at=now,
                    recovered_reason=reason,
                    received_at=now,
                    hard_cap_sec=self._verification_hard_cap_sec(),
                    hard_deadline_at=now + self._verification_hard_cap_sec(),
                )
                self._queue_verification_message(raw, restored=True)
            self._emit_verification_log(
                message="verification_slot_recovered",
                job_id=key,
                account_id=str(record.get("account_id") or "").strip(),
                slot_id=slot_id,
                trace_id=str(record.get("trace_id") or "").strip(),
                attempt=int(record.get("verification_attempt") or 0),
                status="queued" if raw else "recovered",
                reason=reason,
                payload={"restored": restored, "age_sec": age_sec},
            )

        list_records = getattr(slot_manager, "list_records", None)
        if not callable(list_records):
            return recovered
        for record in list_records():
            if record.state != SlotState.VERIFYING:
                continue
            storage_slot_id = slot_storage_id(record.slot_id)
            if storage_slot_id in busy_slots:
                continue
            job_id = str(record.metadata.get("verification_job_id") or "").strip()
            if job_id and job_id in store_records:
                continue
            if not self._recover_verification_slot(
                slot_id=slot_contract_id(record.slot_id),
                job_id=job_id,
                reason="verification_slot_orphaned",
            ):
                continue
            recovered += 1
            self._emit_verification_log(
                message="verification_slot_recovered",
                job_id=job_id,
                account_id=str(record.metadata.get("verification_account_id") or "").strip(),
                slot_id=slot_contract_id(record.slot_id),
                trace_id=str(record.metadata.get("verification_trace_id") or "").strip(),
                attempt=int(record.metadata.get("verification_attempt") or 0),
                status="recovered",
                reason="verification_slot_orphaned",
                payload={"restored": False, "age_sec": max(0.0, now - float(record.metadata.get("verification_started_at") or now))},
            )
        return recovered

    def _slot_can_dispatch_verification(self, slot_id: str, *, account_id: str = "") -> tuple[bool, str]:
        if self._template_verification_enabled() and slot_id == self._template_verification_slot_id():
            return True, "template_verification"
        slot_manager = getattr(self._manager, "slot_manager", None)
        if slot_manager is None:
            return True, "slot_manager_unavailable"
        try:
            return slot_manager.can_run_verification(slot_id, account_id=account_id)
        except TypeError:
            return slot_manager.can_run_verification(slot_id)
        except Exception as exc:
            return False, str(exc)

    def _dispatch_pending_verifications(self) -> int:
        launched = 0
        with self._verification_lock:
            slot_ids = [slot_id for slot_id, queue in self._verification_slot_queues.items() if queue]
        for storage_slot_id in slot_ids:
            with self._verification_lock:
                if storage_slot_id in self._verification_busy_slots:
                    continue
                queue = self._verification_slot_queues.get(storage_slot_id)
                if not queue:
                    continue
                payload = dict(queue[0])
                slot_id = self._verification_slot_id(payload)
                job_id = self._verification_job_id(payload)
            if job_id and self._verification_remaining_sec(job_id, reserve_sec=0.5) <= 0.0:
                self._fail_pending_verification_dispatch(
                    storage_slot_id=storage_slot_id,
                    payload=payload,
                    reason="verification_hard_timeout_before_dispatch",
                )
                continue
            allowed, reason = self._slot_can_dispatch_verification(
                slot_id,
                account_id=str(payload.get("account_id") or "").strip(),
            )
            if not allowed:
                if self._verification_dispatch_rejection_is_transient(reason):
                    continue
                # Linux records and validates the exact runner/slot assigned to a verification job.
                # A local redirect can verify MT5 successfully but then be rejected by callback slot mismatch.
                self._fail_pending_verification_dispatch(
                    storage_slot_id=storage_slot_id,
                    payload=payload,
                    reason=reason,
                )
                continue
            with self._verification_lock:
                queue = self._verification_slot_queues.get(storage_slot_id)
                if not queue:
                    continue
                payload = dict(queue.popleft())
                if not queue:
                    self._verification_slot_queues.pop(storage_slot_id, None)
                self._verification_busy_slots.add(storage_slot_id)
                self._verification_running_jobs[storage_slot_id] = self._verification_job_id(payload)
            dispatch_job_id = self._verification_job_id(payload)
            if dispatch_job_id:
                self._verification_status(dispatch_job_id, dispatch_started_at=time.time())
            threading.Thread(
                target=self._run_verification_job,
                args=(storage_slot_id, payload),
                daemon=True,
                name=f"runner_backend_verify_{storage_slot_id}",
            ).start()
            launched += 1
        return launched

    @staticmethod
    def _verification_dispatch_rejection_is_transient(reason: str) -> bool:
        normalized = str(reason or "").strip().lower()
        return normalized.startswith("slot_busy:")

    def _fail_pending_verification_dispatch(
        self,
        *,
        storage_slot_id: str,
        payload: dict[str, Any],
        reason: str,
    ) -> None:
        job_id = self._verification_job_id(payload)
        if not job_id:
            return
        slot_id = self._verification_slot_id(payload)
        account_id = str(payload.get("account_id") or "").strip()
        trace_id = str(payload.get("trace_id") or "").strip()
        response = {
            "job_id": int(job_id) if job_id.isdigit() else job_id,
            "account_id": int(account_id) if account_id.isdigit() else account_id,
            "trace_id": trace_id,
            "ok": False,
            "error_text": str(reason or "verification_dispatch_rejected"),
            "runner_id": self._env.node_id,
            "slot_id": slot_id,
            "payload": {
                "source": "windows-runner",
                "phase": "verification_dispatch_rejected",
                "reason": str(reason or "verification_dispatch_rejected"),
                "account_id": account_id,
                "trace_id": trace_id,
                "verified_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            },
            "completed": False,
        }
        response["payload"].update(
            self._verification_public_failure_metadata(
                ok=False,
                error_text=str(reason or "verification_dispatch_rejected"),
                payload=dict(response["payload"]),
                category=self._verification_failure_category(
                    ok=False,
                    error_text=str(reason or "verification_dispatch_rejected"),
                    payload=dict(response["payload"]),
                ),
            )
        )
        with self._verification_lock:
            queue = self._verification_slot_queues.get(storage_slot_id)
            if queue:
                head = dict(queue[0])
                if self._verification_job_id(head) == job_id:
                    queue.popleft()
                    if not queue:
                        self._verification_slot_queues.pop(storage_slot_id, None)
            self._verification_busy_slots.discard(storage_slot_id)
            self._verification_running_jobs.pop(storage_slot_id, None)
        self._verification_status(
            job_id,
            status="callback_pending" if self._backend_client.enabled else "failed",
            callback_pending=bool(self._backend_client.enabled),
            callback_error="",
            last_error=str(reason or "verification_dispatch_rejected"),
            response=dict(response),
            next_callback_retry_at=time.time() + float(self._env.verification_callback_retry_sec),
            dispatch_rejected_at=time.time(),
            dispatch_reject_reason=str(reason or "verification_dispatch_rejected"),
        )
        self._emit_verification_log(
            message="verification_dispatch_rejected",
            job_id=job_id,
            account_id=account_id,
            slot_id=slot_id,
            trace_id=trace_id,
            attempt=int((self._verification_store.get(job_id) or {}).get("verification_attempt") or 0),
            status="callback_pending" if self._backend_client.enabled else "failed",
            reason=reason,
        )
        if not self._backend_client.enabled:
            return
        try:
            self._post_verification_callback(response, job_id=job_id)
        except Exception as exc:
            self._verification_status(
                job_id,
                status="callback_pending",
                callback_pending=True,
                callback_error=str(exc),
                next_callback_retry_at=time.time() + float(self._env.verification_callback_retry_sec),
            )
            self._emit_verification_log(
                message="verification_callback_pending",
                job_id=job_id,
                account_id=account_id,
                slot_id=slot_id,
                trace_id=trace_id,
                status="callback_pending",
                reason=str(exc),
            )

    def _complete_verification_job(self, storage_slot_id: str) -> None:
        with self._verification_lock:
            self._verification_busy_slots.discard(storage_slot_id)
            self._verification_running_jobs.pop(storage_slot_id, None)

    def _post_verification_callback(self, response: dict[str, Any], *, job_id: str) -> dict[str, Any]:
        current_record = self._verification_store.get(job_id) or {}
        callback_attempts = int(current_record.get("callback_attempts") or 0) + 1
        callback_started_at = time.time()
        self._verification_status(job_id, callback_attempts=callback_attempts, callback_started_at=callback_started_at)
        callback_response = dict(response)
        callback_response["completed"] = True
        result = self._backend_client.post_account_verification_result(callback_response)
        response["completed"] = True
        callback_done_at = time.time()
        callback_http_ms = int((callback_done_at - callback_started_at) * 1000)
        payload_blob = dict(callback_response.get("payload") or {})
        last_error = str(callback_response.get("error_text") or payload_blob.get("error") or payload_blob.get("reason") or "").strip()
        self._verification_status(
            job_id,
            status="completed",
            completed=True,
            callback_pending=False,
            callback_error="",
            last_error=last_error,
            callback_attempts=callback_attempts,
            response=dict(callback_response),
            completed_at=callback_done_at,
            callback_done_at=callback_done_at,
            callback_http_ms=callback_http_ms,
        )
        self._emit_verification_log(
            message="verification_callback_done",
            job_id=job_id,
            account_id=str(current_record.get("account_id") or callback_response.get("account_id") or ""),
            slot_id=str(current_record.get("slot_id") or callback_response.get("slot_id") or ""),
            trace_id=str(current_record.get("trace_id") or callback_response.get("trace_id") or ""),
            attempt=int(current_record.get("verification_attempt") or 0),
            status="callback_done",
            payload={"callback_http_ms": callback_http_ms},
        )
        return result

    @staticmethod
    def _verification_is_credential_failure(error_text: str, payload: dict[str, Any]) -> bool:
        phase = str(payload.get("phase") or "").strip().lower()
        mt5_last_error = str(payload.get("mt5_last_error") or "").strip().lower()
        reason = str(error_text or payload.get("reason") or "").strip().lower()
        terminal_log_line = str(payload.get("terminal_log_line") or "").strip().lower()
        if "missing_mt5_credentials" in reason or "missing_mt5_credentials" in phase:
            return True
        login_failed = phase == "mt5_login_failed" or "login_returned_false" in reason
        user_input_failed = any(
            token in " ".join([reason, mt5_last_error, terminal_log_line])
            for token in (
                "authorization failed",
                "authorization_failed",
                "invalid account",
                "unknown account",
                "account_not_found",
                "account not found",
                "invalid server",
                "wrong password",
                "bad credentials",
            )
        )
        auth_failed = "-6" in mt5_last_error or user_input_failed or (
            "authorization on" in terminal_log_line and "failed" in terminal_log_line
        )
        return bool(login_failed and auth_failed)

    def _verification_failure_category(self, *, ok: bool, error_text: str, payload: dict[str, Any]) -> str:
        if ok:
            return ""
        if bool(payload.get("failure_inferred_from_silence")):
            return SlotFailureCategory.MT5.value
        if self._verification_is_credential_failure(error_text, payload):
            return SlotFailureCategory.CREDENTIAL.value
        lowered = " ".join(
            [
                str(error_text or ""),
                str(payload.get("phase") or ""),
                str(payload.get("mt5_last_error") or ""),
            ]
        ).lower()
        if (
            "verification_subprocess_timeout" in lowered
            or "interactive_verification_worker_timeout" in lowered
            or "template_verification_worker_timeout" in lowered
        ):
            return SlotFailureCategory.MT5.value
        if "verification_hard_timeout" in lowered or "interactive_verification_timeout" in lowered:
            return SlotFailureCategory.MT5.value
        if "terminal_log_verification_timeout" in lowered:
            return SlotFailureCategory.MT5.value
        if "terminal_initialize_failed" in lowered or "ipc" in lowered or "broker_connection_timeout" in lowered:
            return SlotFailureCategory.MT5.value
        if "account_info_none" in lowered or "account_info_failed" in lowered:
            return SlotFailureCategory.MT5.value
        if "verify_login_mismatch" in lowered or "verify_server_mismatch" in lowered:
            return SlotFailureCategory.MT5.value
        if "login_" in lowered and "authorization failed" not in lowered:
            return SlotFailureCategory.MT5.value
        return SlotFailureCategory.UNKNOWN.value

    @staticmethod
    def _verification_finish_reason(*, ok: bool, category: str, error_text: str = "", payload: dict[str, Any] | None = None) -> str:
        if ok:
            return "verification_succeeded"
        if str(category or "") == SlotFailureCategory.CREDENTIAL.value:
            return "verification_credential_failed"
        payload = dict(payload or {})
        lowered = " ".join([str(error_text or ""), str(payload.get("phase") or ""), str(payload.get("reason") or "")]).lower()
        if "verification_subprocess_timeout" in lowered:
            return "verification_subprocess_timeout"
        if "verification_terminal_silent" in lowered:
            return "verification_terminal_silent"
        if "verification_hard_timeout" in lowered:
            return "verification_hard_timeout"
        if "interactive_verification_worker_timeout" in lowered:
            return "interactive_verification_worker_timeout"
        if "template_verification_worker_timeout" in lowered:
            return "template_verification_worker_timeout"
        if "interactive_verification_timeout" in lowered:
            return "interactive_verification_timeout"
        if "terminal_log_verification_timeout" in lowered:
            return "terminal_log_verification_timeout"
        return "verification_failed"

    def _verification_public_failure_metadata(
        self,
        *,
        ok: bool,
        error_text: str,
        payload: dict[str, Any],
        category: str = "",
    ) -> dict[str, Any]:
        if ok:
            return {}

        text = " ".join(
            [
                str(error_text or ""),
                str(payload.get("reason") or ""),
                str(payload.get("error") or ""),
                str(payload.get("phase") or ""),
                str(payload.get("mt5_last_error") or ""),
            ]
        ).lower()
        if "invalid server" in text:
            return {
                "failure_kind": "credential",
                "failure_category": SlotFailureCategory.CREDENTIAL.value,
                "error_code": "INVALID_SERVER",
                "retryable": False,
                "user_message_key": "mt5_invalid_server",
            }
        if "invalid account" in text or "account_not_found" in text or "account not found" in text:
            return {
                "failure_kind": "credential",
                "failure_category": SlotFailureCategory.CREDENTIAL.value,
                "error_code": "ACCOUNT_NOT_FOUND",
                "retryable": False,
                "user_message_key": "mt5_account_not_found",
            }
        if str(category or "") == SlotFailureCategory.CREDENTIAL.value or self._verification_is_credential_failure(error_text, payload):
            return {
                "failure_kind": "credential",
                "failure_category": SlotFailureCategory.CREDENTIAL.value,
                "error_code": "INVALID_CREDENTIALS",
                "retryable": False,
                "user_message_key": "mt5_invalid_credentials",
            }
        if "slot_busy:" in text:
            return {
                "failure_kind": "runner_slot_busy",
                "failure_category": str(category or SlotFailureCategory.UNKNOWN.value),
                "error_code": "RUNNER_SLOT_BUSY",
                "retryable": True,
                "user_message_key": "runner_slot_busy_retry",
            }
        if "slot_unhealthy" in text or "no_healthy_slot" in text or "slot_unavailable" in text:
            return {
                "failure_kind": "runner_slot_unavailable",
                "failure_category": str(category or SlotFailureCategory.UNKNOWN.value),
                "error_code": "RUNNER_SLOT_UNAVAILABLE",
                "retryable": True,
                "user_message_key": "runner_slot_unavailable_retry",
            }
        if "terminal_log_verification_timeout" in text:
            return {
                "failure_kind": "terminal_log_timeout",
                "failure_category": str(category or SlotFailureCategory.MT5.value),
                "error_code": "TERMINAL_LOG_TIMEOUT",
                "retryable": True,
                "user_message_key": "mt5_terminal_log_timeout_retry",
            }
        if any(
            token in text
            for token in (
                "verification_subprocess_timeout",
                "verification_hard_timeout",
                "verification_terminal_silent",
                "terminal_log_verification_timeout",
                "interactive_verification_timeout",
                "interactive_verification_worker_timeout",
                "template_verification_worker_timeout",
                "terminal_initialize_failed",
                "mt5_ipc_initialize_failed",
                "mt5_ipc_timeout",
                "verification_mt5_init_lock_timeout",
                "warm_attach_failed",
                "warm_attach_direct_credentials_failed",
                "ipc",
                "login_timeout",
                "mt5_login_returned_false",
                "account_info_none",
                "mt5_account_info_none",
                "account_info_failed",
                "verify_login_mismatch",
                "mt5_wrong_account",
                "verify_server_mismatch",
                "broker_connection_timeout",
            )
        ):
            return {
                "failure_kind": "mt5_temporary_unavailable",
                "failure_category": str(category or SlotFailureCategory.MT5.value),
                "error_code": "TRANSIENT_MT5",
                "retryable": True,
                "user_message_key": "mt5_temporary_unavailable",
            }
        return {
            "failure_kind": "verification_failed",
            "failure_category": str(category or SlotFailureCategory.UNKNOWN.value),
            "error_code": "MT5_VERIFICATION_FAILED",
            "retryable": True,
            "user_message_key": "mt5_verification_retry",
        }

    @staticmethod
    def _verification_failure_should_recover(*, ok: bool, category: str, error_text: str, payload: dict[str, Any]) -> bool:
        if ok:
            return False
        if str(category or "") == SlotFailureCategory.CREDENTIAL.value:
            return False
        if bool(payload.get("failure_inferred_from_silence")):
            return True
        lowered = " ".join([str(error_text or ""), str(payload.get("phase") or ""), str(payload.get("reason") or "")]).lower()
        return any(
            token in lowered
            for token in (
                "verification_subprocess_timeout",
                "verification_hard_timeout",
                "verification_terminal_silent",
                "terminal_log_verification_timeout",
                "interactive_verification_timeout",
                "interactive_verification_worker_timeout",
                "terminal_initialize_failed",
                "warm_attach_failed",
            )
        )

    def _run_verification_post_callback_cleanup(
        self,
        *,
        job_id: str,
        account_id: str,
        slot_id: str,
        trace_id: str,
        attempt: int,
        ok: bool,
        error_text: str,
        payload_blob: dict[str, Any],
        category: str,
        slot_manager,
    ) -> None:
        started_at = time.monotonic()
        try:
            if slot_manager is not None:
                slot_manager.finish_verification(
                    slot_id=slot_id,
                    success=ok,
                    reason=self._verification_finish_reason(
                        ok=ok,
                        category=category,
                        error_text=error_text,
                        payload=payload_blob,
                    ),
                    error=error_text,
                    failure_category=category,
                )
                if self._verification_failure_should_recover(
                    ok=ok,
                    category=category,
                    error_text=error_text,
                    payload=payload_blob,
                ):
                    recover = getattr(slot_manager, "request_verification_recovery", None)
                    if callable(recover):
                        recover(
                            slot_id=slot_id,
                            job_id=job_id,
                            account_id=account_id,
                            trace_id=trace_id,
                            reason=self._verification_finish_reason(
                                ok=ok,
                                category=category,
                                error_text=error_text,
                                payload=payload_blob,
                            ),
                            error=error_text,
                        )
            self._emit_verification_log(
                message="verification_terminal_result",
                job_id=job_id,
                account_id=account_id,
                slot_id=slot_id,
                trace_id=trace_id,
                attempt=attempt,
                status="verified" if ok else "failed",
                reason=error_text,
                payload={
                    "phase": payload_blob.get("phase", ""),
                    "mt5_last_error": payload_blob.get("mt5_last_error", ""),
                    "failure_category": category,
                    "post_callback_cleanup": True,
                    "cleanup_elapsed_ms": int((time.monotonic() - started_at) * 1000),
                },
            )
            if self._publisher is not None and slot_manager is not None:
                metrics_snapshot = getattr(slot_manager, "metrics_snapshot", None)
                if callable(metrics_snapshot):
                    self._publisher.publish(
                        RunnerEvent(
                            event_type=EventType.HEARTBEAT,
                            runner_id=self._env.node_id,
                            payload=dict(metrics_snapshot() or {}),
                        )
                    )
            self._verification_status(
                job_id,
                post_callback_cleanup_completed_at=time.time(),
                post_callback_cleanup_elapsed_ms=int((time.monotonic() - started_at) * 1000),
                post_callback_cleanup_error="",
            )
        except Exception as exc:
            elapsed_ms = int((time.monotonic() - started_at) * 1000)
            self._verification_status(
                job_id,
                post_callback_cleanup_failed_at=time.time(),
                post_callback_cleanup_elapsed_ms=elapsed_ms,
                post_callback_cleanup_error=str(exc),
            )
            log.warning(
                "verification post-callback cleanup failed job_id=%s slot=%s category=%s err=%s",
                job_id,
                slot_id,
                category,
                exc,
            )

    def _schedule_verification_post_callback_cleanup(
        self,
        *,
        job_id: str,
        account_id: str,
        slot_id: str,
        trace_id: str,
        attempt: int,
        ok: bool,
        error_text: str,
        payload_blob: dict[str, Any],
        category: str,
        slot_manager,
    ) -> None:
        thread = threading.Thread(
            target=self._run_verification_post_callback_cleanup,
            kwargs={
                "job_id": job_id,
                "account_id": account_id,
                "slot_id": slot_id,
                "trace_id": trace_id,
                "attempt": attempt,
                "ok": ok,
                "error_text": error_text,
                "payload_blob": dict(payload_blob),
                "category": str(category or ""),
                "slot_manager": slot_manager,
            },
            daemon=True,
            name=f"verification_cleanup_{job_id}",
        )
        with self._verification_cleanup_lock:
            self._verification_cleanup_threads = [t for t in self._verification_cleanup_threads if t.is_alive()]
            self._verification_cleanup_threads.append(thread)
        thread.start()

    def _join_verification_cleanup_for_tests(self, timeout: float = 2.0) -> None:
        deadline = time.monotonic() + max(0.0, float(timeout))
        while True:
            with self._verification_cleanup_lock:
                threads = list(self._verification_cleanup_threads)
            if not threads:
                return
            for thread in threads:
                remaining = max(0.0, deadline - time.monotonic())
                thread.join(timeout=remaining)
            with self._verification_cleanup_lock:
                self._verification_cleanup_threads = [t for t in self._verification_cleanup_threads if t.is_alive()]
                if not self._verification_cleanup_threads:
                    return
            if time.monotonic() >= deadline:
                return

    def _retry_verification_callbacks_once(self) -> int:
        now = time.time()
        retried = 0
        for key, record in self._verification_store.iter_records():
            status = str(record.get("status") or "").strip().lower()
            if status not in {"callback_pending", "completed_local"}:
                continue
            next_retry_at = float(record.get("next_callback_retry_at") or 0.0)
            if next_retry_at > now:
                continue
            attempts = int(record.get("callback_attempts") or 0)
            job_id = str(key or "").strip()
            account_id = str(record.get("account_id") or "").strip()
            slot_id = self._verification_slot_id(record)
            trace_id = str(record.get("trace_id") or "").strip()
            verification_attempt = int(record.get("verification_attempt") or 0)
            if attempts >= int(self._env.verification_callback_max_attempts):
                self._verification_status(
                    key,
                    status="failed",
                    completed=True,
                    callback_pending=False,
                    callback_error="callback_retry_exhausted",
                    completed_at=time.time(),
                )
                self._emit_verification_log(
                    message="verification_callback_retry_exhausted",
                    job_id=job_id,
                    account_id=account_id,
                    slot_id=slot_id,
                    trace_id=trace_id,
                    attempt=verification_attempt,
                    status="failed",
                    reason="callback_retry_exhausted",
                )
                continue
            response = dict(record.get("response") or {})
            if not response:
                continue
            try:
                self._emit_verification_log(
                    message="verification_callback_retry_start",
                    job_id=job_id,
                    account_id=account_id,
                    slot_id=slot_id,
                    trace_id=trace_id,
                    attempt=verification_attempt,
                    status="callback_retry",
                    payload={"callback_attempt": attempts + 1},
                )
                self._post_verification_callback(response, job_id=key)
                self._emit_verification_log(
                    message="verification_callback_retry_success",
                    job_id=job_id,
                    account_id=account_id,
                    slot_id=slot_id,
                    trace_id=trace_id,
                    attempt=verification_attempt,
                    status="completed",
                    payload={"callback_attempt": attempts + 1},
                )
                retried += 1
            except Exception as exc:
                self._verification_status(
                    key,
                    status="callback_pending",
                    callback_pending=True,
                    callback_error=str(exc),
                    next_callback_retry_at=time.time() + float(self._env.verification_callback_retry_sec),
                )
                self._emit_verification_log(
                    message="verification_callback_retry_failed",
                    job_id=job_id,
                    account_id=account_id,
                    slot_id=slot_id,
                    trace_id=trace_id,
                    attempt=verification_attempt,
                    status="callback_pending",
                    reason=str(exc),
                    payload={"callback_attempt": attempts + 1},
                )
        return retried

    def _verification_callback_retry_loop(self) -> None:
        while not self._stop.is_set():
            try:
                self._retry_verification_callbacks_once()
            except Exception as exc:
                log.warning("verification callback retry failed err=%s", exc)
            self._stop.wait(max(1.0, float(self._env.verification_callback_retry_sec)))

    def _verification_dispatch_loop(self) -> None:
        while not self._stop.is_set():
            launched = 0
            try:
                self._recover_orphaned_verifications_once()
                launched = self._dispatch_pending_verifications()
            except Exception as exc:
                log.warning("verification dispatch failed err=%s", exc)
            self._stop.wait(0.1 if launched else float(self._env.verification_dispatch_poll_sec))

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
        if error:
            payload["reason"] = error
            payload["error"] = error
            payload["error_text"] = error
        return payload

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

    def handle_command_message(self, raw: dict[str, Any]) -> DeliveryResult:
        command = self._resolve_command(raw)
        if command.runner_id and command.runner_id != self._env.node_id:
            return DeliveryResult("ignored", {"runner_id": self._env.node_id, "reason": "runner_id_mismatch"})
        self._publish_command_trace(command)

        existing = self._command_store.get(command.command_id)
        if existing and str(existing.get("status") or "") in {"acknowledged", "failed"}:
            final_status = str(existing.get("status") or "")
            payload = self._replayed_delivery_payload(command, existing)
            if self._backend_client.enabled:
                self._backend_client.post_command_delivery(command.command_id, final_status, payload=payload)
            return DeliveryResult(final_status, payload)
        if existing and str(existing.get("status") or "") == "dispatched":
            updated_at = float(existing.get("updated_at") or 0.0)
            fresh_for = max(10.0, float(getattr(self._env, "command_execution_timeout_sec", 180.0) or 180.0))
            if updated_at > 0.0 and time.time() - updated_at < fresh_for:
                payload = self._replayed_delivery_payload(command, existing)
                if self._backend_client.enabled:
                    self._backend_client.post_command_delivery(command.command_id, "dispatched", payload=payload)
                return DeliveryResult("dispatched", payload)

        dispatched_payload = self._delivery_payload(command)
        self._command_store.put(command.command_id, {"status": "dispatched", **dispatched_payload})
        try:
            if self._backend_client.enabled:
                self._backend_client.post_command_delivery(command.command_id, "dispatched", payload=dispatched_payload)
        except Exception as exc:
            reason = str(exc)
            failed_payload = self._delivery_payload(command, error=reason)
            self._command_store.put(command.command_id, {"status": "failed", "reason": reason, **failed_payload})
            self._emit_failure(command, reason, payload=failed_payload)
            return DeliveryResult("failed", failed_payload)

        try:
            if command.command_type == CommandType.START_BOT:
                package_payload = self._backend_client.fetch_deployment_package(command.deployment_id)
                command = hydrate_start_command(command, package_payload)
            result = self._manager.submit_and_wait(command, timeout_sec=self._env.command_execution_timeout_sec)
            acknowledged_payload = self._delivery_payload(command, result=result)
            self._command_store.put(command.command_id, {"status": "acknowledged", **acknowledged_payload})
            if self._backend_client.enabled:
                self._backend_client.post_command_delivery(command.command_id, "acknowledged", payload=acknowledged_payload)
            return DeliveryResult("acknowledged", acknowledged_payload)
        except Exception as exc:
            reason = str(exc)
            failed_payload = self._delivery_payload(command, error=reason)
            self._command_store.put(command.command_id, {"status": "failed", "reason": reason, **failed_payload})
            if self._backend_client.enabled:
                self._backend_client.post_command_delivery(command.command_id, "failed", payload=failed_payload)
            self._emit_failure(command, reason, payload=failed_payload)
            return DeliveryResult("failed", failed_payload)

    def handle_verification_message(self, raw: dict[str, Any]) -> dict[str, Any]:
        account_id = str(raw.get("account_id") or "").strip()
        job_id = str(raw.get("job_id") or raw.get("verification_id") or "").strip()
        slot_id = self._verification_slot_id(raw)
        trace_id = str(raw.get("trace_id") or "").strip()
        if not account_id or not job_id or not slot_id:
            raise RuntimeError("verification_account_id_required")
        existing = self._verification_store.get(job_id)
        existing_status = str(existing.get("status") or "").strip().lower() if existing else ""
        if existing_status in {"completed", "completed_local", "callback_pending", "failed"}:
            response = dict(existing.get("response") or {})
            if response:
                if existing_status == "completed":
                    response["completed"] = True
                return response
            return dict(existing or {})

        verification_attempt = int(existing.get("verification_attempt") or 0) + 1 if existing else 1
        try:
            received_at = float((existing or {}).get("received_at") or 0.0)
        except Exception:
            received_at = 0.0
        if received_at <= 0.0:
            received_at = time.time()
        hard_cap_sec = self._verification_hard_cap_sec()
        try:
            hard_deadline_at = float((existing or {}).get("hard_deadline_at") or 0.0)
        except Exception:
            hard_deadline_at = 0.0
        if hard_deadline_at <= 0.0:
            hard_deadline_at = received_at + hard_cap_sec
        self._verification_status(
            job_id,
            verification_job_id=int(job_id) if job_id.isdigit() else job_id,
            account_id=account_id,
            slot_id=slot_id,
            trace_id=trace_id,
            status="received",
            verification_attempt=verification_attempt,
            queue_payload=dict(raw),
            received_at=received_at,
            hard_cap_sec=hard_cap_sec,
            hard_deadline_at=hard_deadline_at,
        )
        self._emit_verification_log(
            message="verification_received",
            job_id=job_id,
            account_id=account_id,
            slot_id=slot_id,
            trace_id=trace_id,
            attempt=verification_attempt,
            status="received",
        )

        slot_manager = getattr(self._manager, "slot_manager", None)
        terminal_path = ""
        template_verification = self._template_verification_enabled() and slot_id == self._template_verification_slot_id()
        if slot_manager is not None and not template_verification:
            self._emit_verification_log(
                message="verification_slot_lock_acquire",
                job_id=job_id,
                account_id=account_id,
                slot_id=slot_id,
                trace_id=trace_id,
                attempt=verification_attempt,
                status="slot_lock_pending",
            )
            self._raise_if_verification_deadline_expired(job_id, "before_slot_lock", reserve_sec=0.5)
            terminal_path = str(getattr(getattr(self._manager, "execution_adapter", None), "resolve_terminal_path", lambda _sid: "")(slot_id) or "").strip()
            slot_manager.begin_verification(
                slot_id=slot_id,
                account_id=account_id,
                trace_id=trace_id,
                job_id=job_id,
                attempt=verification_attempt,
                terminal_path=terminal_path,
            )
            self._verification_status(job_id, status="slot_locked", terminal_path=terminal_path)
            self._emit_verification_log(
                message="verification_slot_lock_acquired",
                job_id=job_id,
                account_id=account_id,
                slot_id=slot_id,
                trace_id=trace_id,
                attempt=verification_attempt,
                status="slot_locked",
            )
        elif template_verification:
            terminal_path = str((Path(self._env.templates_root).resolve() / "terminal64.exe").resolve())
            self._verification_status(job_id, status="template_ready", terminal_path=terminal_path)
            self._emit_verification_log(
                message="verification_template_ready",
                job_id=job_id,
                account_id=account_id,
                slot_id=slot_id,
                trace_id=trace_id,
                attempt=verification_attempt,
                status="template_ready",
            )

        try:
            self._raise_if_verification_deadline_expired(job_id, "before_bundle_fetch", reserve_sec=0.5)
            self._emit_verification_log(
                message="verification_bundle_fetch_start",
                job_id=job_id,
                account_id=account_id,
                slot_id=slot_id,
                trace_id=trace_id,
                attempt=verification_attempt,
                status="bundle_fetch_start",
            )
            bundle_fetch_timeout = min(
                float(getattr(self._env, "verification_bundle_fetch_timeout_sec", 3.0) or 3.0),
                max(0.5, self._verification_remaining_sec(job_id, reserve_sec=0.5)),
            )
            try:
                bundle = self._backend_client.fetch_account_bundle(account_id, timeout_sec=bundle_fetch_timeout)
            except TypeError:
                bundle = self._backend_client.fetch_account_bundle(account_id)
            if isinstance(bundle.get("data"), dict):
                bundle = {**bundle["data"], **bundle}
            self._verification_status(job_id, status="bundle_fetched")
            self._emit_verification_log(
                message="verification_bundle_fetched",
                job_id=job_id,
                account_id=account_id,
                slot_id=slot_id,
                trace_id=trace_id,
                attempt=verification_attempt,
                status="bundle_fetched",
            )
            self._emit_verification_log(
                message="verification_terminal_init_start",
                job_id=job_id,
                account_id=account_id,
                slot_id=slot_id,
                trace_id=trace_id,
                attempt=verification_attempt,
                status="running",
            )
            self._verification_status(job_id, status="running", started_at=time.time())
            self._raise_if_verification_deadline_expired(job_id, "before_terminal_verification", reserve_sec=0.5)
            remaining_for_terminal = self._verification_remaining_sec(job_id, reserve_sec=0.25)
            verification_bundle = {
                **bundle,
                **raw,
                "slot_id": slot_id,
                "verification_deadline_at": self._verification_deadline_at(job_id),
                "verification_hard_cap_sec": self._verification_hard_cap_sec(),
                "verification_subprocess_timeout_sec": min(
                    float(getattr(self._env, "verification_subprocess_timeout_sec", 10.0) or 10.0),
                    max(1.0, remaining_for_terminal),
                ),
                "verification_warm_attach_timeout_sec": min(
                    float(getattr(self._env, "verification_warm_attach_timeout_sec", 5.0) or 5.0),
                    max(1.0, remaining_for_terminal),
                ),
            }
            handoff_required, target_session_id = self._interactive_verification_handoff_required(slot_id)
            if handoff_required:
                self._emit_verification_log(
                    message="verification_interactive_handoff_start",
                    job_id=job_id,
                    account_id=account_id,
                    slot_id=slot_id,
                    trace_id=trace_id,
                    attempt=verification_attempt,
                    status="interactive_handoff_pending",
                    payload={"target_session_id": target_session_id},
                )
                result = dict(
                    self._verify_via_interactive_handoff(
                        job_id=job_id,
                        slot_id=slot_id,
                        account_id=account_id,
                        trace_id=trace_id,
                        bundle=verification_bundle,
                        target_session_id=target_session_id,
                        target_deadline_at=self._verification_deadline_at(job_id),
                    )
                )
            else:
                result = dict(self._verifier.verify(verification_bundle))
            ok = bool(result.get("verified"))
            reason = str(result.get("reason") or ("ok" if ok else "verification_failed"))
            error_text = "" if ok else reason
            payload_blob = {
                k: v
                for k, v in result.items()
                if k not in {"verified", "reason", "runner_id", "slot_id", "account_id", "login", "server", "broker", "password"}
            }
            payload_blob.setdefault("source", "windows-runner")
            payload_blob.setdefault("verified_at", time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()))
            callback_slot_id = self._verification_callback_slot_id(raw, result, fallback_slot_id=slot_id)
            if template_verification:
                payload_blob.setdefault("verification_slot_id", self._template_verification_slot_id())
                if callback_slot_id and callback_slot_id != self._template_verification_slot_id():
                    payload_blob.setdefault("template_slot_id", self._template_verification_slot_id())
                    payload_blob.setdefault("runtime_slot_id", callback_slot_id)
            response = {
                "job_id": int(job_id) if job_id.isdigit() else job_id,
                "account_id": int(account_id) if account_id.isdigit() else account_id,
                "trace_id": trace_id,
                "ok": ok,
                "error_text": None if ok else error_text,
                "runner_id": str(result.get("runner_id") or self._env.node_id),
                "slot_id": callback_slot_id,
                "payload": payload_blob,
                "completed": False,
            }
            category = self._verification_failure_category(ok=ok, error_text=error_text, payload=payload_blob)
            payload_blob.update(
                self._verification_public_failure_metadata(
                    ok=ok,
                    error_text=error_text,
                    payload=payload_blob,
                    category=category,
                )
            )
            self._verification_status(
                job_id,
                status="completed_local",
                ok=ok,
                error_text=None if ok else error_text,
                last_error="" if ok else error_text,
                response=response,
                callback_pending=False,
                verification_failure_category=category,
                next_callback_retry_at=time.time() + self._verification_callback_guard_sec() if self._backend_client.enabled else 0.0,
            )
            if self._backend_client.enabled:
                try:
                    self._post_verification_callback(response, job_id=job_id)
                    response["completed"] = True
                except Exception as exc:
                    self._verification_status(
                        job_id,
                        status="callback_pending",
                        callback_pending=True,
                        callback_error=str(exc),
                        next_callback_retry_at=time.time() + float(self._env.verification_callback_retry_sec),
                    )
                    self._emit_verification_log(
                        message="verification_callback_failed",
                        job_id=job_id,
                        account_id=account_id,
                        slot_id=slot_id,
                        trace_id=trace_id,
                        attempt=verification_attempt,
                        status="callback_pending",
                        reason=str(exc),
                    )
            else:
                self._verification_status(
                    job_id,
                    status="completed",
                    completed=True,
                    callback_pending=False,
                    completed_at=time.time(),
                )
                response["completed"] = True
            self._schedule_verification_post_callback_cleanup(
                job_id=job_id,
                account_id=account_id,
                slot_id=slot_id,
                trace_id=trace_id,
                attempt=verification_attempt,
                ok=ok,
                error_text=error_text,
                payload_blob=payload_blob,
                category=category,
                slot_manager=None if template_verification else slot_manager,
            )
            return response
        except Exception as exc:
            reason = str(exc)
            phase = "verification_hard_timeout" if "verification_hard_timeout" in reason else "verification_exception"
            payload_blob = {
                "source": "windows-runner",
                "error": reason,
                "reason": reason,
                "phase": phase,
                "verified_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            }
            response = {
                "job_id": int(job_id) if job_id.isdigit() else job_id,
                "account_id": int(account_id) if account_id.isdigit() else account_id,
                "trace_id": trace_id,
                "ok": False,
                "error_text": reason,
                "runner_id": self._env.node_id,
                "slot_id": slot_id,
                "payload": payload_blob,
                "completed": False,
            }
            category = self._verification_failure_category(ok=False, error_text=reason, payload=payload_blob)
            payload_blob.update(
                self._verification_public_failure_metadata(
                    ok=False,
                    error_text=reason,
                    payload=payload_blob,
                    category=category,
                )
            )
            self._verification_status(
                job_id,
                status="completed_local",
                ok=False,
                error_text=reason,
                last_error=reason,
                response=response,
                callback_pending=False,
                verification_failure_category=category,
                next_callback_retry_at=time.time() + self._verification_callback_guard_sec() if self._backend_client.enabled else 0.0,
            )
            self._emit_verification_log(
                message="verification_exception",
                job_id=job_id,
                account_id=account_id,
                slot_id=slot_id,
                trace_id=trace_id,
                attempt=verification_attempt,
                status="failed",
                reason=reason,
            )
            if self._backend_client.enabled:
                try:
                    self._post_verification_callback(response, job_id=job_id)
                    response["completed"] = True
                except Exception as callback_exc:
                    self._verification_status(
                        job_id,
                        status="callback_pending",
                        callback_pending=True,
                        callback_error=str(callback_exc),
                        next_callback_retry_at=time.time() + float(self._env.verification_callback_retry_sec),
                    )
            else:
                self._verification_status(
                    job_id,
                    status="completed",
                    completed=True,
                    callback_pending=False,
                    completed_at=time.time(),
                )
                response["completed"] = True
            self._schedule_verification_post_callback_cleanup(
                job_id=job_id,
                account_id=account_id,
                slot_id=slot_id,
                trace_id=trace_id,
                attempt=verification_attempt,
                ok=False,
                error_text=reason,
                payload_blob=payload_blob,
                category=category,
                slot_manager=None if template_verification else slot_manager,
            )
            return response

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

    def _run_verification_job(self, storage_slot_id: str, payload: dict[str, Any]) -> None:
        try:
            self.handle_verification_message(payload)
        except Exception as exc:
            log.warning("verification worker failed slot=%s err=%s", storage_slot_id, exc)
        finally:
            self._complete_verification_job(storage_slot_id)

    def _verification_loop(self) -> None:
        consecutive_failures = 0
        while not self._stop.is_set():
            payload = None
            try:
                payload = self._pop_queue_message(self._env.runner_verification_queue_key, timeout_sec=1)
                if payload is None:
                    consecutive_failures = 0
                    continue
                self._queue_verification_message(payload)
                consecutive_failures = 0
            except Exception as exc:
                consecutive_failures += 1
                log.warning("verification consumer failed err=%s", exc)
                self._reset_redis_client()
                if isinstance(payload, dict) and self._backend_client.enabled:
                    job_id = self._verification_job_id(payload)
                    if job_id:
                        self._verification_status(
                            job_id,
                            status="callback_pending",
                            callback_pending=True,
                            callback_error=str(exc),
                            response={
                                "job_id": int(job_id) if job_id.isdigit() else job_id,
                                "ok": False,
                                "error_text": str(exc),
                                "runner_id": self._env.node_id,
                                "slot_id": self._verification_slot_id(payload),
                                "payload": {
                                    "source": "windows-runner",
                                    "error": str(exc),
                                    "verified_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                                },
                                "completed": False,
                            },
                            next_callback_retry_at=time.time() + float(self._env.verification_callback_retry_sec),
                        )
                if self._stop.wait(self._consumer_failure_backoff_sec(consecutive_failures)):
                    break
