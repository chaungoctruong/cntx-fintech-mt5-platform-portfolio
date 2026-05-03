from __future__ import annotations

import os
import subprocess
import threading
import time
import unittest
from contextlib import nullcontext
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from runner.app.interactive_verification_handoff import (
    list_pending_verification_requests,
    load_verification_request,
    write_verification_response,
)
from runner.app.shared.config import ensure_required_env, load_env
from runner.control_plane.client import LinuxBackendClient, hydrate_start_command, resolve_runner_command
from runner.control_plane.idempotency import FileBackedIdempotencyStore
from runner.control_plane.registration import RunnerRegistrationAgent, build_runner_registration_payload
from runner.control_plane.service import BackendIntegratedEventPublisher, RunnerControlPlaneService
from runner.control_plane.verification import (
    AccountVerifier,
    _classify_terminal_login_log,
    _read_terminal_log_since,
    _wait_for_terminal_login_log,
    _verification_mt5_init_lock,
    _verification_mt5_init_lock_path,
)
from runner.models.slot_contract import slot_storage_id
from runner.models.slot_runtime import SlotRuntimeRecord, SlotState
from runner.schemas.commands import CommandType
from runner.schemas.events import EventType, RunnerEvent
from tests.test_support import runner_test_env


class FakeBackendClient:
    def __init__(self, *, command_payload=None, package_payload=None, account_bundle=None) -> None:
        self.enabled = True
        self.command_payload = command_payload or {}
        self.package_payload = package_payload or {}
        self.account_bundle = account_bundle or {}
        self.deliveries: list[tuple[str, str, dict]] = []
        self.verification_results: list[dict] = []
        self.events: list[RunnerEvent] = []

    def fetch_command(self, command_id: str) -> dict:
        return dict(self.command_payload)

    def fetch_deployment_package(self, deployment_id: str) -> dict:
        return dict(self.package_payload)

    def fetch_account_bundle(self, account_id: str, **_kwargs) -> dict:
        return dict(self.account_bundle)

    def post_command_delivery(self, command_id: str, status: str, *, payload=None) -> dict:
        self.deliveries.append((command_id, status, dict(payload or {})))
        return {"ok": True}

    def post_account_verification_result(self, payload: dict) -> dict:
        self.verification_results.append(dict(payload))
        return {"ok": True}

    def post_event(self, event: RunnerEvent) -> dict:
        self.events.append(event)
        return {"ok": True}


class CaptureBackendClient(LinuxBackendClient):
    def __init__(self, env) -> None:
        super().__init__(env)
        self.calls: list[tuple[str, str, dict | None]] = []

    def _request(self, method: str, path: str, *, payload=None, timeout_sec=None):  # type: ignore[override]
        self.calls.append((method, path, payload))
        return {"ok": True}


class RetryBackendClient(FakeBackendClient):
    def __init__(self, *, fail_attempts: int = 1, **kwargs) -> None:
        super().__init__(**kwargs)
        self._fail_attempts = fail_attempts
        self.callback_attempts = 0

    def post_account_verification_result(self, payload: dict) -> dict:
        self.callback_attempts += 1
        if self.callback_attempts <= self._fail_attempts:
            raise RuntimeError("backend_callback_temporarily_unavailable")
        return super().post_account_verification_result(payload)


class RetryEventBackendClient(FakeBackendClient):
    def __init__(self, *, fail_attempts: int = 1, **kwargs) -> None:
        super().__init__(**kwargs)
        self._fail_attempts = fail_attempts
        self.event_attempts = 0

    def post_event(self, event: RunnerEvent) -> dict:
        self.event_attempts += 1
        if self.event_attempts <= self._fail_attempts:
            raise RuntimeError("backend_event_temporarily_unavailable")
        return super().post_event(event)


class SlowBundleBackendClient(FakeBackendClient):
    def __init__(self, *, delay_sec: float, **kwargs) -> None:
        super().__init__(**kwargs)
        self.delay_sec = float(delay_sec)
        self.fetch_timeouts: list[float] = []

    def fetch_account_bundle(self, account_id: str, **kwargs) -> dict:
        if kwargs.get("timeout_sec") is not None:
            self.fetch_timeouts.append(float(kwargs["timeout_sec"]))
        time.sleep(self.delay_sec)
        return dict(self.account_bundle)


class ReentrantVerificationBackend(FakeBackendClient):
    def __init__(self, **kwargs) -> None:
        super().__init__(**kwargs)
        self.service = None
        self.retry_results: list[int] = []
        self.callback_attempts = 0

    def post_account_verification_result(self, payload: dict) -> dict:
        self.callback_attempts += 1
        if self.service is not None:
            self.retry_results.append(self.service._retry_verification_callbacks_once())
        return super().post_account_verification_result(payload)


class FakeVerificationSlotManager:
    def __init__(self) -> None:
        self.records = {
            "slot_01": SlotRuntimeRecord(slot_id="slot_01", runner_id="test-node", runner_profile="normal", state=SlotState.READY),
            "slot_02": SlotRuntimeRecord(slot_id="slot_02", runner_id="test-node", runner_profile="normal", state=SlotState.READY),
            "slot_03": SlotRuntimeRecord(slot_id="slot_03", runner_id="test-node", runner_profile="normal", state=SlotState.READY),
        }
        self.begin_calls: list[tuple[str, str, str]] = []
        self.finish_calls: list[tuple[str, bool, str, str, str]] = []
        self.recover_calls: list[tuple[str, str, str]] = []

    def list_records(self):
        return [record.clone() for record in self.records.values()]

    def can_run_verification(self, slot_id: str, account_id: str = ""):
        record = self.records[slot_storage_id(slot_id)]
        if record.state == SlotState.VERIFYING:
            return False, "slot_busy:verifying"
        if record.state in {SlotState.DEGRADED, SlotState.BROKEN, SlotState.REBUILDING}:
            return False, f"slot_unhealthy:{record.state.value.lower()}"
        return True, "ok"

    def begin_verification(self, *, slot_id: str, account_id: str, trace_id: str = "", job_id: str = "", attempt: int = 0, terminal_path: str = ""):
        record = self.records[slot_storage_id(slot_id)]
        record.state = SlotState.VERIFYING
        record.terminal_path = terminal_path
        record.metadata.update(
            {
                "verification_job_id": str(job_id),
                "verification_account_id": str(account_id),
                "verification_trace_id": str(trace_id),
                "verification_status": "running",
                "verification_attempt": int(attempt or 0),
            }
        )
        self.begin_calls.append((slot_id, account_id, str(job_id)))
        return record.clone()

    def finish_verification(self, *, slot_id: str, success: bool, reason: str = "", error: str = "", failure_category: str = ""):
        record = self.records[slot_storage_id(slot_id)]
        record.state = SlotState.READY
        record.metadata.update(
            {
                "verification_status": "verified" if success else "failed",
                "verification_completed_at": time.time(),
            }
        )
        self.finish_calls.append((slot_id, bool(success), reason, error, str(failure_category or "")))
        return record.clone()

    def recover_verification(self, *, slot_id: str, job_id: str = "", reason: str = "", error: str = ""):
        record = self.records[slot_storage_id(slot_id)]
        if record.state != SlotState.VERIFYING:
            return None
        record.state = SlotState.READY
        record.metadata.update(
            {
                "verification_job_id": "",
                "verification_account_id": "",
                "verification_trace_id": "",
                "verification_status": "abandoned",
                "verification_completed_at": time.time(),
                "verification_recovered_reason": str(reason or ""),
            }
        )
        self.recover_calls.append((slot_id, str(job_id or ""), str(reason or "")))
        return record.clone()

    def request_verification_recovery(self, *, slot_id: str, job_id: str = "", account_id: str = "", trace_id: str = "", reason: str = "", error: str = ""):
        record = self.records[slot_storage_id(slot_id)]
        record.metadata["warm_guard_recovery_status"] = "REQUESTED"
        self.recover_calls.append((slot_id, str(job_id or ""), str(reason or "")))
        return record.clone()


class FakeManager:
    def __init__(self, *, result=None, exc: Exception | None = None, slot_manager=None) -> None:
        self.result = result
        self.exc = exc
        self.commands = []
        self.execution_adapter = SimpleNamespace(resolve_terminal_path=lambda slot_id: f"C:/mock/{slot_id}/terminal64.exe")
        self.slot_manager = slot_manager or FakeVerificationSlotManager()

    def submit_and_wait(self, command, *, timeout_sec=None):
        self.commands.append(command)
        if self.exc is not None:
            raise self.exc
        return self.result


class FakeVerifier:
    def __init__(self) -> None:
        self.received = []

    def verify(self, bundle: dict) -> dict:
        self.received.append(dict(bundle))
        return {
            "verified": True,
            "reason": "ok",
            "slot_id": "slot-01",
            "terminal_info": {"terminal_build": 4150, "account_mode": "real"},
        }


class AuthFailedVerifier:
    def verify(self, bundle: dict) -> dict:
        return {
            "verified": False,
            "reason": "login_returned_false",
            "slot_id": str(bundle.get("slot_id") or "slot-01"),
            "runner_id": str(bundle.get("runner_id") or "test-node"),
            "phase": "mt5_login_failed",
            "mt5_last_error": "-6:Terminal: Authorization failed",
            "terminal_info": {"terminal_build": 5800},
        }


class TimeoutVerifier:
    def verify(self, bundle: dict) -> dict:
        return {
            "verified": False,
            "reason": "verification_subprocess_timeout",
            "slot_id": str(bundle.get("slot_id") or "slot-01"),
            "runner_id": str(bundle.get("runner_id") or "test-node"),
            "phase": "verification_subprocess_timeout",
            "subprocess_timeout_sec": bundle.get("verification_subprocess_timeout_sec", 10),
            "terminal_info": {"terminal_build": 5800},
        }


class TerminalLogTimeoutVerifier:
    def verify(self, bundle: dict) -> dict:
        return {
            "verified": False,
            "reason": "terminal_log_verification_timeout",
            "slot_id": str(bundle.get("slot_id") or "slot-01"),
            "runner_id": str(bundle.get("runner_id") or "test-node"),
            "phase": "terminal_log_verification_timeout",
            "terminal_running": True,
            "terminal_log_elapsed_ms": 20094,
            "terminal_info": {"terminal_build": 5800},
        }


class TerminalInitializeFailedVerifier:
    def verify(self, bundle: dict) -> dict:
        return {
            "verified": False,
            "reason": "terminal_initialize_failed:-10001:IPC send failed",
            "slot_id": str(bundle.get("slot_id") or "slot-01"),
            "runner_id": str(bundle.get("runner_id") or "test-node"),
            "phase": "mt5_initialize_failed",
            "mt5_last_error": "-10001:IPC send failed",
            "terminal_running": False,
            "terminal_info": {"terminal_build": 5800},
        }


class SlowVerificationSlotManager(FakeVerificationSlotManager):
    def __init__(self) -> None:
        super().__init__()
        self.finish_started = threading.Event()
        self.finish_release = threading.Event()

    def finish_verification(self, *, slot_id: str, success: bool, reason: str = "", error: str = "", failure_category: str = ""):
        self.finish_started.set()
        self.finish_release.wait(timeout=2.0)
        return super().finish_verification(
            slot_id=slot_id,
            success=success,
            reason=reason,
            error=error,
            failure_category=failure_category,
        )


class RaisingVerificationSlotManager(FakeVerificationSlotManager):
    def finish_verification(self, *, slot_id: str, success: bool, reason: str = "", error: str = "", failure_category: str = ""):
        raise RuntimeError("cleanup_reconcile_failed_for_test")


class CoordinatedVerifier:
    def __init__(self) -> None:
        self.started: list[tuple[str, str]] = []
        self.finished: list[tuple[str, str]] = []
        self._gate = threading.Event()

    def release(self) -> None:
        self._gate.set()

    def verify(self, bundle: dict) -> dict:
        account_id = str(bundle.get("account_id") or bundle.get("account", {}).get("account_id") or "")
        slot_id = str(bundle.get("slot_id") or bundle.get("sticky_binding", {}).get("slot_id") or "")
        self.started.append((slot_id, account_id))
        if account_id == "101":
            self._gate.wait(timeout=5)
        self.finished.append((slot_id, account_id))
        return {
            "verified": True,
            "reason": "ok",
            "slot_id": slot_id or "slot-01",
            "terminal_info": {"terminal_build": 4150, "account_mode": "real"},
        }


class FakeStreamPublisher:
    def __init__(self) -> None:
        self.events = []

    def publish(self, event: RunnerEvent) -> None:
        self.events.append(event)


class FakeInMemoryPublisher:
    def __init__(self) -> None:
        self.events: list[RunnerEvent] = []

    def publish(self, event: RunnerEvent) -> None:
        self.events.append(event)


class BlockingPublisher:
    def __init__(self) -> None:
        self.events: list[RunnerEvent] = []
        self.started = threading.Event()
        self.release = threading.Event()

    def publish(self, event: RunnerEvent) -> None:
        self.started.set()
        self.release.wait(timeout=2.0)
        self.events.append(event)


class FakeRedisQueueCleanup:
    def __init__(self) -> None:
        self.deleted: list[tuple[str, str]] = []

    def xdel(self, key: str, message_id: str) -> int:
        self.deleted.append((str(key), str(message_id)))
        return 1


def linux_command_row() -> dict:
    return {
        "id": 17,
        "command_id": "cmd-start-001",
        "command_type": "START_BOT",
        "account_id": 101,
        "deployment_id": 9001,
        "bot_id": "ema_smc",
        "runner_id": "runner-win-01",
        "slot_id": "slot-01",
        "priority": 50,
        "payload_json": {
            "account_id": 101,
            "broker": "exness",
            "server": "Exness-MT5Real8",
            "login": "50123456",
            "bot_name": "ema_smc",
            "bot_version": "1.0.0",
            "runtime_entry": "main.py",
            "profile_class": "normal",
            "resource_hints": {"cpu": "light"},
            "config": {"risk": "low"},
            "sticky_reused": False,
        },
        "delivery_status": "queued",
        "trace_id": "trace-start-001",
    }


def linux_package_response() -> dict:
    return {
        "deployment_id": 9001,
        "account_id": 101,
        "trace_id": "trace-start-001",
        "account": {
            "account_id": 101,
            "broker": "exness",
            "server": "Exness-MT5Real8",
            "login": "50123456",
            "password": "DummyPass!2026",
        },
        "binding": {
            "runner_id": "runner-win-01",
            "slot_id": "slot-01",
            "binding_state": "active",
        },
        "deployment": {
            "deployment_id": 9001,
            "bot_code": "ema_smc",
            "bot_name": "ema_smc",
            "profile_class": "normal",
            "config": {"risk": "low"},
            "trace_id": "trace-start-001",
        },
        "bot": {
            "bot_id": "ema_smc",
            "bot_name": "ema_smc",
            "language": "python",
            "version": "1.0.0",
            "profile_class": "normal",
            "runtime_entry": "main.py",
            "strategy_tags": ["ema", "smc"],
            "resource_hints": {"cpu": "light"},
            "default_config_path": "config/default.json",
            "runtime_env": {"PYTHONPATH": "bot"},
            "checksum": "abc123",
            "source_path": "/repo/bot-trading/ema_smc",
        },
    }


class ControlPlaneIntegrationTests(unittest.TestCase):
    def test_build_runner_registration_payload_uses_full_slot_inventory(self) -> None:
        with runner_test_env(max_slots=3, extra_env={"NODE_ID": "runner-win-01"}) as (env, root):
            records = [
                SlotRuntimeRecord(
                    slot_id="slot_01",
                    runner_id=env.node_id,
                    runner_profile="normal",
                    state=SlotState.READY,
                    sticky_account_id="1",
                    updated_at=1234.5,
                ),
                SlotRuntimeRecord(
                    slot_id="slot_02",
                    runner_id=env.node_id,
                    runner_profile="normal",
                    state=SlotState.ACTIVE,
                ),
            ]
            payload = build_runner_registration_payload(
                env=env,
                runner_id=env.node_id,
                runner_profile="normal",
                records=records,
                scale_vps={"accepting_new_accounts": True},
            )

            self.assertEqual(payload["runner_id"], "runner-win-01")
            self.assertEqual(payload["max_slots"], 3)
            self.assertEqual(len(payload["slots"]), 2)
            self.assertEqual(payload["slots"][0]["slot_id"], "slot-01")
            self.assertEqual(payload["slots"][0]["status"], "ready")
            self.assertIn("observed_at", payload["slots"][0]["metadata"])
            self.assertEqual(payload["slots"][0]["metadata"]["updated_at"], 1234.5)
            self.assertEqual(payload["slots"][0]["metadata"]["sticky_account_id"], "1")
            self.assertFalse(payload["slots"][0]["metadata"]["available_for_new_account"])
            self.assertNotIn("account_id", payload["slots"][0]["metadata"])

    def test_runner_registration_does_not_advertise_unprovisioned_free_slot_as_ready(self) -> None:
        with runner_test_env(max_slots=1, extra_env={"NODE_ID": "runner-win-01"}) as (env, _root):
            record = SlotRuntimeRecord(
                slot_id="slot_01",
                runner_id=env.node_id,
                runner_profile="normal",
                state=SlotState.WARM_IDLE,
                metadata={
                    "broker": "DBGMarkets",
                    "server": "DBGMarkets-Live",
                    "ipc_ready": False,
                },
            )

            payload = build_runner_registration_payload(
                env=env,
                runner_id=env.node_id,
                runner_profile="normal",
                records=[record],
                scale_vps={"accepting_new_accounts": True},
            )

            slot = payload["slots"][0]
            self.assertEqual(slot["status"], "degraded")
            self.assertFalse(slot["metadata"]["available_for_new_account"])
            self.assertFalse(slot["metadata"]["start_eligible"])
            self.assertEqual(slot["metadata"]["start_block_reason"], "slot_not_ipc_ready")
            self.assertEqual(slot["metadata"]["supported_runtime_adapters"], [])

    def test_build_runner_registration_payload_derives_supported_profiles_from_canonical_policy(self) -> None:
        with runner_test_env(max_slots=1, extra_env={"NODE_ID": "runner-win-01"}) as (env, _root):
            record = SlotRuntimeRecord(
                slot_id="slot_01",
                runner_id=env.node_id,
                runner_profile="normal",
                state=SlotState.READY,
            )

            light = build_runner_registration_payload(
                env=env,
                runner_id=env.node_id,
                runner_profile="light",
                records=[record],
                scale_vps={"accepting_new_accounts": True},
            )
            normal = build_runner_registration_payload(
                env=env,
                runner_id=env.node_id,
                runner_profile="normal",
                records=[record],
                scale_vps={"accepting_new_accounts": True},
            )
            heavy = build_runner_registration_payload(
                env=env,
                runner_id=env.node_id,
                runner_profile="heavy",
                records=[record],
                scale_vps={"accepting_new_accounts": True},
            )

            self.assertEqual(light["supported_profiles"], ["light"])
            self.assertEqual(light["slots"][0]["allowed_profile_classes"], ["light"])
            self.assertEqual(normal["supported_profiles"], ["light", "normal"])
            self.assertEqual(normal["slots"][0]["allowed_profile_classes"], ["light", "normal"])
            self.assertEqual(heavy["supported_profiles"], ["light", "normal", "heavy"])
            self.assertEqual(heavy["slots"][0]["allowed_profile_classes"], ["light", "normal", "heavy"])

    def test_build_runner_registration_payload_includes_version_metadata(self) -> None:
        from runner import _version as runner_version_module

        with runner_test_env(max_slots=1, extra_env={"NODE_ID": "runner-win-01"}) as (env, _root):
            record = SlotRuntimeRecord(
                slot_id="slot_01",
                runner_id=env.node_id,
                runner_profile="normal",
                state=SlotState.READY,
            )
            previous_env = {
                "RUNNER_VERSION": os.environ.get("RUNNER_VERSION"),
                "RUNNER_GIT_SHA": os.environ.get("RUNNER_GIT_SHA"),
                "RUNNER_BUILD_TIME": os.environ.get("RUNNER_BUILD_TIME"),
            }
            os.environ["RUNNER_VERSION"] = "1.2.3"
            os.environ["RUNNER_GIT_SHA"] = "deadbee"
            os.environ["RUNNER_BUILD_TIME"] = "2026-04-25T10:42:11Z"
            runner_version_module.reset_cache_for_tests()
            try:
                payload = build_runner_registration_payload(
                    env=env,
                    runner_id=env.node_id,
                    runner_profile="normal",
                    records=[record],
                    scale_vps={"accepting_new_accounts": True},
                )
                self.assertEqual(payload["version"]["runner_version"], "1.2.3")
                self.assertEqual(payload["version"]["runner_git_sha"], "deadbee")
                self.assertEqual(payload["version"]["runner_build_time"], "2026-04-25T10:42:11Z")
                self.assertEqual(payload["capabilities"]["runner_version"], "1.2.3")
                self.assertEqual(payload["capabilities"]["runner_git_sha"], "deadbee")
                self.assertEqual(payload["capabilities"]["runner_build_time"], "2026-04-25T10:42:11Z")
                self.assertIn("version:1.2.3", payload["capability_tags"])
            finally:
                for key, original in previous_env.items():
                    if original is None:
                        os.environ.pop(key, None)
                    else:
                        os.environ[key] = original
                runner_version_module.reset_cache_for_tests()

    def test_registration_agent_posts_only_when_signature_changes(self) -> None:
        with runner_test_env(
            max_slots=2,
            extra_env={
                "NODE_ID": "runner-win-01",
                "BACKEND_URL": "https://example.test",
            },
        ) as (env, root):
            backend = CaptureBackendClient(env)
            record = SlotRuntimeRecord(
                slot_id="slot_01",
                runner_id=env.node_id,
                runner_profile="normal",
                state=SlotState.READY,
                updated_at=1234.5,
            )
            slot_manager = SimpleNamespace(
                list_records=lambda: [record],
                metrics_snapshot=lambda: {"scale_vps": {"accepting_new_accounts": True}},
            )
            agent = RunnerRegistrationAgent(
                env,
                backend,
                slot_manager,
                runner_id=env.node_id,
                runner_profile="normal",
                interval_sec=999,
            )

            first = agent.sync_once(force=True)
            second = agent.sync_once()

            self.assertEqual(first, {"ok": True})
            self.assertIsNone(second)
            self.assertEqual(
                [path for method, path, _ in backend.calls],
                ["/api/v2/runner/register"],
            )

    def test_resolve_runner_command_translates_linux_command_row(self) -> None:
        command = resolve_runner_command(linux_command_row())

        self.assertEqual(command.command_type, CommandType.START_BOT)
        self.assertEqual(command.account_id, "101")
        self.assertEqual(command.runner_id, "runner-win-01")
        self.assertEqual(command.slot_id, "slot-01")
        self.assertEqual(command.bot.bot_name, "ema_smc")
        self.assertEqual(command.bot.entrypoint, "main.py")

    def test_hydrate_start_command_maps_linux_package_shape(self) -> None:
        base = resolve_runner_command(linux_command_row())
        hydrated = hydrate_start_command(base, linux_package_response())

        self.assertEqual(hydrated.account.password, "DummyPass!2026")
        self.assertEqual(hydrated.account.server, "Exness-MT5Real8")
        self.assertEqual(hydrated.bot.config_path, "config/default.json")
        self.assertEqual(hydrated.broker_metadata["binding_state"], "active")

    def test_hydrate_start_command_rejects_package_slot_conflict_with_queue_slot(self) -> None:
        row = linux_command_row()
        row["slot_id"] = "slot-06"
        base = resolve_runner_command(row)
        package = linux_package_response()
        package["binding"] = dict(package["binding"], slot_id="slot-02")
        package["deployment"] = dict(package["deployment"], slot_id="slot-02")

        with self.assertRaisesRegex(RuntimeError, "command_slot_mismatch"):
            hydrate_start_command(base, package)

    def test_hydrate_start_command_preserves_command_resource_hints_when_package_empty(self) -> None:
        base = resolve_runner_command(linux_command_row())
        package = linux_package_response()
        package["bot"] = dict(package["bot"])
        package["bot"]["resource_hints"] = {}

        hydrated = hydrate_start_command(base, package)

        self.assertEqual(hydrated.bot.resource_hints, {"cpu": "light"})

    def test_start_bot_hydrates_package_and_updates_delivery(self) -> None:
        with runner_test_env(
            extra_env={"NODE_ID": "runner-win-01", "RUNNER_VERIFICATION_LOG_FAST_PATH_ENABLED": "0"}
        ) as (env, root):
            result = SimpleNamespace(
                record=SlotRuntimeRecord(
                    slot_id="slot-01",
                    runner_id=env.node_id,
                    runner_profile="normal",
                    state=SlotState.ACTIVE,
                )
            )
            backend = FakeBackendClient(package_payload=linux_package_response())
            manager = FakeManager(result=result)
            service = RunnerControlPlaneService(env, manager, backend_client=backend)

            response = service.handle_command_message(linux_command_row())

            self.assertEqual(response.status, "acknowledged")
            self.assertEqual(len(manager.commands), 1)
            self.assertEqual(manager.commands[0].account.password, "DummyPass!2026")
            self.assertEqual([status for _, status, _ in backend.deliveries], ["dispatched", "acknowledged"])

    def test_duplicate_command_id_does_not_reexecute(self) -> None:
        with runner_test_env(
            extra_env={"NODE_ID": "runner-win-01", "RUNNER_VERIFICATION_LOG_FAST_PATH_ENABLED": "0"}
        ) as (env, root):
            backend = FakeBackendClient(package_payload=linux_package_response())
            manager = FakeManager(
                result=SimpleNamespace(
                    record=SlotRuntimeRecord(
                        slot_id="slot-01",
                        runner_id=env.node_id,
                        runner_profile="normal",
                        state=SlotState.ACTIVE,
                    )
                )
            )
            service = RunnerControlPlaneService(env, manager, backend_client=backend)

            service.handle_command_message(linux_command_row())
            duplicate = service.handle_command_message(linux_command_row())

            self.assertEqual(len(manager.commands), 1)
            self.assertEqual(duplicate.status, "acknowledged")
            self.assertTrue(bool(backend.deliveries[-1][2]["duplicate"]))

    def test_duplicate_command_replays_original_acknowledged_payload_shape(self) -> None:
        with runner_test_env(extra_env={"NODE_ID": "runner-win-01"}) as (env, _root):
            backend = FakeBackendClient(package_payload=linux_package_response())
            result = SimpleNamespace(
                record=SlotRuntimeRecord(
                    slot_id="slot_01",
                    runner_id=env.node_id,
                    runner_profile="normal",
                    state=SlotState.ACTIVE,
                )
            )
            manager = FakeManager(result=result)
            service = RunnerControlPlaneService(env, manager, backend_client=backend)

            first = service.handle_command_message(linux_command_row())
            duplicate = service.handle_command_message(linux_command_row())

            self.assertEqual(first.status, "acknowledged")
            self.assertEqual(duplicate.status, "acknowledged")
            self.assertEqual(len(manager.commands), 1)
            self.assertTrue(bool(duplicate.payload["duplicate"]))
            self.assertEqual(duplicate.payload["slot_id"], "slot-01")
            self.assertEqual(duplicate.payload["state"], "allocated")
            self.assertEqual(duplicate.payload["runner_state"], "ACTIVE")

    def test_command_can_be_resolved_from_backend_by_command_id(self) -> None:
        with runner_test_env(
            extra_env={"NODE_ID": "runner-win-01", "RUNNER_VERIFICATION_LOG_FAST_PATH_ENABLED": "0"}
        ) as (env, root):
            backend = FakeBackendClient(command_payload=linux_command_row(), package_payload=linux_package_response())
            manager = FakeManager(
                result=SimpleNamespace(
                    record=SlotRuntimeRecord(
                        slot_id="slot-04",
                        runner_id=env.node_id,
                        runner_profile="normal",
                        state=SlotState.ACTIVE,
                    )
                )
            )
            service = RunnerControlPlaneService(env, manager, backend_client=backend)

            response = service.handle_command_message({"command_id": "cmd-start-001"})

            self.assertEqual(response.status, "acknowledged")
            self.assertEqual(len(manager.commands), 1)
            self.assertEqual(manager.commands[0].command_id, "cmd-start-001")

    def test_failed_command_marks_delivery_failed_and_emits_reject(self) -> None:
        with runner_test_env(extra_env={"NODE_ID": "runner-win-01"}) as (env, root):
            backend = FakeBackendClient(package_payload=linux_package_response())
            publisher = FakeInMemoryPublisher()
            manager = FakeManager(exc=RuntimeError("spawn_worker_failed"))
            service = RunnerControlPlaneService(env, manager, backend_client=backend, publisher=publisher)

            response = service.handle_command_message(linux_command_row())

            self.assertEqual(response.status, "failed")
            self.assertEqual([status for _, status, _ in backend.deliveries], ["dispatched", "failed"])
            self.assertTrue(any(event.event_type == EventType.COMMAND_REJECTED for event in publisher.events))

    def test_verification_fetches_bundle_and_posts_linux_contract_result(self) -> None:
        with runner_test_env() as (env, root):
            backend = FakeBackendClient(
                account_bundle={
                    "account_id": 101,
                    "broker": "exness",
                    "server": "Exness-MT5Real8",
                    "login": "50123456",
                    "password": "DummyPass!2026",
                    "sticky_binding": {"runner_id": "runner-win-01", "slot_id": "slot-01"},
                }
            )
            verifier = FakeVerifier()
            manager = FakeManager()
            service = RunnerControlPlaneService(env, manager, backend_client=backend, verifier=verifier)

            result = service.handle_verification_message(
                {
                    "account_id": "101",
                    "job_id": 501,
                    "runner_id": "runner-win-01",
                    "slot_id": "slot-01",
                    "trace_id": "trace-verify-501",
                }
            )

            self.assertTrue(result["ok"])
            self.assertEqual(result["job_id"], 501)
            self.assertEqual(result["account_id"], 101)
            self.assertEqual(result["trace_id"], "trace-verify-501")
            self.assertEqual(result["slot_id"], "slot-01")
            callback = backend.verification_results[-1]
            self.assertEqual(callback["job_id"], 501)
            self.assertEqual(callback["account_id"], 101)
            self.assertEqual(callback["trace_id"], "trace-verify-501")
            self.assertTrue(callback["completed"])
            self.assertIn("terminal_info", callback["payload"])
            self.assertNotIn("password", callback)
            self.assertNotIn("password", callback["payload"])
            self.assertNotIn("login", callback["payload"])
            record = service._verification_store.get("501")
            self.assertTrue(record["completed"])
            self.assertGreaterEqual(record["callback_http_ms"], 0)
            self.assertGreater(record["callback_done_at"], 0)
            self.assertEqual(manager.slot_manager.begin_calls[-1], ("slot-01", "101", "501"))
            service._join_verification_cleanup_for_tests()
            self.assertEqual(manager.slot_manager.finish_calls[-1][0], "slot-01")

    def test_verification_callback_not_blocked_by_slot_cleanup(self) -> None:
        with runner_test_env() as (env, root):
            slot_manager = SlowVerificationSlotManager()
            manager = FakeManager(slot_manager=slot_manager)
            backend = FakeBackendClient(
                account_bundle={
                    "account_id": 101,
                    "broker": "exness",
                    "server": "Exness-MT5Real8",
                    "login": "50123456",
                    "password": "DummyPass!2026",
                    "sticky_binding": {"runner_id": env.node_id, "slot_id": "slot-01"},
                }
            )
            service = RunnerControlPlaneService(env, manager, backend_client=backend, verifier=FakeVerifier())

            result = service.handle_verification_message(
                {"account_id": "101", "job_id": 502, "runner_id": env.node_id, "slot_id": "slot-01"}
            )

            self.assertTrue(result["completed"])
            self.assertEqual(backend.verification_results[-1]["job_id"], 502)
            self.assertTrue(slot_manager.finish_started.wait(timeout=1.0))
            self.assertEqual(slot_manager.finish_calls, [])
            slot_manager.finish_release.set()
            service._join_verification_cleanup_for_tests()
            self.assertEqual(slot_manager.finish_calls[-1][0], "slot-01")

    def test_verification_auth_failed_callback_does_not_degrade_slot(self) -> None:
        with runner_test_env() as (env, root):
            manager = FakeManager()
            backend = FakeBackendClient(
                account_bundle={
                    "account_id": 101,
                    "broker": "exness",
                    "server": "Exness-MT5Real8",
                    "login": "50123456",
                    "password": "DummyPass!2026",
                    "sticky_binding": {"runner_id": env.node_id, "slot_id": "slot-01"},
                }
            )
            service = RunnerControlPlaneService(env, manager, backend_client=backend, verifier=AuthFailedVerifier())

            result = service.handle_verification_message(
                {
                    "account_id": "101",
                    "job_id": 503,
                    "runner_id": env.node_id,
                    "slot_id": "slot-01",
                    "trace_id": "trace-verify-503",
                }
            )
            service._join_verification_cleanup_for_tests()

            self.assertFalse(result["ok"])
            self.assertEqual(result["error_text"], "login_returned_false")
            callback = backend.verification_results[-1]
            self.assertEqual(callback["account_id"], 101)
            self.assertEqual(callback["trace_id"], "trace-verify-503")
            self.assertEqual(callback["error_text"], "login_returned_false")
            payload = callback["payload"]
            self.assertEqual(payload["error_code"], "INVALID_CREDENTIALS")
            self.assertFalse(payload["retryable"])
            self.assertEqual(payload["failure_kind"], "credential")
            self.assertEqual(payload["user_message_key"], "mt5_invalid_credentials")
            self.assertEqual(manager.slot_manager.finish_calls[-1][4], "credential_failure")
            self.assertEqual(manager.slot_manager.records["slot_01"].state, SlotState.READY)

    def test_template_first_verification_does_not_lock_runtime_slot(self) -> None:
        with runner_test_env(extra_env={"RUNNER_VERIFICATION_USE_TEMPLATE": "1"}) as (env, root):
            manager = FakeManager()
            backend = FakeBackendClient(
                account_bundle={
                    "account_id": 101,
                    "broker": "exness",
                    "server": "Exness-MT5Trial17",
                    "login": "463298561",
                    "password": "DummyPass!2026",
                }
            )
            verifier = TemplateVerifier()
            service = RunnerControlPlaneService(env, manager, backend_client=backend, verifier=verifier)

            result = service.handle_verification_message(
                {
                    "account_id": "101",
                    "job_id": 510,
                    "runner_id": env.node_id,
                    "trace_id": "trace-template-510",
                    "payload": {"slot_id": "slot-01"},
                }
            )
            service._join_verification_cleanup_for_tests()

            self.assertTrue(result["ok"])
            self.assertEqual(result["slot_id"], "slot-01")
            self.assertEqual(verifier.received[-1]["slot_id"], "template")
            self.assertEqual(backend.verification_results[-1]["slot_id"], "slot-01")
            self.assertEqual(backend.verification_results[-1]["payload"]["verification_slot_id"], "template")
            self.assertEqual(backend.verification_results[-1]["payload"]["template_slot_id"], "template")
            self.assertEqual(manager.slot_manager.begin_calls, [])
            self.assertEqual(manager.slot_manager.finish_calls, [])

    def test_verification_cleanup_failure_does_not_delay_callback(self) -> None:
        with runner_test_env() as (env, root):
            manager = FakeManager(slot_manager=RaisingVerificationSlotManager())
            backend = FakeBackendClient(
                account_bundle={
                    "account_id": 101,
                    "broker": "exness",
                    "server": "Exness-MT5Real8",
                    "login": "50123456",
                    "password": "DummyPass!2026",
                    "sticky_binding": {"runner_id": env.node_id, "slot_id": "slot-01"},
                }
            )
            service = RunnerControlPlaneService(env, manager, backend_client=backend, verifier=AuthFailedVerifier())

            with self.assertLogs("runner.control_plane", level="WARNING") as captured:
                result = service.handle_verification_message(
                    {"account_id": "101", "job_id": 504, "runner_id": env.node_id, "slot_id": "slot-01"}
                )
                self.assertFalse(result["ok"])
                self.assertEqual(backend.verification_results[-1]["job_id"], 504)
                service._join_verification_cleanup_for_tests()

            self.assertTrue(any("post-callback cleanup failed" in line for line in captured.output))

    def test_verification_hard_cap_fails_before_terminal_when_prework_exhausts_budget(self) -> None:
        with runner_test_env(
            extra_env={
                "RUNNER_VERIFICATION_HARD_CAP_SEC": "1",
                "RUNNER_VERIFICATION_BUNDLE_FETCH_TIMEOUT_SEC": "0.5",
            }
        ) as (env, root):
            env.verification_hard_cap_sec = 1.0
            backend = SlowBundleBackendClient(
                delay_sec=1.1,
                account_bundle={
                    "account_id": 101,
                    "broker": "exness",
                    "server": "Exness-MT5Real8",
                    "login": "50123456",
                    "password": "DummyPass!2026",
                    "sticky_binding": {"runner_id": env.node_id, "slot_id": "slot-01"},
                },
            )
            verifier = FakeVerifier()
            service = RunnerControlPlaneService(env, FakeManager(), backend_client=backend, verifier=verifier)

            started = time.monotonic()
            result = service.handle_verification_message(
                {"account_id": "101", "job_id": 505, "runner_id": env.node_id, "slot_id": "slot-01"}
            )
            elapsed = time.monotonic() - started
            service._join_verification_cleanup_for_tests()

            self.assertFalse(result["ok"])
            self.assertIn("verification_hard_timeout", result["error_text"])
            self.assertEqual(verifier.received, [])
            self.assertLess(elapsed, 2.5)
            record = service._verification_store.get("505")
            self.assertEqual(record["status"], "completed")
            self.assertGreaterEqual(record["callback_http_ms"], 0)
            self.assertGreater(record["completed_at"], 0)
            self.assertEqual(record["last_error"], result["error_text"])
            self.assertTrue(backend.fetch_timeouts)
            self.assertLessEqual(backend.fetch_timeouts[-1], 0.5)

    def test_verification_timeout_callbacks_final_and_requests_slot_recovery(self) -> None:
        with runner_test_env() as (env, root):
            manager = FakeManager()
            backend = FakeBackendClient(
                account_bundle={
                    "account_id": 101,
                    "broker": "exness",
                    "server": "Exness-MT5Real8",
                    "login": "50123456",
                    "password": "DummyPass!2026",
                    "sticky_binding": {"runner_id": env.node_id, "slot_id": "slot-01"},
                }
            )
            service = RunnerControlPlaneService(env, manager, backend_client=backend, verifier=TimeoutVerifier())

            result = service.handle_verification_message(
                {"account_id": "101", "job_id": 506, "runner_id": env.node_id, "slot_id": "slot-01"}
            )
            service._join_verification_cleanup_for_tests()

            self.assertFalse(result["ok"])
            self.assertEqual(result["error_text"], "verification_subprocess_timeout")
            record = service._verification_store.get("506")
            self.assertEqual(record["status"], "completed")
            self.assertEqual(record["last_error"], "verification_subprocess_timeout")
            self.assertGreaterEqual(record["callback_http_ms"], 0)
            self.assertGreater(record["callback_done_at"], 0)
            self.assertGreater(record["completed_at"], 0)
            payload = backend.verification_results[-1]["payload"]
            self.assertEqual(payload["error_code"], "TRANSIENT_MT5")
            self.assertTrue(payload["retryable"])
            self.assertEqual(payload["failure_kind"], "mt5_temporary_unavailable")
            self.assertEqual(payload["user_message_key"], "mt5_temporary_unavailable")
            self.assertIn(("slot-01", "506", "verification_subprocess_timeout"), manager.slot_manager.recover_calls)

    def test_terminal_log_verification_timeout_callbacks_retryable_without_slot_recovery(self) -> None:
        with runner_test_env() as (env, root):
            slot_manager = FakeVerificationSlotManager()
            manager = FakeManager(slot_manager=slot_manager)
            backend = FakeBackendClient(
                account_bundle={
                    "account_id": 101,
                    "broker": "exness",
                    "server": "Exness-MT5Real8",
                    "login": "50123456",
                    "password": "DummyPass!2026",
                    "sticky_binding": {"runner_id": env.node_id, "slot_id": "slot-03"},
                }
            )
            service = RunnerControlPlaneService(env, manager, backend_client=backend, verifier=TerminalLogTimeoutVerifier())

            result = service.handle_verification_message(
                {"account_id": "101", "job_id": 507, "runner_id": env.node_id, "slot_id": "slot-03"}
            )
            service._join_verification_cleanup_for_tests()

            self.assertFalse(result["ok"])
            self.assertEqual(result["error_text"], "terminal_log_verification_timeout")
            payload = backend.verification_results[-1]["payload"]
            self.assertEqual(payload["error_code"], "TERMINAL_LOG_TIMEOUT")
            self.assertEqual(payload["failure_kind"], "terminal_log_timeout")
            self.assertTrue(payload["retryable"])
            self.assertEqual(slot_manager.finish_calls[-1], ("slot-03", False, "terminal_log_verification_timeout", "terminal_log_verification_timeout", "mt5_failure"))
            self.assertEqual(slot_manager.recover_calls, [])

    def test_interactive_terminal_log_timeout_clears_pending_verification_requests(self) -> None:
        with runner_test_env(extra_env={"RUNNER_INTERACTIVE_VERIFICATION_HANDOFF_ENABLED": "1"}) as (env, root):
            manager = FakeManager()
            backend = FakeBackendClient(
                account_bundle={
                    "account_id": 101,
                    "broker": "exness",
                    "server": "Exness-MT5Real8",
                    "login": "50123456",
                    "password": "DummyPass!2026",
                    "sticky_binding": {"runner_id": env.node_id, "slot_id": "slot-03"},
                }
            )
            service = RunnerControlPlaneService(env, manager, backend_client=backend, verifier=FakeVerifier())
            result_holder: dict[str, dict] = {}

            def _run() -> None:
                result_holder["result"] = service.handle_verification_message(
                    {"account_id": "101", "job_id": 508, "runner_id": env.node_id, "slot_id": "slot-03"}
                )

            thread = threading.Thread(target=_run)
            thread.start()
            deadline = time.time() + 5.0
            while time.time() < deadline and not load_verification_request(env, "508"):
                time.sleep(0.02)
            self.assertTrue(load_verification_request(env, "508"))
            write_verification_response(
                env,
                "508",
                accepted=True,
                result={
                    "verified": False,
                    "reason": "terminal_log_verification_timeout",
                    "slot_id": "slot-03",
                    "runner_id": env.node_id,
                    "phase": "terminal_log_verification_timeout",
                    "terminal_running": True,
                    "terminal_log_elapsed_ms": 20094,
                },
                current_session_id=2,
                target_session_id=2,
            )
            thread.join(timeout=5.0)
            service._join_verification_cleanup_for_tests()

            self.assertFalse(thread.is_alive())
            self.assertFalse(result_holder["result"]["ok"])
            self.assertEqual(result_holder["result"]["error_text"], "terminal_log_verification_timeout")
            self.assertEqual(list_pending_verification_requests(env), {})
            self.assertFalse(load_verification_request(env, "508"))
            self.assertFalse(any(env.interactive_verification_requests_dir().glob("*.json")))

    def test_terminal_unhealthy_verification_failure_requests_recovery_for_only_that_slot(self) -> None:
        with runner_test_env() as (env, root):
            slot_manager = FakeVerificationSlotManager()
            manager = FakeManager(slot_manager=slot_manager)
            backend = FakeBackendClient(
                account_bundle={
                    "account_id": 101,
                    "broker": "exness",
                    "server": "Exness-MT5Real8",
                    "login": "50123456",
                    "password": "DummyPass!2026",
                    "sticky_binding": {"runner_id": env.node_id, "slot_id": "slot-03"},
                }
            )
            service = RunnerControlPlaneService(env, manager, backend_client=backend, verifier=TerminalInitializeFailedVerifier())

            result = service.handle_verification_message(
                {"account_id": "101", "job_id": 509, "runner_id": env.node_id, "slot_id": "slot-03"}
            )
            service._join_verification_cleanup_for_tests()

            self.assertFalse(result["ok"])
            self.assertEqual([call[0] for call in slot_manager.recover_calls], ["slot-03"])
            self.assertEqual(slot_manager.finish_calls[-1][0], "slot-03")
            self.assertNotIn("slot-01", [call[0] for call in slot_manager.recover_calls])
            self.assertNotIn("slot-02", [call[0] for call in slot_manager.recover_calls])

    def test_verification_can_wait_for_interactive_handoff_result_without_calling_local_verifier(self) -> None:
        with runner_test_env(extra_env={"RUNNER_INTERACTIVE_VERIFICATION_HANDOFF_ENABLED": "1"}) as (env, root):
            backend = FakeBackendClient(
                account_bundle={
                    "account_id": 101,
                    "broker": "exness",
                    "server": "Exness-MT5Real8",
                    "login": "50123456",
                    "password": "DummyPass!2026",
                    "sticky_binding": {"runner_id": env.node_id, "slot_id": "slot-01"},
                }
            )
            verifier = FakeVerifier()
            manager = FakeManager()
            service = RunnerControlPlaneService(env, manager, backend_client=backend, verifier=verifier)

            def _respond() -> None:
                deadline = time.time() + 5.0
                while time.time() < deadline:
                    request = load_verification_request(env, "501")
                    if request:
                        write_verification_response(
                            env,
                            "501",
                            accepted=True,
                            result={
                                "verified": True,
                                "reason": "ok",
                                "slot_id": "slot-01",
                                "runner_id": env.node_id,
                                "terminal_info": {"terminal_build": 4150},
                            },
                            current_session_id=2,
                            target_session_id=2,
                        )
                        return
                    time.sleep(0.05)

            responder = threading.Thread(target=_respond, daemon=True)
            responder.start()
            with patch("runner.control_plane.service._policy_target_session_id", return_value=2):
                result = service.handle_verification_message(
                    {"account_id": "101", "job_id": 501, "runner_id": env.node_id, "slot_id": "slot-01"}
                )
            responder.join(timeout=1.0)

            self.assertTrue(result["ok"])
            self.assertEqual(verifier.received, [])
            self.assertEqual(backend.verification_results[-1]["job_id"], 501)
            service._join_verification_cleanup_for_tests()
            self.assertEqual(manager.slot_manager.finish_calls[-1][0], "slot-01")

    def test_verification_prefers_interactive_handoff_even_when_service_session_matches_target(self) -> None:
        with runner_test_env(extra_env={"RUNNER_INTERACTIVE_VERIFICATION_HANDOFF_ENABLED": "1"}) as (env, root):
            backend = FakeBackendClient(
                account_bundle={
                    "account_id": 101,
                    "broker": "exness",
                    "server": "Exness-MT5Real8",
                    "login": "50123456",
                    "password": "DummyPass!2026",
                    "sticky_binding": {"runner_id": env.node_id, "slot_id": "slot-01"},
                }
            )
            verifier = FakeVerifier()
            manager = FakeManager()
            service = RunnerControlPlaneService(env, manager, backend_client=backend, verifier=verifier)

            def _respond() -> None:
                deadline = time.time() + 5.0
                while time.time() < deadline:
                    request = load_verification_request(env, "777")
                    if request:
                        write_verification_response(
                            env,
                            "777",
                            accepted=True,
                            result={
                                "verified": True,
                                "reason": "ok",
                                "slot_id": "slot-01",
                                "runner_id": env.node_id,
                                "terminal_info": {"terminal_build": 4150},
                            },
                            current_session_id=2,
                            target_session_id=2,
                        )
                        return
                    time.sleep(0.05)

            responder = threading.Thread(target=_respond, daemon=True)
            responder.start()
            with patch("runner.control_plane.service._policy_target_session_id", return_value=2):
                result = service.handle_verification_message(
                    {"account_id": "101", "job_id": 777, "runner_id": env.node_id, "slot_id": "slot-01"}
                )
            responder.join(timeout=1.0)

            self.assertTrue(result["ok"])
            self.assertEqual(verifier.received, [])
            self.assertEqual(backend.verification_results[-1]["job_id"], 777)
            service._join_verification_cleanup_for_tests()
            self.assertEqual(manager.slot_manager.finish_calls[-1][0], "slot-01")

    def test_verification_callback_retry_persists_until_backend_accepts_result(self) -> None:
        with runner_test_env(extra_env={"RUNNER_VERIFICATION_CALLBACK_RETRY_SEC": "1"}) as (env, root):
            backend = RetryBackendClient(
                fail_attempts=1,
                account_bundle={
                    "account_id": 101,
                    "broker": "exness",
                    "server": "Exness-MT5Real8",
                    "login": "50123456",
                    "password": "DummyPass!2026",
                    "sticky_binding": {"runner_id": env.node_id, "slot_id": "slot-01"},
                },
            )
            service = RunnerControlPlaneService(env, FakeManager(), backend_client=backend, verifier=FakeVerifier())

            response = service.handle_verification_message(
                {"account_id": "101", "job_id": 501, "runner_id": env.node_id, "slot_id": "slot-01"}
            )
            record = service._verification_store.get("501")

            self.assertTrue(response["ok"])
            self.assertFalse(response["completed"])
            self.assertEqual(record["status"], "callback_pending")
            self.assertEqual(backend.callback_attempts, 1)

            time.sleep(1.1)
            retried = service._retry_verification_callbacks_once()
            completed = service._verification_store.get("501")

            self.assertEqual(retried, 1)
            self.assertEqual(completed["status"], "completed")
            self.assertEqual(backend.callback_attempts, 2)
            self.assertEqual(len(backend.verification_results), 1)
            self.assertTrue(backend.verification_results[-1]["completed"])
            self.assertTrue(completed["response"]["completed"])

    def test_verification_callback_guard_blocks_reentrant_retry_during_immediate_post(self) -> None:
        with runner_test_env(extra_env={"RUNNER_VERIFICATION_CALLBACK_RETRY_SEC": "1"}) as (env, root):
            backend = ReentrantVerificationBackend(
                account_bundle={
                    "account_id": 101,
                    "broker": "exness",
                    "server": "Exness-MT5Real8",
                    "login": "50123456",
                    "password": "DummyPass!2026",
                    "sticky_binding": {"runner_id": env.node_id, "slot_id": "slot-01"},
                },
            )
            service = RunnerControlPlaneService(env, FakeManager(), backend_client=backend, verifier=FakeVerifier())
            backend.service = service

            response = service.handle_verification_message(
                {"account_id": "101", "job_id": 501, "runner_id": env.node_id, "slot_id": "slot-01"}
            )
            record = service._verification_store.get("501")

            self.assertTrue(response["ok"])
            self.assertTrue(response["completed"])
            self.assertEqual(backend.retry_results, [0])
            self.assertEqual(backend.callback_attempts, 1)
            self.assertEqual(record["status"], "completed")

    def test_completed_local_verification_reuses_existing_response_without_rerun(self) -> None:
        with runner_test_env() as (env, root):
            backend = FakeBackendClient(
                account_bundle={
                    "account_id": 101,
                    "broker": "exness",
                    "server": "Exness-MT5Real8",
                    "login": "50123456",
                    "password": "DummyPass!2026",
                },
            )
            verifier = FakeVerifier()
            service = RunnerControlPlaneService(env, FakeManager(), backend_client=backend, verifier=verifier)
            service._verification_store.put(
                "501",
                {
                    "verification_job_id": 501,
                    "account_id": "101",
                    "slot_id": "slot-01",
                    "trace_id": "trace-501",
                    "status": "completed_local",
                    "response": {
                        "job_id": 501,
                        "ok": False,
                        "error_text": "terminal_initialize_failed:-10001:IPC send failed",
                        "runner_id": env.node_id,
                        "slot_id": "slot-01",
                        "payload": {"phase": "mt5_initialize_failed"},
                        "completed": False,
                    },
                    "next_callback_retry_at": time.time() + 60.0,
                },
            )

            result = service.handle_verification_message(
                {"account_id": "101", "job_id": 501, "runner_id": env.node_id, "slot_id": "slot-01"}
            )

            self.assertFalse(result["ok"])
            self.assertEqual(result["job_id"], 501)
            self.assertEqual(verifier.received, [])

    def test_queue_verification_message_deletes_consumed_stream_entry_after_local_persist(self) -> None:
        with runner_test_env() as (env, root):
            service = RunnerControlPlaneService(env, FakeManager(), backend_client=FakeBackendClient(), verifier=FakeVerifier())
            fake_redis = FakeRedisQueueCleanup()
            service._redis = fake_redis

            service._queue_verification_message(
                {
                    "job_id": 501,
                    "account_id": "101",
                    "runner_id": env.node_id,
                    "slot_id": "slot-01",
                    "trace_id": "trace-501",
                    "__runner_queue_stream_key__": env.runner_verification_queue_key,
                    "__runner_queue_stream_id__": "1776928539132-0",
                }
            )

            self.assertEqual(
                fake_redis.deleted,
                [(env.runner_verification_queue_key, "1776928539132-0")],
            )
            record = service._verification_store.get("501")
            self.assertIsNotNone(record)
            self.assertNotIn("__runner_queue_stream_key__", record["queue_payload"])
            self.assertNotIn("__runner_queue_stream_id__", record["queue_payload"])
            queued = list(service._verification_slot_queues[slot_storage_id("slot-01")])
            self.assertEqual(len(queued), 1)
            self.assertNotIn("__runner_queue_stream_key__", queued[0])
            self.assertNotIn("__runner_queue_stream_id__", queued[0])

    def test_verification_store_retries_transient_windows_rename_denial(self) -> None:
        with runner_test_env() as (env, root):
            backend = FakeBackendClient(
                account_bundle={
                    "account_id": 101,
                    "broker": "exness",
                    "server": "Exness-MT5Real8",
                    "login": "50123456",
                    "password": "DummyPass!2026",
                    "sticky_binding": {"runner_id": env.node_id, "slot_id": "slot-01"},
                },
            )
            service = RunnerControlPlaneService(env, FakeManager(), backend_client=backend, verifier=FakeVerifier())
            original_replace = service._verification_store._replace_path
            attempts = {"count": 0}

            def flaky_replace(source, target):
                attempts["count"] += 1
                if attempts["count"] == 1:
                    raise PermissionError(
                        5,
                        "Access is denied",
                        f"{source} -> {target}",
                    )
                return original_replace(source, target)

            with patch.object(service._verification_store, "_replace_path", side_effect=flaky_replace):
                result = service.handle_verification_message(
                    {"account_id": "101", "job_id": 501, "runner_id": env.node_id, "slot_id": "slot-01"}
                )

            self.assertTrue(result["ok"])
            self.assertTrue(result["completed"])
            self.assertGreaterEqual(attempts["count"], 2)
            self.assertEqual(service._verification_store.get("501")["status"], "completed")
            self.assertEqual(len(backend.verification_results), 1)

    def test_verification_status_merge_preserves_existing_fields(self) -> None:
        with runner_test_env() as (env, root):
            service = RunnerControlPlaneService(env, FakeManager(), backend_client=FakeBackendClient(), verifier=FakeVerifier())

            service._verification_status(
                "501",
                status="completed_local",
                response={"job_id": 501, "ok": False},
                callback_pending=True,
            )
            service._verification_status("501", callback_attempts=2, callback_error="temporary_failure")

            record = service._verification_store.get("501")
            self.assertEqual(record["status"], "completed_local")
            self.assertEqual(record["response"]["job_id"], 501)
            self.assertEqual(record["callback_attempts"], 2)
            self.assertEqual(record["callback_error"], "temporary_failure")
            self.assertTrue(record["callback_pending"])

    def test_restore_pending_verifications_requeues_inflight_job(self) -> None:
        with runner_test_env() as (env, root):
            backend = FakeBackendClient(
                account_bundle={
                    "account_id": 101,
                    "broker": "exness",
                    "server": "Exness-MT5Real8",
                    "login": "50123456",
                    "password": "DummyPass!2026",
                    "sticky_binding": {"runner_id": env.node_id, "slot_id": "slot-01"},
                },
            )
            service = RunnerControlPlaneService(env, FakeManager(), backend_client=backend, verifier=FakeVerifier())
            service._verification_store.put(
                "501",
                {
                    "verification_job_id": 501,
                    "account_id": "101",
                    "slot_id": "slot-01",
                    "trace_id": "trace-501",
                    "status": "received",
                    "queue_payload": {
                        "job_id": 501,
                        "account_id": "101",
                        "runner_id": env.node_id,
                        "slot_id": "slot-01",
                        "trace_id": "trace-501",
                    },
                    "verification_attempt": 1,
                },
            )

            service._restore_pending_verifications()
            launched = service._dispatch_pending_verifications()
            time.sleep(0.2)

            self.assertEqual(launched, 1)
            completed = service._verification_store.get("501")
            self.assertEqual(completed["status"], "completed")
            self.assertEqual(len(backend.verification_results), 1)

    def test_restore_pending_verifications_preserves_running_status_in_local_store(self) -> None:
        with runner_test_env() as (env, root):
            service = RunnerControlPlaneService(env, FakeManager(), backend_client=FakeBackendClient(), verifier=FakeVerifier())
            service._verification_store.put(
                "777",
                {
                    "verification_job_id": 777,
                    "account_id": "101",
                    "slot_id": "slot-02",
                    "trace_id": "trace-777",
                    "status": "running",
                    "started_at": 123.0,
                    "queue_payload": {
                        "job_id": 777,
                        "account_id": "101",
                        "runner_id": env.node_id,
                        "slot_id": "slot-02",
                        "trace_id": "trace-777",
                    },
                    "verification_attempt": 2,
                },
            )

            service._restore_pending_verifications()

            record = service._verification_store.get("777")
            self.assertEqual(record["status"], "running")
            self.assertTrue(record["restored"])
            self.assertGreater(float(record["restored_at"]), 0.0)
            queued = list(service._verification_slot_queues[slot_storage_id("slot-02")])
            self.assertEqual(len(queued), 1)
            self.assertEqual(str(queued[0]["job_id"]), "777")

    def test_verification_dispatch_serializes_per_slot_and_allows_other_slot_parallelism(self) -> None:
        with runner_test_env() as (env, root):
            backend = FakeBackendClient(
                account_bundle={
                    "account_id": 101,
                    "broker": "exness",
                    "server": "Exness-MT5Real8",
                    "login": "50123456",
                    "password": "DummyPass!2026",
                },
            )
            verifier = CoordinatedVerifier()
            service = RunnerControlPlaneService(env, FakeManager(), backend_client=backend, verifier=verifier)
            payloads = [
                {"job_id": 501, "account_id": "101", "runner_id": env.node_id, "slot_id": "slot-01", "trace_id": "trace-501"},
                {"job_id": 502, "account_id": "102", "runner_id": env.node_id, "slot_id": "slot-01", "trace_id": "trace-502"},
                {"job_id": 503, "account_id": "103", "runner_id": env.node_id, "slot_id": "slot-02", "trace_id": "trace-503"},
            ]
            for payload in payloads:
                service._queue_verification_message(payload)

            launched = service._dispatch_pending_verifications()
            time.sleep(0.25)

            self.assertEqual(launched, 2)
            self.assertCountEqual(verifier.started, [("slot-01", "101"), ("slot-02", "103")])

            verifier.release()
            time.sleep(0.25)
            launched_after_release = service._dispatch_pending_verifications()
            time.sleep(0.25)

            self.assertEqual(launched_after_release, 1)
            self.assertIn(("slot-01", "102"), verifier.finished)

    def test_verification_queue_runtime_log_publish_does_not_block_dispatch(self) -> None:
        with runner_test_env() as (env, root):
            backend = FakeBackendClient(
                account_bundle={
                    "account_id": 101,
                    "broker": "exness",
                    "server": "Exness-MT5Real8",
                    "login": "50123456",
                    "password": "DummyPass!2026",
                },
            )
            manager = FakeManager()
            publisher = BlockingPublisher()
            service = RunnerControlPlaneService(
                env,
                manager,
                backend_client=backend,
                verifier=FakeVerifier(),
                publisher=publisher,
            )
            payload = {"job_id": 504, "account_id": "101", "runner_id": env.node_id, "slot_id": "slot-01", "trace_id": "trace-504"}

            started_at = time.monotonic()
            service._queue_verification_message(payload)
            launched = service._dispatch_pending_verifications()
            elapsed = time.monotonic() - started_at

            try:
                self.assertEqual(launched, 1)
                self.assertLess(elapsed, 0.5)
                deadline = time.time() + 1.0
                while time.time() < deadline and not manager.slot_manager.begin_calls:
                    time.sleep(0.01)
                self.assertTrue(manager.slot_manager.begin_calls)
            finally:
                publisher.release.set()
                deadline = time.time() + 2.0
                while time.time() < deadline:
                    record = service._verification_store.get("504") or {}
                    with service._verification_lock:
                        busy = bool(service._verification_busy_slots)
                    if str(record.get("status") or "") == "completed" and not busy:
                        break
                    time.sleep(0.01)
                service._join_verification_log_threads_for_tests(timeout=2.0)
                service._join_verification_cleanup_for_tests(timeout=2.0)

    def test_verification_dispatch_rejects_non_transient_slot_policy_without_stranding_job(self) -> None:
        with runner_test_env() as (env, root):
            backend = FakeBackendClient()
            manager = FakeManager()

            def reject_reserved(slot_id: str, account_id: str = ""):
                return False, "slot_reserved_for_sticky_account"

            manager.slot_manager.can_run_verification = reject_reserved
            verifier = FakeVerifier()
            service = RunnerControlPlaneService(env, manager, backend_client=backend, verifier=verifier)
            payload = {
                "job_id": 501,
                "account_id": "101",
                "runner_id": env.node_id,
                "slot_id": "slot-01",
                "trace_id": "trace-501",
            }
            service._queue_verification_message(payload)

            launched = service._dispatch_pending_verifications()

            self.assertEqual(launched, 0)
            self.assertEqual(verifier.received, [])
            self.assertEqual(list(service._verification_slot_queues.get("slot_01", [])), [])
            record = service._verification_store.get("501")
            self.assertEqual(record["status"], "completed")
            self.assertEqual(record["dispatch_reject_reason"], "slot_reserved_for_sticky_account")
            self.assertEqual(len(backend.verification_results), 1)
            self.assertFalse(backend.verification_results[0]["ok"])
            self.assertEqual(backend.verification_results[0]["payload"]["phase"], "verification_dispatch_rejected")

    def test_verification_dispatch_rejects_foreign_sticky_slot_without_redirect(self) -> None:
        with runner_test_env() as (env, root):
            backend = FakeBackendClient(
                account_bundle={
                    "login": "463346219",
                    "server": "Exness-MT5Trial17",
                    "password": "DummyPass!2026",
                }
            )
            manager = FakeManager()

            def reject_only_selected_sticky_slot(slot_id: str, account_id: str = ""):
                if slot_storage_id(slot_id) == "slot_01":
                    return False, "slot_reserved_for_sticky_account"
                return True, "ok"

            manager.slot_manager.can_run_verification = reject_only_selected_sticky_slot

            class EchoSlotVerifier(FakeVerifier):
                def verify(self, bundle: dict) -> dict:
                    self.received.append(dict(bundle))
                    return {
                        "verified": True,
                        "reason": "ok",
                        "slot_id": str(bundle.get("slot_id") or ""),
                    }

            verifier = EchoSlotVerifier()
            service = RunnerControlPlaneService(env, manager, backend_client=backend, verifier=verifier)
            payload = {
                "job_id": 502,
                "account_id": "98",
                "runner_id": env.node_id,
                "slot_id": "slot-01",
                "trace_id": "trace-502",
            }
            service._queue_verification_message(payload)

            launched = service._dispatch_pending_verifications()

            self.assertEqual(launched, 0)
            service._join_verification_log_threads_for_tests(timeout=2.0)
            service._join_verification_cleanup_for_tests(timeout=2.0)

            self.assertEqual(manager.slot_manager.begin_calls, [])
            self.assertEqual(verifier.received, [])
            record = service._verification_store.get("502")
            self.assertEqual(record["status"], "completed")
            self.assertEqual(record["slot_id"], "slot-01")
            self.assertEqual(record["dispatch_reject_reason"], "slot_reserved_for_sticky_account")
            self.assertNotIn("dispatch_redirect_reason", record)
            self.assertEqual(backend.verification_results[0]["slot_id"], "slot-01")
            self.assertFalse(backend.verification_results[0]["ok"])

    def test_verification_dispatch_rejects_cooldown_slot_without_waiting_for_hard_cap(self) -> None:
        with runner_test_env() as (env, root):
            backend = FakeBackendClient()
            manager = FakeManager()

            def reject_cooldown(slot_id: str, account_id: str = ""):
                return False, "slot_verification_cooldown"

            manager.slot_manager.can_run_verification = reject_cooldown
            verifier = FakeVerifier()
            service = RunnerControlPlaneService(env, manager, backend_client=backend, verifier=verifier)
            payload = {
                "job_id": 509,
                "account_id": "101",
                "runner_id": env.node_id,
                "slot_id": "slot-01",
                "trace_id": "trace-509",
            }
            service._queue_verification_message(payload)

            launched = service._dispatch_pending_verifications()

            self.assertEqual(launched, 0)
            self.assertEqual(verifier.received, [])
            self.assertEqual(list(service._verification_slot_queues.get("slot_01", [])), [])
            record = service._verification_store.get("509")
            self.assertEqual(record["status"], "completed")
            self.assertEqual(record["last_error"], "slot_verification_cooldown")
            self.assertEqual(record["dispatch_reject_reason"], "slot_verification_cooldown")
            self.assertFalse(backend.verification_results[0]["ok"])

    def test_verification_dispatch_rejects_degraded_slot_without_launching_job(self) -> None:
        with runner_test_env() as (env, root):
            backend = FakeBackendClient()
            manager = FakeManager()
            manager.slot_manager.records["slot_01"].state = SlotState.DEGRADED
            verifier = FakeVerifier()
            service = RunnerControlPlaneService(env, manager, backend_client=backend, verifier=verifier)
            payload = {
                "job_id": 507,
                "account_id": "101",
                "runner_id": env.node_id,
                "slot_id": "slot-01",
                "trace_id": "trace-507",
            }
            service._queue_verification_message(payload)

            launched = service._dispatch_pending_verifications()

            self.assertEqual(launched, 0)
            self.assertEqual(verifier.received, [])
            record = service._verification_store.get("507")
            self.assertEqual(record["status"], "completed")
            self.assertEqual(record["last_error"], "slot_unhealthy:degraded")
            self.assertFalse(backend.verification_results[0]["ok"])

    def test_recover_orphaned_verification_releases_stuck_slot_and_requeues(self) -> None:
        with runner_test_env() as (env, root):
            backend = FakeBackendClient(
                account_bundle={
                    "account_id": 101,
                    "broker": "exness",
                    "server": "Exness-MT5Real8",
                    "login": "50123456",
                    "password": "DummyPass!2026",
                    "sticky_binding": {"runner_id": env.node_id, "slot_id": "slot-02"},
                },
            )
            manager = FakeManager()
            service = RunnerControlPlaneService(env, manager, backend_client=backend, verifier=FakeVerifier())
            manager.slot_manager.records["slot_02"].state = SlotState.VERIFYING
            manager.slot_manager.records["slot_02"].metadata.update(
                {
                    "verification_job_id": "777",
                    "verification_account_id": "101",
                    "verification_trace_id": "trace-777",
                    "verification_status": "running",
                    "verification_attempt": 2,
                    "verification_started_at": time.time() - 30.0,
                }
            )
            service._verification_store.put(
                "777",
                {
                    "verification_job_id": 777,
                    "account_id": "101",
                    "slot_id": "slot-02",
                    "trace_id": "trace-777",
                    "status": "queued",
                    "restored": True,
                    "queue_payload": {
                        "job_id": 777,
                        "account_id": "101",
                        "runner_id": env.node_id,
                        "slot_id": "slot-02",
                        "trace_id": "trace-777",
                    },
                    "verification_attempt": 2,
                    "received_at": time.time() - 30.0,
                },
            )
            service._restore_pending_verifications()

            recovered = service._recover_orphaned_verifications_once()
            launched = service._dispatch_pending_verifications()
            time.sleep(0.2)

            self.assertEqual(recovered, 1)
            self.assertEqual(launched, 1)
            self.assertEqual(manager.slot_manager.records["slot_02"].state, SlotState.READY)
            self.assertEqual(len(manager.slot_manager.recover_calls), 1)
            completed = service._verification_store.get("777")
            self.assertEqual(completed["status"], "completed")
            self.assertEqual(len(backend.verification_results), 1)

    def test_event_publisher_is_idempotent_by_event_id(self) -> None:
        with runner_test_env() as (env, root):
            backend = FakeBackendClient()
            stream = FakeStreamPublisher()
            store = FileBackedIdempotencyStore(env.storage_dir / "control_plane", "events_test")
            publisher = BackendIntegratedEventPublisher(env, backend, stream_publisher=stream, event_store=store)
            event = RunnerEvent(
                event_type=EventType.BOT_STARTED,
                event_id="evt-idem-01",
                runner_id=env.node_id,
                account_id="101",
                deployment_id="9001",
                slot_id="slot-09",
            )

            publisher.publish(event)
            publisher.publish(event)

            self.assertEqual(len(backend.events), 1)
            self.assertEqual(len(stream.events), 1)

    def test_event_publisher_retries_backend_without_duplicate_stream_publish(self) -> None:
        with runner_test_env(extra_env={"RUNNER_EVENT_RETRY_SEC": "1"}) as (env, root):
            backend = RetryEventBackendClient(fail_attempts=1)
            stream = FakeStreamPublisher()
            store = FileBackedIdempotencyStore(env.storage_dir / "control_plane", "events_retry")
            publisher = BackendIntegratedEventPublisher(env, backend, stream_publisher=stream, event_store=store)
            event = RunnerEvent(
                event_type=EventType.HEARTBEAT,
                event_id="evt-retry-01",
                runner_id=env.node_id,
                account_id="101",
                deployment_id="9001",
                slot_id="slot-09",
                payload={"state_sync": "ok"},
            )

            publisher.publish(event)
            pending = store.get("evt-retry-01")

            self.assertEqual(len(stream.events), 1)
            self.assertEqual(len(backend.events), 0)
            self.assertFalse(bool(pending.get("published")))
            self.assertTrue(bool(pending.get("stream_published")))
            self.assertFalse(bool(pending.get("backend_published")))

            store.merge("evt-retry-01", {"next_retry_at": 0.0})
            retried = publisher.retry_pending_once()
            completed = store.get("evt-retry-01")

            self.assertEqual(retried, 1)
            self.assertEqual(len(stream.events), 1)
            self.assertEqual(len(backend.events), 1)
            self.assertTrue(bool(completed.get("published")))
            self.assertTrue(bool(completed.get("backend_published")))

    def test_event_publisher_async_enqueue_does_not_post_backend_inline(self) -> None:
        with runner_test_env(extra_env={"RUNNER_EVENT_RETRY_SEC": "1"}) as (env, root):
            backend = FakeBackendClient()
            stream = FakeStreamPublisher()
            store = FileBackedIdempotencyStore(env.storage_dir / "control_plane", "events_async")
            publisher = BackendIntegratedEventPublisher(env, backend, stream_publisher=stream, event_store=store)
            event = RunnerEvent(
                event_type=EventType.HEARTBEAT,
                event_id="evt-async-01",
                runner_id=env.node_id,
                payload={"slots_ready": 10},
            )

            publisher.publish_async(event)
            pending = store.get("evt-async-01")

            self.assertEqual(len(stream.events), 0)
            self.assertEqual(len(backend.events), 0)
            self.assertFalse(bool(pending.get("published")))
            self.assertEqual(int(pending.get("attempts") or 0), 0)

            retried = publisher.retry_pending_once()
            completed = store.get("evt-async-01")

            self.assertEqual(retried, 1)
            self.assertEqual(len(stream.events), 1)
            self.assertEqual(len(backend.events), 1)
            self.assertTrue(bool(completed.get("published")))

    def test_linux_backend_client_uses_backend_auth_headers_and_delivery_shape(self) -> None:
        with runner_test_env(extra_env={"BACKEND_API_KEY": "secret-key"}) as (env, root):
            client = CaptureBackendClient(env)
            headers = client._headers()
            self.assertEqual(headers["X-Backend-Api-Key"], "secret-key")
            self.assertEqual(headers["Authorization"], "Bearer secret-key")
            self.assertEqual(headers["User-Agent"], "curl/8.7.1")
            self.assertEqual(headers["Accept"], "application/json")

            client.post_command_delivery(
                "cmd-start-001",
                "dispatched",
                payload={
                    "runner_id": "runner-win-01",
                    "slot_id": "slot-01",
                    "trace_id": "trace-start-001",
                    "account_id": "101",
                    "deployment_id": "9001",
                },
            )

            method, path, body = client.calls[-1]
            self.assertEqual(method, "POST")
            self.assertTrue(path.endswith("/api/v2/runner/commands/cmd-start-001/delivery"))
            self.assertEqual(body["delivery_status"], "dispatched")
            self.assertEqual(body["runner_id"], "runner-win-01")
            self.assertEqual(body["slot_id"], "slot-01")
            self.assertEqual(body["payload"]["trace_id"], "trace-start-001")

    def test_linux_backend_client_posts_heartbeat_with_nested_payload(self) -> None:
        with runner_test_env(extra_env={"BACKEND_API_KEY": "secret-key"}) as (env, root):
            client = CaptureBackendClient(env)
            heartbeat = RunnerEvent(
                event_type=EventType.HEARTBEAT,
                runner_id="runner-win-01",
                slot_id="slot-01",
                account_id="101",
                deployment_id="9001",
                trace_id="trace-start-001",
                payload={"connection_status": "connected", "balance": 10000.0},
            )

            client.post_event(heartbeat)
            method, path, body = client.calls[-1]
            self.assertEqual(method, "POST")
            self.assertTrue(path.endswith("/api/v2/runner/heartbeat"))
            self.assertEqual(body["runner_id"], "runner-win-01")
            self.assertEqual(body["account_id"], 101)
            self.assertEqual(body["payload"]["connection_status"], "connected")

    def test_delivery_payload_normalizes_internal_slot_id_to_contract(self) -> None:
        with runner_test_env(extra_env={"NODE_ID": "runner-win-01"}) as (env, root):
            backend = FakeBackendClient(package_payload=linux_package_response())
            result = SimpleNamespace(
                record=SlotRuntimeRecord(
                    slot_id="slot_01",
                    runner_id=env.node_id,
                    runner_profile="normal",
                    state=SlotState.ACTIVE,
                )
            )
            manager = FakeManager(result=result)
            service = RunnerControlPlaneService(env, manager, backend_client=backend)

            response = service.handle_command_message(linux_command_row())

            self.assertEqual(response.status, "acknowledged")
            self.assertEqual(backend.deliveries[-1][2]["slot_id"], "slot-01")
            self.assertEqual(backend.deliveries[-1][2]["state"], "allocated")
            self.assertEqual(backend.deliveries[-1][2]["runner_state"], "ACTIVE")

    def test_linux_backend_client_omits_blank_ids_from_runner_heartbeat(self) -> None:
        with runner_test_env(extra_env={"BACKEND_API_KEY": "secret-key"}) as (env, root):
            client = CaptureBackendClient(env)
            heartbeat = RunnerEvent(
                event_type=EventType.HEARTBEAT,
                runner_id="runner-win-01",
                payload={"node_status": "ready"},
            )

            client.post_event(heartbeat)
            _, path, body = client.calls[-1]
            self.assertTrue(path.endswith("/api/v2/runner/heartbeat"))
            self.assertNotIn("account_id", body)
            self.assertNotIn("deployment_id", body)

    def test_linux_backend_client_normalizes_event_payload_for_backend(self) -> None:
        with runner_test_env(extra_env={"BACKEND_API_KEY": "secret-key"}) as (env, root):
            client = CaptureBackendClient(env)
            event = RunnerEvent(
                event_type=EventType.RUNTIME_LOG,
                runner_id="runner-win-01",
                message="runner_online",
                created_at=1713772800.0,
                payload={"probe": True},
            )

            client.post_event(event)
            _, path, body = client.calls[-1]
            self.assertTrue(path.endswith("/api/v2/runner/events"))
            self.assertNotIn("account_id", body)
            self.assertNotIn("deployment_id", body)
            self.assertEqual(body["created_at"], "2024-04-22T08:00:00Z")
            self.assertEqual(body["message"], "runner_online")

    def test_startup_env_validation_rejects_missing_terminal_template(self) -> None:
        with runner_test_env() as (_env, root):
            (root / "templates" / "terminal64.exe").unlink()

            with self.assertRaises(SystemExit) as captured:
                ensure_required_env()

            self.assertIn("TEMPLATES_ROOT thieu terminal64.exe", str(captured.exception))

    def test_load_env_fills_bom_prefixed_env_keys_when_process_env_is_empty(self) -> None:
        with TemporaryDirectory() as tmpdir:
            env_path = Path(tmpdir) / ".env"
            env_path.write_text("\ufeffNODE_ID=runner-win-01\nTEMPLATES_ROOT=templates\n", encoding="utf-8")

            with (
                patch("runner.app.shared.config.find_env_file", return_value=env_path),
                patch.dict(os.environ, {"NODE_ID": "", "TEMPLATES_ROOT": ""}, clear=False),
            ):
                load_env()

                self.assertEqual(os.environ.get("NODE_ID"), "runner-win-01")
                self.assertEqual(os.environ.get("TEMPLATES_ROOT"), "templates")


class VerificationBootstrapTests(unittest.TestCase):
    @staticmethod
    def _info(**kwargs):
        info = SimpleNamespace(**kwargs)
        info._asdict = lambda data=dict(kwargs): dict(data)
        return info

    def test_terminal_log_classifier_detects_authorized_login(self) -> None:
        status, line = _classify_terminal_login_log(
            "OE\t0\t17:07:47.277\tNetwork\t'463298561': authorized on Exness-MT5Trial17 through Access Point 1\n",
            login="463298561",
            server="Exness-MT5Trial17",
        )

        self.assertEqual(status, "authorized")
        self.assertIn("authorized on Exness-MT5Trial17", line)

    def test_terminal_log_classifier_detects_auth_failure(self) -> None:
        status, _line = _classify_terminal_login_log(
            "AB\t0\t17:07:47.277\tNetwork\t'463298561': authorization failed\n",
            login="463298561",
            server="Exness-MT5Trial17",
        )

        self.assertEqual(status, "auth_failed")

    def test_terminal_log_classifier_detects_authorization_on_failed_format(self) -> None:
        status, line = _classify_terminal_login_log(
            "CI\t2\t18:34:00.133\tNetwork\t'90000123': authorization on DBGMarkets-Live failed (Unknown account)\n",
            login="90000123",
            server="DBGMarkets-Live",
        )

        self.assertEqual(status, "auth_failed")
        self.assertIn("Unknown account", line)

    def test_terminal_log_classifier_prefers_later_authorized_line(self) -> None:
        status, line = _classify_terminal_login_log(
            "CI\t2\t18:34:00.133\tNetwork\t'90000123': authorization on DBGMarkets-Live failed (Unknown account)\n"
            "QN\t0\t18:34:04.166\tNetwork\t'90000123': authorized on DBGMarkets-Live through DC3\n",
            login="90000123",
            server="DBGMarkets-Live",
        )

        self.assertEqual(status, "authorized")
        self.assertIn("authorized on DBGMarkets-Live", line)

    def test_terminal_log_classifier_ignores_old_other_login(self) -> None:
        status, _line = _classify_terminal_login_log(
            "OE\t0\t17:07:47.277\tNetwork\t'415572012': authorized on Exness-MT5Trial14 through Access Point 1\n",
            login="463298561",
            server="Exness-MT5Trial17",
        )

        self.assertEqual(status, "")

    def test_terminal_log_wait_rereads_at_deadline(self) -> None:
        with patch(
            "runner.control_plane.verification._read_terminal_log_since",
            return_value="OE\t0\t18:15:34.414\tNetwork\t'433511326': authorized on Exness-MT5Trial7 through Access Point #1\n",
        ) as read_mock, patch(
            "runner.control_plane.verification.time.monotonic",
            side_effect=[0.0, 1.0, 1.0],
        ):
            status, line, elapsed_ms = _wait_for_terminal_login_log(
                slot_dir="slot_01",
                login="433511326",
                server="Exness-MT5Trial7",
                offset=100,
                timeout_sec=0.5,
            )

        self.assertEqual(status, "authorized")
        self.assertIn("authorized on Exness-MT5Trial7", line)
        self.assertEqual(elapsed_ms, 1000)
        read_mock.assert_called_once()

    def test_terminal_log_read_resets_offset_when_log_was_recreated(self) -> None:
        with TemporaryDirectory() as tmpdir:
            slot_dir = Path(tmpdir)
            log_dir = slot_dir / "logs"
            log_dir.mkdir(parents=True)
            stamp = time.strftime("%Y%m%d", time.localtime())
            log_path = log_dir / f"{stamp}.log"
            log_path.write_text(
                "RQ\t0\t19:08:49.053\tNetwork\t'433511326': authorized on Exness-MT5Trial7 through Access Point #1\n",
                encoding="utf-16le",
            )

            text = _read_terminal_log_since(slot_dir, offset=999999)

        self.assertIn("'433511326': authorized on Exness-MT5Trial7", text)

    def test_terminal_log_read_uses_byte_offset_for_utf16_logs(self) -> None:
        with TemporaryDirectory() as tmpdir:
            slot_dir = Path(tmpdir)
            log_dir = slot_dir / "logs"
            log_dir.mkdir(parents=True)
            stamp = time.strftime("%Y%m%d", time.localtime())
            log_path = log_dir / f"{stamp}.log"
            before = "AA\t0\t20:38:12.451\tStartup\tinitialized\n"
            log_path.write_bytes(before.encode("utf-16le"))
            offset = log_path.stat().st_size
            with log_path.open("ab") as handle:
                handle.write(
                    "IJ\t0\t20:38:17.507\tNetwork\t'433511326': authorized on Exness-MT5Trial7 through Access Point 1\n".encode(
                        "utf-16le"
                    )
                )

            text = _read_terminal_log_since(slot_dir, offset=offset)
            status, line = _classify_terminal_login_log(text, login="433511326", server="Exness-MT5Trial7")

        self.assertEqual(status, "authorized")
        self.assertIn("'433511326': authorized on Exness-MT5Trial7", line)

    def test_mt5_init_lock_clears_dead_owner_without_waiting_for_stale_age(self) -> None:
        with runner_test_env(extra_env={"NODE_ID": "runner-win-01"}) as (env, _root):
            lock_path = _verification_mt5_init_lock_path(env)
            lock_path.parent.mkdir(parents=True, exist_ok=True)
            lock_path.write_text('{"pid": 999999, "acquired_at": 1}', encoding="utf-8")

            with patch("runner.control_plane.verification._process_exists", return_value=False) as exists_mock:
                started = time.monotonic()
                with _verification_mt5_init_lock(env, timeout_sec=1.0) as acquired_path:
                    elapsed = time.monotonic() - started
                    self.assertEqual(acquired_path, str(lock_path))

            self.assertLess(elapsed, 0.5)
            exists_mock.assert_called()
            self.assertFalse(lock_path.exists())

    def test_account_verifier_waits_for_broker_and_tracks_phase(self) -> None:
        with runner_test_env(
            extra_env={"NODE_ID": "runner-win-01", "RUNNER_VERIFICATION_LOG_FAST_PATH_ENABLED": "0"}
        ) as (env, root):
            verifier = AccountVerifier(
                env,
                execution_adapter=SimpleNamespace(resolve_terminal_path=lambda slot_id: "C:/mock/slot-01/terminal64.exe"),
                slot_manager=None,
            )
            bundle = {
                "account_id": 101,
                "broker": "exness",
                "server": "Exness-MT5Real8",
                "login": "50123456",
                "password": "DummyPass!2026",
                "sticky_binding": {"runner_id": "runner-win-01", "slot_id": "slot-01"},
            }
            dummy_mt5 = SimpleNamespace(
                account_info=lambda: self._info(
                    login=50123456,
                    server="Exness-MT5Real8",
                    trade_mode=1,
                    margin_mode=2,
                ),
                terminal_info=lambda: self._info(connected=True, build=4150),
                shutdown=lambda: None,
                last_error=lambda: (-10005, "IPC timeout"),
            )
            with (
                patch("runner.control_plane.verification._verification_mt5_init_lock", return_value=nullcontext("lock-path")) as lock_mock,
                patch("runner.control_plane.verification.prepare_files"),
                patch("runner.control_plane.verification.sanitize_slot_for_verification") as sanitize_mock,
                patch("runner.control_plane.verification._safe_mt5_init_with_retry", return_value=True) as init_mock,
                patch("runner.control_plane.verification.mt5_login_with_timeout", return_value=(True, "")),
                patch("runner.control_plane.verification.verify_login_session", return_value=(True, "ok")),
                patch("runner.control_plane.verification._wait_for_broker_connection", return_value=True) as wait_mock,
                patch("runner.control_plane.verification.mt5", dummy_mt5),
            ):
                result = verifier.verify(bundle)

            self.assertTrue(result["verified"])
            self.assertEqual(result["reason"], "ok")
            self.assertEqual(result["slot_id"], "slot-01")
            self.assertEqual(result["phase"], "verified")
            lock_mock.assert_called_once()
            wait_mock.assert_called_once()
            sanitize_mock.assert_called_once_with(
                "C:/mock/slot-01/terminal64.exe",
                server="Exness-MT5Real8",
                templates_root=env.templates_root,
            )
            self.assertTrue(init_mock.call_args.kwargs["spawn_terminal"])
            self.assertFalse(init_mock.call_args.kwargs["kill_terminal_on_retry"])
            self.assertFalse(init_mock.call_args.kwargs["cleanup_on_ipc_retry"])
            self.assertEqual(init_mock.call_args.kwargs["login"], "50123456")
            self.assertEqual(init_mock.call_args.kwargs["password"], "DummyPass!2026")
            self.assertEqual(init_mock.call_args.kwargs["server"], "Exness-MT5Real8")

    def test_account_verifier_surfaces_mt5_init_reason(self) -> None:
        with runner_test_env(
            extra_env={"NODE_ID": "runner-win-01", "RUNNER_VERIFICATION_LOG_FAST_PATH_ENABLED": "0"}
        ) as (env, root):
            verifier = AccountVerifier(
                env,
                execution_adapter=SimpleNamespace(resolve_terminal_path=lambda slot_id: "C:/mock/slot-02/terminal64.exe"),
                slot_manager=None,
            )
            bundle = {
                "account_id": 102,
                "broker": "exness",
                "server": "Exness-MT5Real8",
                "login": "50123457",
                "password": "DummyPass!2026",
                "sticky_binding": {"runner_id": "runner-win-01", "slot_id": "slot-02"},
            }
            dummy_mt5 = SimpleNamespace(
                shutdown=lambda: None,
                last_error=lambda: (-10005, "IPC timeout"),
            )
            with (
                patch("runner.control_plane.verification._verification_mt5_init_lock", return_value=nullcontext("lock-path")),
                patch("runner.control_plane.verification.prepare_files"),
                patch("runner.control_plane.verification.sanitize_slot_for_verification") as sanitize_mock,
                patch("runner.control_plane.verification._safe_mt5_init_with_retry", return_value=False) as init_mock,
                patch("runner.control_plane.verification.mt5", dummy_mt5),
            ):
                result = verifier.verify(bundle)

            self.assertFalse(result["verified"])
            self.assertEqual(result["slot_id"], "slot-02")
            self.assertEqual(result["phase"], "mt5_initialize_failed")
            self.assertIn("IPC timeout", result["reason"])
            self.assertEqual(result["mt5_last_error"], "-10005:IPC timeout")
            sanitize_mock.assert_called_once_with(
                "C:/mock/slot-02/terminal64.exe",
                server="Exness-MT5Real8",
                templates_root=env.templates_root,
            )
            self.assertTrue(init_mock.call_args.kwargs["spawn_terminal"])

    def test_account_verifier_log_fast_path_timeout_does_not_fall_back_to_mt5_initialize(self) -> None:
        with runner_test_env(extra_env={"NODE_ID": "runner-win-01", "RUNNER_VERIFICATION_SUBPROCESS_ENABLED": "0"}) as (env, _root):
            verifier = AccountVerifier(
                env,
                execution_adapter=SimpleNamespace(resolve_terminal_path=lambda slot_id: "C:/mock/slot-02/terminal64.exe"),
                slot_manager=None,
            )
            bundle = {
                "account_id": 102,
                "broker": "exness",
                "server": "Exness-MT5Real8",
                "login": "50123457",
                "password": "DummyPass!2026",
                "sticky_binding": {"runner_id": "runner-win-01", "slot_id": "slot-02"},
            }
            dummy_mt5 = SimpleNamespace(shutdown=lambda: None, last_error=lambda: (-10005, "IPC timeout"))
            with (
                patch("runner.control_plane.verification._verification_mt5_init_lock", return_value=nullcontext("lock-path")),
                patch.object(verifier, "_cleanup_slot_runtime"),
                patch("runner.control_plane.verification.prepare_files"),
                patch("runner.control_plane.verification.sanitize_slot_for_verification"),
                patch("runner.control_plane.verification.write_common_login_ini"),
                patch("runner.control_plane.verification._spawn_mt5_subprocess", return_value=True),
                patch("runner.control_plane.verification._wait_for_terminal_login_log", return_value=("", "", 8000)),
                patch("runner.control_plane.verification._safe_mt5_init_with_retry") as init_mock,
                patch("runner.control_plane.verification.mt5", dummy_mt5),
            ):
                result = verifier.verify(bundle)

            self.assertFalse(result["verified"])
            self.assertEqual(result["phase"], "terminal_log_verification_timeout")
            self.assertEqual(result["reason"], "terminal_log_verification_timeout")
            init_mock.assert_not_called()

    def test_account_verifier_prefers_warm_attach_over_log_fast_path_when_terminal_running(self) -> None:
        with runner_test_env(extra_env={"NODE_ID": "runner-win-01", "RUNNER_VERIFICATION_SUBPROCESS_ENABLED": "0"}) as (env, _root):
            verifier = AccountVerifier(
                env,
                execution_adapter=SimpleNamespace(resolve_terminal_path=lambda slot_id: "C:/mock/slot-02/terminal64.exe"),
                slot_manager=None,
            )
            bundle = {
                "account_id": 102,
                "broker": "exness",
                "server": "Exness-MT5Real8",
                "login": "50123457",
                "password": "DummyPass!2026",
                "sticky_binding": {"runner_id": "runner-win-01", "slot_id": "slot-02"},
            }
            dummy_mt5 = SimpleNamespace(
                account_info=lambda: self._info(login=50123457, server="Exness-MT5Real8"),
                terminal_info=lambda: self._info(connected=True, build=4150),
                shutdown=lambda: None,
                last_error=lambda: (0, ""),
            )
            with (
                patch("runner.control_plane.verification._verification_mt5_init_lock", return_value=nullcontext("lock-path")),
                patch("runner.control_plane.verification._terminal_running", return_value=True),
                patch("runner.control_plane.verification.kill_existing_terminal") as kill_mock,
                patch("runner.control_plane.verification.prepare_terminal_log_verification_slot") as log_prepare_mock,
                patch("runner.control_plane.verification._spawn_mt5_subprocess") as spawn_mock,
                patch("runner.control_plane.verification._safe_mt5_init_with_retry", return_value=True) as init_mock,
                patch("runner.control_plane.verification.mt5_login_with_timeout", return_value=(True, "")),
                patch("runner.control_plane.verification.verify_login_session", return_value=(True, "ok")),
                patch("runner.control_plane.verification._wait_for_broker_connection", return_value=True),
                patch("runner.control_plane.verification.mt5", dummy_mt5),
            ):
                result = verifier.verify(bundle)

            self.assertTrue(result["verified"])
            self.assertEqual(result["phase"], "verified")
            kill_mock.assert_not_called()
            log_prepare_mock.assert_not_called()
            spawn_mock.assert_not_called()
            self.assertFalse(init_mock.call_args.kwargs["spawn_terminal"])
            self.assertFalse(init_mock.call_args.kwargs["kill_terminal_on_retry"])

    def test_account_verifier_subprocess_timeout_does_not_cleanup_slot_runtime(self) -> None:
        with runner_test_env(
            extra_env={
                "NODE_ID": "runner-win-01",
                "RUNNER_VERIFICATION_SUBPROCESS_ENABLED": "1",
                "RUNNER_VERIFICATION_TIMEOUT_SEC": "10",
            }
        ) as (env, _root):
            verifier = AccountVerifier(
                env,
                execution_adapter=SimpleNamespace(resolve_terminal_path=lambda slot_id: "C:/mock/slot-02/terminal64.exe"),
                slot_manager=None,
            )
            bundle = {
                "account_id": 102,
                "broker": "exness",
                "server": "Exness-MT5Real8",
                "login": "50123457",
                "password": "DummyPass!2026",
                "sticky_binding": {"runner_id": "runner-win-01", "slot_id": "slot-02"},
            }
            with (
                patch(
                    "runner.control_plane.verification.subprocess.run",
                    side_effect=subprocess.TimeoutExpired(cmd=["python"], timeout=10),
                ) as run_mock,
                patch.object(verifier, "_cleanup_slot_runtime") as cleanup_mock,
            ):
                result = verifier.verify(bundle)

            cleanup_mock.assert_not_called()
            self.assertEqual(run_mock.call_args.kwargs["timeout"], 26.0)
            self.assertFalse(result["verified"])
            self.assertEqual(result["slot_id"], "slot-02")
            self.assertEqual(result["phase"], "verification_subprocess_timeout")
            self.assertEqual(result["subprocess_timeout_sec"], 26.0)

    def test_account_verifier_subprocess_default_timeout_is_fail_fast(self) -> None:
        with runner_test_env(
            extra_env={
                "NODE_ID": "runner-win-01",
                "RUNNER_VERIFICATION_SUBPROCESS_ENABLED": "1",
            }
        ) as (env, _root):
            verifier = AccountVerifier(
                env,
                execution_adapter=SimpleNamespace(resolve_terminal_path=lambda slot_id: "C:/mock/slot-02/terminal64.exe"),
                slot_manager=None,
            )
            bundle = {
                "account_id": 102,
                "broker": "exness",
                "server": "Exness-MT5Real8",
                "login": "50123457",
                "password": "DummyPass!2026",
                "sticky_binding": {"runner_id": "runner-win-01", "slot_id": "slot-02"},
            }
            with patch(
                "runner.control_plane.verification.subprocess.run",
                side_effect=subprocess.TimeoutExpired(cmd=["python"], timeout=10),
            ) as run_mock:
                result = verifier.verify(bundle)

            self.assertEqual(env.verification_warm_attach_timeout_sec, 3.0)
            self.assertEqual(run_mock.call_args.kwargs["timeout"], 26.0)
            self.assertFalse(result["verified"])
            self.assertEqual(result["phase"], "verification_subprocess_timeout")
            self.assertEqual(result["subprocess_timeout_sec"], 26.0)

    def test_account_verifier_subprocess_timeout_cap_overrides_stale_long_env(self) -> None:
        with runner_test_env(
            extra_env={
                "NODE_ID": "runner-win-01",
                "RUNNER_VERIFICATION_SUBPROCESS_ENABLED": "1",
                "RUNNER_VERIFICATION_SUBPROCESS_TIMEOUT_SEC": "25",
            }
        ) as (env, _root):
            verifier = AccountVerifier(
                env,
                execution_adapter=SimpleNamespace(resolve_terminal_path=lambda slot_id: "C:/mock/slot-02/terminal64.exe"),
                slot_manager=None,
            )
            bundle = {
                "account_id": 102,
                "broker": "exness",
                "server": "Exness-MT5Real8",
                "login": "50123457",
                "password": "DummyPass!2026",
                "sticky_binding": {"runner_id": "runner-win-01", "slot_id": "slot-02"},
            }
            with patch(
                "runner.control_plane.verification.subprocess.run",
                side_effect=subprocess.TimeoutExpired(cmd=["python"], timeout=5),
            ) as run_mock:
                result = verifier.verify(bundle)

            self.assertEqual(env.verification_subprocess_timeout_sec, 26.0)
            self.assertEqual(run_mock.call_args.kwargs["timeout"], 26.0)
            self.assertFalse(result["verified"])
            self.assertEqual(result["subprocess_timeout_sec"], 26.0)

    def test_account_verifier_subprocess_timeout_covers_warm_attach_window(self) -> None:
        with runner_test_env(
            extra_env={
                "NODE_ID": "runner-win-01",
                "RUNNER_VERIFICATION_SUBPROCESS_ENABLED": "1",
                "RUNNER_VERIFICATION_WARM_ATTACH_TIMEOUT_SEC": "8",
            }
        ) as (env, _root):
            verifier = AccountVerifier(
                env,
                execution_adapter=SimpleNamespace(resolve_terminal_path=lambda slot_id: "C:/mock/slot-02/terminal64.exe"),
                slot_manager=None,
            )
            bundle = {
                "account_id": 102,
                "broker": "exness",
                "server": "Exness-MT5Real8",
                "login": "50123457",
                "password": "DummyPass!2026",
                "sticky_binding": {"runner_id": "runner-win-01", "slot_id": "slot-02"},
            }
            with patch(
                "runner.control_plane.verification.subprocess.run",
                side_effect=subprocess.TimeoutExpired(cmd=["python"], timeout=10),
            ) as run_mock:
                result = verifier.verify(bundle)

            self.assertEqual(env.verification_warm_attach_timeout_sec, 8.0)
            self.assertEqual(env.verification_subprocess_timeout_sec, 26.0)
            self.assertEqual(run_mock.call_args.kwargs["timeout"], 26.0)
            self.assertFalse(result["verified"])
            self.assertEqual(result["subprocess_timeout_sec"], 26.0)

    def test_account_verifier_subprocess_timeout_clears_dead_mt5_init_lock(self) -> None:
        with runner_test_env(
            extra_env={
                "NODE_ID": "runner-win-01",
                "RUNNER_VERIFICATION_SUBPROCESS_ENABLED": "1",
            }
        ) as (env, _root):
            lock_path = _verification_mt5_init_lock_path(env)
            lock_path.parent.mkdir(parents=True, exist_ok=True)
            lock_path.write_text('{"pid": 999999, "acquired_at": 1}', encoding="utf-8")
            verifier = AccountVerifier(
                env,
                execution_adapter=SimpleNamespace(resolve_terminal_path=lambda slot_id: "C:/mock/slot-02/terminal64.exe"),
                slot_manager=None,
            )
            bundle = {
                "account_id": 102,
                "broker": "exness",
                "server": "Exness-MT5Real8",
                "login": "50123457",
                "password": "DummyPass!2026",
                "sticky_binding": {"runner_id": "runner-win-01", "slot_id": "slot-02"},
            }
            with (
                patch("runner.control_plane.verification.subprocess.run", side_effect=subprocess.TimeoutExpired(cmd=["python"], timeout=10)),
                patch("runner.control_plane.verification._process_exists", return_value=False),
            ):
                result = verifier.verify(bundle)

            self.assertFalse(result["verified"])
            self.assertEqual(result["phase"], "verification_subprocess_timeout")
            self.assertFalse(lock_path.exists())

    def test_account_verifier_subprocess_timeout_uses_remaining_hard_deadline(self) -> None:
        with runner_test_env(
            extra_env={
                "NODE_ID": "runner-win-01",
                "RUNNER_VERIFICATION_SUBPROCESS_ENABLED": "1",
                "RUNNER_VERIFICATION_SUBPROCESS_TIMEOUT_SEC": "10",
            }
        ) as (env, _root):
            verifier = AccountVerifier(
                env,
                execution_adapter=SimpleNamespace(resolve_terminal_path=lambda slot_id: "C:/mock/slot-02/terminal64.exe"),
                slot_manager=None,
            )
            bundle = {
                "account_id": 102,
                "broker": "exness",
                "server": "Exness-MT5Real8",
                "login": "50123457",
                "password": "DummyPass!2026",
                "sticky_binding": {"runner_id": "runner-win-01", "slot_id": "slot-02"},
                "verification_deadline_at": time.time() + 2.0,
            }
            with patch(
                "runner.control_plane.verification.subprocess.run",
                side_effect=subprocess.TimeoutExpired(cmd=["python"], timeout=2),
            ) as run_mock:
                result = verifier.verify(bundle)

            self.assertLessEqual(run_mock.call_args.kwargs["timeout"], 2.0)
            self.assertFalse(result["verified"])
            self.assertEqual(result["phase"], "verification_subprocess_timeout")

    def test_account_verifier_missing_terminal_template_fails_fast(self) -> None:
        with runner_test_env(extra_env={"NODE_ID": "runner-win-01", "RUNNER_VERIFICATION_SUBPROCESS_ENABLED": "0"}) as (env, root):
            (root / "templates" / "terminal64.exe").unlink()
            verifier = AccountVerifier(
                env,
                execution_adapter=SimpleNamespace(resolve_terminal_path=lambda slot_id: "C:/mock/slot-02/terminal64.exe"),
                slot_manager=None,
            )
            bundle = {
                "account_id": 102,
                "broker": "exness",
                "server": "Exness-MT5Real8",
                "login": "50123457",
                "password": "DummyPass!2026",
                "sticky_binding": {"runner_id": "runner-win-01", "slot_id": "slot-02"},
            }
            dummy_mt5 = SimpleNamespace(shutdown=lambda: None, last_error=lambda: (-10005, "IPC timeout"))
            with (
                patch("runner.control_plane.verification._verification_mt5_init_lock", return_value=nullcontext("lock-path")),
                patch("runner.control_plane.verification._terminal_running", return_value=False),
                patch("runner.control_plane.verification.prepare_files") as prepare_mock,
                patch("runner.control_plane.verification.mt5", dummy_mt5),
            ):
                result = verifier.verify(bundle)

            self.assertFalse(result["verified"])
            self.assertEqual(result["phase"], "terminal_template_invalid")
            self.assertIn("terminal64.exe_missing", result["reason"])
            prepare_mock.assert_not_called()

    def test_account_verifier_resolves_terminal_from_configured_instances_dir(self) -> None:
        with runner_test_env(
            extra_env={
                "NODE_ID": "runner-win-01",
                "MT5_INSTANCES_DIR": "D:/portable/mt5-slots",
            }
        ) as (env, _root):
            verifier = AccountVerifier(env, execution_adapter=None, slot_manager=None)

            path = verifier._resolve_terminal_path("slot-04")

            self.assertTrue(path.replace("\\", "/").endswith("D:/portable/mt5-slots/slot_04/terminal64.exe"))

    def test_account_verifier_uses_warm_attach_when_log_fast_path_disabled(self) -> None:
        with runner_test_env(
            extra_env={"NODE_ID": "runner-win-01", "RUNNER_VERIFICATION_LOG_FAST_PATH_ENABLED": "0"}
        ) as (env, root):
            verifier = AccountVerifier(
                env,
                execution_adapter=SimpleNamespace(resolve_terminal_path=lambda slot_id: "C:/mock/slot-03/terminal64.exe"),
                slot_manager=None,
            )
            bundle = {
                "account_id": 103,
                "broker": "exness",
                "server": "Exness-MT5Real8",
                "login": "50123458",
                "password": "DummyPass!2026",
                "sticky_binding": {"runner_id": "runner-win-01", "slot_id": "slot-03"},
            }
            dummy_mt5 = SimpleNamespace(
                account_info=lambda: self._info(login=50123458, server="Exness-MT5Real8"),
                terminal_info=lambda: self._info(connected=True, build=4150),
                shutdown=lambda: None,
                last_error=lambda: (-10001, "IPC send failed"),
            )
            with (
                patch("runner.control_plane.verification._verification_mt5_init_lock", return_value=nullcontext("lock-path")),
                patch("runner.control_plane.verification._terminal_running", return_value=True),
                patch("runner.control_plane.verification.prepare_files") as prepare_mock,
                patch("runner.control_plane.verification.sanitize_slot_for_verification") as sanitize_mock,
                patch("runner.control_plane.verification.write_common_login_ini") as common_mock,
                patch("runner.control_plane.verification._safe_mt5_init_with_retry", return_value=True) as init_mock,
                patch("runner.control_plane.verification.mt5_login_with_timeout", return_value=(True, "")),
                patch("runner.control_plane.verification.verify_login_session", return_value=(True, "ok")),
                patch("runner.control_plane.verification._wait_for_broker_connection", return_value=True),
                patch("runner.control_plane.verification.mt5", dummy_mt5),
            ):
                result = verifier.verify(bundle)

            self.assertTrue(result["verified"])
            prepare_mock.assert_not_called()
            sanitize_mock.assert_not_called()
            common_mock.assert_not_called()
            self.assertFalse(init_mock.call_args.kwargs["spawn_terminal"])
            self.assertFalse(init_mock.call_args.kwargs["kill_terminal_on_retry"])
            self.assertEqual(init_mock.call_args.kwargs["login"], "50123458")
            self.assertEqual(init_mock.call_args.kwargs["password"], "DummyPass!2026")
            self.assertEqual(init_mock.call_args.kwargs["server"], "Exness-MT5Real8")

    def test_account_verifier_can_disable_direct_warm_attach_before_cold_boot(self) -> None:
        with runner_test_env(
            extra_env={
                "NODE_ID": "runner-win-01",
                "RUNNER_VERIFICATION_WARM_ATTACH_ENABLED": "0",
                "RUNNER_VERIFICATION_LOG_FAST_PATH_ENABLED": "0",
            }
        ) as (env, root):
            verifier = AccountVerifier(
                env,
                execution_adapter=SimpleNamespace(resolve_terminal_path=lambda slot_id: "C:/mock/slot-03/terminal64.exe"),
                slot_manager=None,
            )
            bundle = {
                "account_id": 103,
                "broker": "exness",
                "server": "Exness-MT5Real8",
                "login": "50123458",
                "password": "DummyPass!2026",
                "sticky_binding": {"runner_id": "runner-win-01", "slot_id": "slot-03"},
            }
            dummy_mt5 = SimpleNamespace(
                account_info=lambda: self._info(login=50123458, server="Exness-MT5Real8"),
                terminal_info=lambda: self._info(connected=True, build=4150),
                shutdown=lambda: None,
                last_error=lambda: (-10001, "IPC send failed"),
            )
            with (
                patch("runner.control_plane.verification._verification_mt5_init_lock", return_value=nullcontext("lock-path")),
                patch("runner.control_plane.verification._terminal_running", return_value=True),
                patch("runner.control_plane.verification.prepare_files") as prepare_mock,
                patch("runner.control_plane.verification.sanitize_slot_for_verification") as sanitize_mock,
                patch("runner.control_plane.verification.write_common_login_ini") as common_mock,
                patch("runner.control_plane.verification._safe_mt5_init_with_retry", return_value=True) as init_mock,
                patch("runner.control_plane.verification.mt5_login_with_timeout", return_value=(True, "")),
                patch("runner.control_plane.verification.verify_login_session", return_value=(True, "ok")),
                patch("runner.control_plane.verification._wait_for_broker_connection", return_value=True),
                patch("runner.control_plane.verification.mt5", dummy_mt5),
            ):
                result = verifier.verify(bundle)

            self.assertTrue(result["verified"])
            prepare_mock.assert_called_once()
            sanitize_mock.assert_called_once()
            common_mock.assert_called_once()
            self.assertTrue(init_mock.call_args.kwargs["spawn_terminal"])
            self.assertEqual(init_mock.call_args.kwargs["login"], "50123458")
            self.assertEqual(init_mock.call_args.kwargs["password"], "DummyPass!2026")
            self.assertEqual(init_mock.call_args.kwargs["server"], "Exness-MT5Real8")

    def test_account_verifier_can_opt_into_warm_attach_before_cold_boot(self) -> None:
        with runner_test_env(
            extra_env={
                "NODE_ID": "runner-win-01",
                "RUNNER_VERIFICATION_WARM_ATTACH_ENABLED": "1",
                "RUNNER_VERIFICATION_LOG_FAST_PATH_ENABLED": "0",
            }
        ) as (env, root):
            verifier = AccountVerifier(
                env,
                execution_adapter=SimpleNamespace(resolve_terminal_path=lambda slot_id: "C:/mock/slot-03/terminal64.exe"),
                slot_manager=None,
            )
            bundle = {
                "account_id": 103,
                "broker": "exness",
                "server": "Exness-MT5Real8",
                "login": "50123458",
                "password": "DummyPass!2026",
                "sticky_binding": {"runner_id": "runner-win-01", "slot_id": "slot-03"},
            }
            dummy_mt5 = SimpleNamespace(
                account_info=lambda: self._info(login=50123458, server="Exness-MT5Real8"),
                terminal_info=lambda: self._info(connected=True, build=4150),
                shutdown=lambda: None,
                last_error=lambda: (-10001, "IPC send failed"),
            )
            with (
                patch("runner.control_plane.verification._verification_mt5_init_lock", return_value=nullcontext("lock-path")),
                patch("runner.control_plane.verification._terminal_running", return_value=True),
                patch("runner.control_plane.verification.prepare_files") as prepare_mock,
                patch("runner.control_plane.verification.sanitize_slot_for_verification") as sanitize_mock,
                patch("runner.control_plane.verification._safe_mt5_init_with_retry", return_value=True) as init_mock,
                patch("runner.control_plane.verification.mt5_login_with_timeout", return_value=(True, "")),
                patch("runner.control_plane.verification.verify_login_session", return_value=(True, "ok")),
                patch("runner.control_plane.verification._wait_for_broker_connection", return_value=True),
                patch("runner.control_plane.verification.mt5", dummy_mt5),
            ):
                result = verifier.verify(bundle)

            self.assertTrue(result["verified"])
            prepare_mock.assert_not_called()
            sanitize_mock.assert_not_called()
            self.assertFalse(init_mock.call_args.kwargs["spawn_terminal"])
            self.assertFalse(init_mock.call_args.kwargs["kill_terminal_on_retry"])
            self.assertEqual(init_mock.call_args.kwargs["login"], "50123458")
            self.assertEqual(init_mock.call_args.kwargs["password"], "DummyPass!2026")
            self.assertEqual(init_mock.call_args.kwargs["server"], "Exness-MT5Real8")


if __name__ == "__main__":
    unittest.main()
