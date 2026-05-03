from __future__ import annotations

import unittest

from pydantic import ValidationError

from trading_telemetry import EventType, TelemetryEvent, new_correlation_id


class TelemetryEventSchemaTests(unittest.TestCase):
    def test_valid_event_passes(self) -> None:
        event = TelemetryEvent(
            event_type=EventType.SIGNAL_GENERATED,
            correlation_id=new_correlation_id("trade"),
            payload={"reason": "ema_cross"},
        )

        self.assertEqual(event.event_type, "SIGNAL_GENERATED")
        self.assertEqual(event.schema_version, 1)

    def test_invalid_event_type_fails(self) -> None:
        with self.assertRaises(ValidationError):
            TelemetryEvent(
                event_type="UNKNOWN_EVENT",
                correlation_id=new_correlation_id("trade"),
                payload={},
            )

    def test_empty_correlation_id_fails(self) -> None:
        with self.assertRaises(ValidationError):
            TelemetryEvent(
                event_type=EventType.ORDER_INTENT,
                correlation_id="",
                payload={},
            )

    def test_schema_version_less_than_one_fails(self) -> None:
        with self.assertRaises(ValidationError):
            TelemetryEvent(
                event_type=EventType.ORDER_INTENT,
                schema_version=0,
                correlation_id=new_correlation_id("trade"),
                payload={},
            )

    def test_payload_with_secret_key_fails(self) -> None:
        with self.assertRaises(ValidationError):
            TelemetryEvent(
                event_type=EventType.BOT_ERROR,
                correlation_id=new_correlation_id("bot"),
                payload={"broker_password": "do-not-store"},
            )


if __name__ == "__main__":
    unittest.main()
