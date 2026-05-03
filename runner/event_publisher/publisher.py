from __future__ import annotations

import json
import logging
from typing import Protocol

try:
    import redis as redis_lib
except ImportError:
    redis_lib = None

from runner.schemas.events import EventType, RunnerEvent
from runner.alerts.telegram import TelegramErrorNotifier

try:
    from runner.app.shared.config import RunnerEnv
    from runner.app.shared.event_contract import build_event
except Exception:
    from app.shared.config import RunnerEnv
    from app.shared.event_contract import build_event


log = logging.getLogger("runner.event_publisher")


class EventPublisher(Protocol):
    def publish(self, event: RunnerEvent) -> None:
        ...


class InMemoryEventPublisher:
    def __init__(self) -> None:
        self.events: list[RunnerEvent] = []

    def publish(self, event: RunnerEvent) -> None:
        self.events.append(event)


class RedisEventPublisher:
    def __init__(self, env: RunnerEnv) -> None:
        self._env = env
        self._alert_notifier = TelegramErrorNotifier(env)

    def publish(self, event: RunnerEvent) -> None:
        if redis_lib is None:
            log.warning("redis library unavailable, dropping event=%s", event.event_type)
            return
        payload = event.to_payload()
        event_name = str(payload.get("event_type") or payload.get("event") or EventType.RUNTIME_LOG)
        extra = dict(payload)
        status = extra.pop("status", "")
        reason = extra.pop("reason", "")
        error = extra.pop("error", "")
        message = extra.pop("message", "")
        extra.pop("event", None)
        extra.pop("event_type", None)
        rendered = build_event(
            payload,
            event_name,
            node_id=self._env.node_id,
            slot_id=payload.get("slot_id"),
            cmd_type=str(payload.get("command_type") or payload.get("cmd_type") or ""),
            created_at=payload.get("created_at"),
            status=status,
            reason=reason,
            error=error,
            message=message,
            extra=extra,
        )
        client = redis_lib.from_url(self._env.redis_url, decode_responses=True)
        try:
            client.xadd(self._env.event_stream_key, {"payload": json.dumps(rendered)}, maxlen=100000)
        finally:
            client.close()
        self._alert_notifier.notify_event(event, source="redis_event_publisher")


class SchemaRedisEventPublisher:
    def __init__(self, env: RunnerEnv) -> None:
        self._env = env

    def publish(self, event: RunnerEvent) -> None:
        if redis_lib is None:
            log.warning("redis library unavailable, dropping event=%s", event.event_type)
            return
        client = redis_lib.from_url(self._env.redis_url, decode_responses=True)
        try:
            client.xadd(
                self._env.execution_event_stream_key,
                {"payload": json.dumps(event.to_payload())},
                maxlen=100000,
            )
        finally:
            client.close()
