from __future__ import annotations

import hashlib
import html
import json
import logging
import ssl
import time
from typing import Any, Callable
from urllib import parse, request

from runner.schemas.events import EventType, RunnerEvent
from runner.alerts.vietnamese_messages import (
    ALERT_TEXT_TOKENS,
    contains_alert_text,
    render_backend_delivery_failure_alert,
    render_event_alert,
    render_log_record_alert,
    should_alert_log_record,
)

DEFAULT_ERROR_CHAT_ID = "-1003742123017"

ERROR_EVENT_TYPES = frozenset(
    {
        EventType.SLOT_DEGRADED,
        EventType.SLOT_BROKEN,
        EventType.COMMAND_REJECTED,
        EventType.ORDER_REJECTED,
    }
)

RISK_TEXT_TOKENS = ALERT_TEXT_TOKENS

SECRET_FIELD_NAMES = frozenset(
    {
        "password",
        "account_password",
        "token",
        "bot_token",
        "backend_api_key",
        "authorization",
        "credential_ref",
        "telegram_id",
        "chat_id",
    }
)


def _env_bool(env, attr: str, default: bool) -> bool:
    value = getattr(env, attr, default)
    return bool(value)


def _short(value: Any, limit: int = 700) -> str:
    text = str(value or "").strip()
    if len(text) <= limit:
        return text
    return text[: max(0, limit - 3)] + "..."


def _compact_payload(payload: dict[str, Any], *, limit: int = 900) -> str:
    if not payload:
        return ""
    safe_payload = _scrub_payload(payload)
    try:
        text = json.dumps(safe_payload, ensure_ascii=False, sort_keys=True, default=str)
    except Exception:
        text = str(safe_payload)
    return _short(text, limit)


def _scrub_payload(value: Any) -> Any:
    if isinstance(value, dict):
        scrubbed: dict[str, Any] = {}
        for key, item in value.items():
            if str(key).lower() in SECRET_FIELD_NAMES:
                continue
            scrubbed[str(key)] = _scrub_payload(item)
        return scrubbed
    if isinstance(value, list):
        return [_scrub_payload(item) for item in value]
    if isinstance(value, tuple):
        return [_scrub_payload(item) for item in value]
    return value


class TelegramErrorNotifier:
    def __init__(
        self,
        env,
        *,
        sender: Callable[[str, dict[str, Any], float], Any] | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._token = str(getattr(env, "telegram_error_bot_token", "") or "").strip()
        self._chat_id = str(getattr(env, "telegram_error_chat_id", "") or DEFAULT_ERROR_CHAT_ID).strip()
        self._enabled = _env_bool(env, "telegram_error_alerts_enabled", True)
        self._timeout_sec = max(0.2, float(getattr(env, "telegram_error_timeout_sec", 1.5) or 1.5))
        self._dedupe_sec = max(0.0, float(getattr(env, "telegram_error_dedupe_sec", 60.0) or 60.0))
        self._max_text_chars = max(500, int(getattr(env, "telegram_error_max_text_chars", 3500) or 3500))
        self._runner_id = str(getattr(env, "node_id", "") or getattr(env, "runner_id", "") or "").strip()
        self._tls_verify = bool(getattr(env, "telegram_error_tls_verify", True))
        self._sender = sender or (
            lambda url, data, timeout_sec: self._post_send_message(
                url,
                data,
                timeout_sec,
                tls_verify=self._tls_verify,
            )
        )
        self._clock = clock
        self._sent_at_by_fingerprint: dict[str, float] = {}

    @property
    def configured(self) -> bool:
        return bool(self._enabled and self._token and self._chat_id)

    @staticmethod
    def should_alert_event(event: RunnerEvent) -> bool:
        if event.event_type in ERROR_EVENT_TYPES:
            return True
        if event.event_type == EventType.RUNTIME_LOG:
            return contains_alert_text(
                event.status,
                event.reason,
                event.error,
                event.message,
                _compact_payload(dict(event.payload or {}), limit=500),
            )
        if event.event_type == EventType.SLOT_STATE_CHANGED:
            return contains_alert_text(event.state, event.status, event.reason, event.error)
        return False

    def notify_event(self, event: RunnerEvent, *, source: str = "runner_event") -> bool:
        if not self.should_alert_event(event):
            return False
        return self._send_text(
            text=render_event_alert(event, source=source, runner_id=self._runner_id),
            fingerprint=self._event_fingerprint(event, source=source),
        )

    def notify_backend_delivery_failure(self, event: RunnerEvent, error: Any) -> bool:
        return self._send_text(
            text=render_backend_delivery_failure_alert(event, error, runner_id=self._runner_id),
            fingerprint=self._fingerprint(
                "backend_delivery",
                event.event_type.value,
                event.runner_id or self._runner_id,
                event.slot_id,
                event.account_id,
                event.deployment_id,
                str(error),
            ),
        )

    def notify_log_record(self, record: logging.LogRecord, *, source: str = "central_error_log") -> bool:
        if not should_alert_log_record(record):
            return False
        return self._send_text(
            text=render_log_record_alert(record, source=source, runner_id=self._runner_id),
            fingerprint=self._fingerprint(
                "log",
                getattr(record, "name", ""),
                getattr(record, "component", ""),
                getattr(record, "slot_id", ""),
                getattr(record, "profile_id", ""),
                record.getMessage(),
            ),
        )

    def _event_fingerprint(self, event: RunnerEvent, *, source: str) -> str:
        return self._fingerprint(
            source,
            event.event_type.value,
            event.runner_id or self._runner_id,
            event.slot_id,
            event.account_id,
            event.deployment_id,
            event.status,
            event.reason,
            event.error,
            event.message,
        )

    def _fingerprint(self, *parts: Any) -> str:
        raw = "|".join(_short(part, 250) for part in parts)
        return hashlib.sha1(raw.encode("utf-8", errors="replace")).hexdigest()

    def _send(self, *, title: str, fields: list[tuple[str, Any]], fingerprint: str) -> bool:
        return self._send_text(text=self._render(title, fields), fingerprint=fingerprint)

    def _send_text(self, *, text: str, fingerprint: str) -> bool:
        if not self.configured:
            return False
        if not self._try_reserve_dedupe_slot(fingerprint):
            return False
        text = _short(text, self._max_text_chars)
        data = {
            "chat_id": self._chat_id,
            "text": text,
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        }
        try:
            self._sender(self._send_message_url(), data, self._timeout_sec)
            return True
        except Exception:
            return False

    def _try_reserve_dedupe_slot(self, fingerprint: str) -> bool:
        if self._dedupe_sec <= 0:
            return True
        now = self._clock()
        for key, sent_at in list(self._sent_at_by_fingerprint.items()):
            if now - sent_at > self._dedupe_sec:
                self._sent_at_by_fingerprint.pop(key, None)
        previous = self._sent_at_by_fingerprint.get(fingerprint)
        if previous is not None and now - previous <= self._dedupe_sec:
            return False
        self._sent_at_by_fingerprint[fingerprint] = now
        return True

    def _render(self, title: str, fields: list[tuple[str, Any]]) -> str:
        lines = [f"<b>{html.escape(title)}</b>"]
        for key, value in fields:
            text = _short(value)
            if not text:
                continue
            lines.append(f"<b>{html.escape(str(key))}</b>: {html.escape(text)}")
        rendered = "\n".join(lines)
        return _short(rendered, self._max_text_chars)

    def _send_message_url(self) -> str:
        return f"https://api.telegram.org/bot{self._token}/sendMessage"

    @staticmethod
    def _post_send_message(
        url: str,
        data: dict[str, Any],
        timeout_sec: float,
        *,
        tls_verify: bool = True,
    ) -> Any:
        encoded = parse.urlencode(data).encode("utf-8")
        req = request.Request(url, data=encoded, method="POST")
        context = None if tls_verify else ssl._create_unverified_context()
        with request.urlopen(req, timeout=timeout_sec, context=context) as response:
            return response.read()


class TelegramLogHandler(logging.Handler):
    def __init__(self, env) -> None:
        super().__init__(level=logging.WARNING)
        self._notifier = TelegramErrorNotifier(env)

    def emit(self, record: logging.LogRecord) -> None:
        try:
            self._notifier.notify_log_record(record)
        except Exception:
            pass
