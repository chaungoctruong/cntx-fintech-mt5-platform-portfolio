from __future__ import annotations

import unittest

from trading_telemetry.privacy import assert_no_secrets, contains_secret_key, sanitize_payload


class PrivacySanitizerTests(unittest.TestCase):
    def test_password_payload_can_be_redacted(self) -> None:
        payload = {"credentials": {"password": "super-secret"}, "reason": "test"}

        self.assertTrue(contains_secret_key(payload))
        sanitized = sanitize_payload(payload)

        self.assertEqual(sanitized["credentials"]["password"], "[REDACTED]")

    def test_assert_rejects_nested_token(self) -> None:
        payload = {"outer": {"inner": [{"token": "abc"}]}}

        with self.assertRaises(ValueError):
            assert_no_secrets(payload)

    def test_list_containing_api_key_is_detected(self) -> None:
        payload = {"items": [{"name": "safe"}, {"api_key": "abc"}]}

        self.assertTrue(contains_secret_key(payload))

    def test_drop_keys_removes_secret_keys_for_emission(self) -> None:
        payload = {"items": [{"name": "safe"}, {"api_key": "abc"}]}

        sanitized = sanitize_payload(payload, drop_keys=True)

        self.assertEqual(sanitized, {"items": [{"name": "safe"}, {}]})
        self.assertFalse(contains_secret_key(sanitized))


if __name__ == "__main__":
    unittest.main()
