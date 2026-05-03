from __future__ import annotations

import unittest

from runner.alerts.telegram import TelegramErrorNotifier
from runner.control_plane.idempotency import FileBackedIdempotencyStore
from runner.control_plane.service import BackendIntegratedEventPublisher
from runner.schemas.events import EventType, RunnerEvent
from tests.test_support import runner_test_env


class CaptureTelegramSender:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict, float]] = []

    def __call__(self, url: str, data: dict, timeout_sec: float):
        self.calls.append((url, dict(data), float(timeout_sec)))
        return {"ok": True}


class FailingBackendClient:
    enabled = True

    def post_event(self, event: RunnerEvent) -> dict:
        raise RuntimeError("backend_event_temporarily_unavailable")


class CaptureAlertNotifier:
    def __init__(self) -> None:
        self.events: list[RunnerEvent] = []
        self.delivery_failures: list[tuple[RunnerEvent, str]] = []

    def notify_event(self, event: RunnerEvent, *, source: str = "runner_event") -> bool:
        self.events.append(event)
        return True

    def notify_backend_delivery_failure(self, event: RunnerEvent, error) -> bool:
        self.delivery_failures.append((event, str(error)))
        return True


class TelegramAlertTests(unittest.TestCase):
    def test_error_alert_uses_group_chat_and_ignores_job_telegram_id(self) -> None:
        sender = CaptureTelegramSender()
        with runner_test_env(
            extra_env={
                "RUNNER_TELEGRAM_BOT_TOKEN": "token-123",
                "RUNNER_TELEGRAM_ERROR_CHAT_ID": "-1003742123017",
                "RUNNER_TELEGRAM_ERROR_DEDUPE_SEC": "0",
            }
        ) as (env, _root):
            notifier = TelegramErrorNotifier(env, sender=sender)
            event = RunnerEvent(
                event_type=EventType.COMMAND_REJECTED,
                runner_id=env.node_id,
                slot_id="slot-01",
                account_id="acc-01",
                deployment_id="dep-01",
                reason="slot_broken",
                error="slot_broken",
                payload={
                    "telegram_id": "123456",
                    "detail": "runtime slot is broken",
                    "nested": {"account_password": "secret-password", "status": "failed"},
                },
            )

            sent = notifier.notify_event(event)

        self.assertTrue(sent)
        self.assertEqual(len(sender.calls), 1)
        _url, data, _timeout = sender.calls[0]
        self.assertEqual(data["chat_id"], "-1003742123017")
        self.assertIn("COMMAND_REJECTED", data["text"])
        self.assertIn("slot_broken", data["text"])
        self.assertNotIn("123456", data["text"])
        self.assertNotIn("secret-password", data["text"])

    def test_plain_heartbeat_does_not_send_telegram_alert(self) -> None:
        sender = CaptureTelegramSender()
        with runner_test_env(
            extra_env={
                "RUNNER_TELEGRAM_BOT_TOKEN": "token-123",
                "RUNNER_TELEGRAM_ERROR_CHAT_ID": "-1003742123017",
            }
        ) as (env, _root):
            notifier = TelegramErrorNotifier(env, sender=sender)
            event = RunnerEvent(
                event_type=EventType.HEARTBEAT,
                runner_id=env.node_id,
                payload={"slots_ready": 10},
            )

            sent = notifier.notify_event(event)

        self.assertFalse(sent)
        self.assertEqual(sender.calls, [])

    def test_runtime_log_with_mt5_ipc_error_sends_alert(self) -> None:
        sender = CaptureTelegramSender()
        with runner_test_env(
            extra_env={
                "RUNNER_TELEGRAM_BOT_TOKEN": "token-123",
                "RUNNER_TELEGRAM_ERROR_CHAT_ID": "-1003742123017",
                "RUNNER_TELEGRAM_ERROR_DEDUPE_SEC": "0",
            }
        ) as (env, _root):
            notifier = TelegramErrorNotifier(env, sender=sender)
            event = RunnerEvent(
                event_type=EventType.RUNTIME_LOG,
                runner_id=env.node_id,
                slot_id="slot-02",
                status="mt5_initialize_failed",
                error="-10005:IPC timeout",
                message="MT5 IPC timeout while attaching slot terminal",
            )

            sent = notifier.notify_event(event)

        self.assertTrue(sent)
        self.assertEqual(len(sender.calls), 1)
        self.assertIn("-10005", sender.calls[0][1]["text"])
        self.assertEqual(sender.calls[0][1]["chat_id"], "-1003742123017")

    def test_backend_publisher_alerts_error_event_and_backend_delivery_failure(self) -> None:
        with runner_test_env(extra_env={"RUNNER_EVENT_RETRY_SEC": "1"}) as (env, _root):
            alert_notifier = CaptureAlertNotifier()
            store = FileBackedIdempotencyStore(env.storage_dir / "control_plane", "telegram_alert_events")
            publisher = BackendIntegratedEventPublisher(
                env,
                FailingBackendClient(),
                event_store=store,
                alert_notifier=alert_notifier,
            )
            event = RunnerEvent(
                event_type=EventType.SLOT_BROKEN,
                event_id="evt-telegram-alert-01",
                runner_id=env.node_id,
                slot_id="slot-03",
                reason="mt5_terminal_not_running",
                error="terminal_missing",
            )

            publisher.publish(event)

            record = store.get("evt-telegram-alert-01")

        self.assertEqual(alert_notifier.events, [event])
        self.assertEqual(len(alert_notifier.delivery_failures), 1)
        self.assertIn("backend_event_temporarily_unavailable", alert_notifier.delivery_failures[0][1])
        self.assertFalse(bool(record.get("published")))


if __name__ == "__main__":
    unittest.main()
