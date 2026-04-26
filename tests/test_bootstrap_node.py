from __future__ import annotations

import io
import json
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from runner.control_plane.client import LinuxBackendClient
from runner.tools import bootstrap_node
from tests.test_support import runner_test_env


class CaptureReadinessClient(LinuxBackendClient):
    def __init__(self) -> None:
        env = SimpleNamespace(
            backend_url="https://backend.example",
            backend_api_key="backend-secret",
            backend_api_header_name="X-Backend-Api-Key",
            backend_auth_bearer_enabled=True,
            backend_http_timeout_sec=10.0,
            backend_runner_api_prefix="/api/v2/runner",
        )
        super().__init__(env)
        self.calls: list[tuple[str, str, dict | None]] = []

    def _request(self, method: str, path: str, *, payload=None, timeout_sec=None):  # type: ignore[override]
        self.calls.append((method, path, payload))
        return {"ok": True, "safe_to_accept_users": False, "blockers": ["capacity_full"]}


class BootstrapNodeTests(unittest.TestCase):
    def test_cli_parse_accepts_one_command_surface(self) -> None:
        args = bootstrap_node.parse_args(
            [
                "--runner-id",
                "runner-win-02",
                "--runner-profile",
                "normal",
                "--expected-bot",
                "XAU-60",
                "--slots",
                "10",
                "--backend-url",
                "https://backend.example",
                "--redis-url",
                "redis://redis.example:6379/0",
                "--templates-root",
                r"C:\hethongspider\spider-windows\engineer\templates\exness",
                "--register",
                "--self-check",
                "--pretty",
            ]
        )

        self.assertEqual(args.runner_id, "runner-win-02")
        self.assertEqual(args.runner_profile, "normal")
        self.assertEqual(args.expected_bot, "XAU-60")
        self.assertEqual(args.slots, 10)
        self.assertTrue(args.register)
        self.assertTrue(args.self_check)
        self.assertTrue(args.pretty)

    def test_bootstrap_dry_run_output_and_artifact_do_not_leak_secrets(self) -> None:
        secrets = {
            "BACKEND_API_KEY": "backend-secret",
            "REDIS_URL": "redis://:redis-secret@redis.example:6379/0",
            "MT5_PASSWORD": "mt5-secret",
        }
        with runner_test_env(max_slots=2, extra_env={**secrets, "BACKEND_URL": "https://backend.example"}):
            with patch("runner.tools.bootstrap_node.load_env", lambda: None), patch(
                "runner.tools.bootstrap_node._git_commit", lambda _root: "a1ca650"
            ):
                out = io.StringIO()
                with redirect_stdout(out):
                    code = bootstrap_node.main(
                        [
                            "--runner-id",
                            "runner-win-02",
                            "--runner-profile",
                            "normal",
                            "--expected-bot",
                            "XAU-60",
                            "--slots",
                            "2",
                            "--pretty",
                        ]
                    )
                output = out.getvalue()
                summary = json.loads(output)
                artifact_text = Path(summary["artifact_path"]).read_text(encoding="utf-8")

        self.assertEqual(code, 0)
        for secret in ("backend-secret", "redis-secret", "mt5-secret"):
            self.assertNotIn(secret, output)
        for secret in ("backend-secret", "redis-secret", "mt5-secret"):
            self.assertNotIn(secret, artifact_text)
        self.assertIn("redis://:***@redis.example:6379/0", artifact_text)

    def test_readiness_client_uses_system_path_and_backend_auth_header(self) -> None:
        client = CaptureReadinessClient()

        response = client.fetch_runner_readiness("runner win/02", expected_bot="XAU-60")

        self.assertEqual(response["ok"], True)
        self.assertEqual(
            client.calls,
            [
                (
                    "GET",
                    "/api/v2/system/runner-readiness/runner%20win%2F02?expected_bot=XAU-60",
                    None,
                )
            ],
        )
        headers = client._headers()
        self.assertEqual(headers["X-Backend-Api-Key"], "backend-secret")
        self.assertEqual(headers["Authorization"], "Bearer backend-secret")

    def test_bot_catalog_summary_accepts_linux_readiness_bot_codes(self) -> None:
        summary = bootstrap_node._bot_catalog_summary(
            {
                "bot_catalog": {
                    "expected_bot": "XAU-60",
                    "available": True,
                    "bot_codes": ["XAU-60"],
                }
            },
            "XAU-60",
        )

        self.assertTrue(summary["available"])
        self.assertTrue(summary["expected_bot_available"])
        self.assertEqual(summary["count"], 1)

    def test_bot_catalog_summary_does_not_treat_expected_bot_as_available(self) -> None:
        summary = bootstrap_node._bot_catalog_summary(
            {
                "bot_catalog": {
                    "expected_bot": "XAU-60",
                    "available": False,
                    "bot_codes": [],
                }
            },
            "XAU-60",
        )

        self.assertTrue(summary["available"])
        self.assertFalse(summary["expected_bot_available"])
        self.assertEqual(summary["count"], 0)

    def test_write_artifact_scrubs_backend_redis_and_mt5_secrets(self) -> None:
        with TemporaryDirectory() as tmpdir:
            path, scrubbed = bootstrap_node.write_artifact(
                {
                    "BACKEND_API_KEY": "backend-secret",
                    "redis_url": "redis://:redis-secret@redis.example:6379/0",
                    "nested": {
                        "MT5_PASSWORD": "mt5-secret",
                        "Authorization": "Bearer auth-secret",
                        "message": "backend-secret redis-secret mt5-secret auth-secret",
                    },
                },
                Path(tmpdir),
                secrets=["backend-secret", "redis-secret", "mt5-secret", "auth-secret"],
            )

            text = path.read_text(encoding="utf-8")
            serialized = json.dumps(scrubbed)
            for secret in ("backend-secret", "redis-secret", "mt5-secret", "auth-secret"):
                self.assertNotIn(secret, text)
                self.assertNotIn(secret, serialized)
            self.assertIn("[REDACTED]", text)
            self.assertIn("redis://:***@redis.example:6379/0", text)


if __name__ == "__main__":
    unittest.main()
