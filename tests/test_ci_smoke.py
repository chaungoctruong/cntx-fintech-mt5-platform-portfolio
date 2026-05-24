from __future__ import annotations

import json
import time
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from runner._version import reset_cache_for_tests, runner_version_info
from runner.app.shared.broker_routing import (
    broker_capabilities_payload,
    broker_capability_tags,
    command_broker_key,
    runner_supports_command_broker,
)
from runner.app.shared.execution_bridge_files import read_json, write_json_atomic
from runner.models.slot_contract import slot_contract_id, slot_storage_id
from runner.control_plane.service import RunnerControlPlaneService
from runner.control_plane.registration import build_runner_registration_payload
from runner.monitoring.heartbeat import HeartbeatAgent
from runner.scale_vps_bridge import evaluate_scale_vps
from runner.schemas.events import EventType
from runner.tools.print_version import main as print_version_main


class RunnerCiSmokeTests(unittest.TestCase):
    def tearDown(self) -> None:
        reset_cache_for_tests()

    def test_slot_id_normalization(self) -> None:
        self.assertEqual(slot_storage_id("slot-7"), "slot_07")
        self.assertEqual(slot_contract_id("slot_7"), "slot-07")

    def test_scale_vps_fallback_without_external_policy(self) -> None:
        decision = evaluate_scale_vps(
            records=[],
            runner_id="ci-runner",
            max_slots=15,
            soft_redirect_at=13,
            hard_limit=15,
        )

        self.assertEqual(decision["runner_id"], "ci-runner")
        self.assertEqual(decision["active_users"], 0)
        self.assertTrue(decision["accepting_new_accounts"])
        self.assertEqual(decision["active_limit"], 15)
        self.assertEqual(decision["available_soft_slots"], 13)
        self.assertEqual(decision["available_hard_slots"], 15)

    def test_version_info_is_json_serializable(self) -> None:
        payload = runner_version_info()
        encoded = json.dumps(payload, sort_keys=True)
        self.assertIn("runner_version", encoded)
        self.assertIn("runner_git_sha", encoded)
        self.assertIn("runner_build_time", encoded)

    def test_broker_capability_payload_and_guard(self) -> None:
        env = SimpleNamespace(
            runner_pool="dbg",
            supported_brokers=["dbg"],
            supported_mt5_servers=["DBGMarkets-Live"],
        )

        self.assertEqual(broker_capabilities_payload(env)["runner_pool"], "dbg")
        self.assertTrue(broker_capabilities_payload(env)["supports_pending_limit_orders"])
        self.assertEqual(broker_capabilities_payload(env)["runner_order_contract_version"], 3)
        self.assertEqual(broker_capabilities_payload(env)["supported_sl_tp_units"], ["price_distance"])
        self.assertIn("pending_limit_orders", broker_capability_tags(env))
        self.assertEqual(command_broker_key({"payload": {"broker": "Exness"}}), "exness")
        self.assertFalse(runner_supports_command_broker({"payload": {"broker": "Exness"}}, env))
        self.assertTrue(
            runner_supports_command_broker(
                {"payload": {"broker": "DBG Markets", "server": "DBGMarkets-Live"}},
                env,
            )
        )

    def test_registration_includes_broker_capabilities(self) -> None:
        env = SimpleNamespace(
            control_plane_consumer_count=1,
            heartbeat_sec=10,
            mt5_auto_recovery_enabled=True,
            bot_snapshot_sec=0.0,
            max_slots=2,
            runner_label="ci-runner",
            runner_host="ci-host",
            runner_pool="dbg",
            supported_brokers=["dbg"],
            supported_mt5_servers=["DBGMarkets-Live"],
            bot_trading_root="",
            runner_bot_catalog_enabled=False,
            runner_bot_catalog_excluded_bots=[],
        )

        payload = build_runner_registration_payload(
            env=env,
            runner_id="ci-runner",
            runner_profile="normal",
            records=[],
        )

        self.assertEqual(payload["capabilities"]["runner_pool"], "dbg")
        self.assertEqual(payload["capabilities"]["supported_brokers"], ["dbg"])
        self.assertEqual(payload["capabilities"]["supported_mt5_servers"], ["DBGMarkets-Live"])
        self.assertTrue(payload["capabilities"]["supports_pending_limit_orders"])
        self.assertTrue(payload["capabilities"]["supports_limit_orders"])
        self.assertTrue(payload["capabilities"]["supports_pending_orders"])
        self.assertEqual(payload["capabilities"]["runner_order_contract_version"], 3)
        self.assertEqual(payload["capabilities"]["supported_sl_tp_units"], ["price_distance"])
        self.assertIn("broker:dbg", payload["capability_tags"])
        self.assertIn("pending_limit_orders", payload["capability_tags"])
        self.assertIn("limit_orders", payload["capability_tags"])

    def test_control_plane_rejects_unsupported_login_broker(self) -> None:
        with TemporaryDirectory() as tmp_dir:
            env = SimpleNamespace(
                node_id="runner-win-02",
                redis_url="redis://127.0.0.1:1/0",
                runner_command_queue_key="mt5:runner:runner-win-02:commands",
                storage_dir=Path(tmp_dir),
                command_execution_timeout_sec=10.0,
                runner_pool="dbg",
                supported_brokers=["dbg"],
                supported_mt5_servers=["DBGMarkets-Live"],
            )
            deliveries = []
            events = []

            class Backend:
                enabled = True

                def post_command_delivery(self, command_id, status, *, payload=None):
                    deliveries.append((command_id, status, dict(payload or {})))
                    return {}

            class Manager:
                def submit_and_wait(self, *args, **kwargs):
                    raise AssertionError("unsupported broker should not dispatch")

            class Publisher:
                def publish_async(self, event):
                    events.append(event)

            service = RunnerControlPlaneService(env, Manager(), backend_client=Backend(), publisher=Publisher())
            result = service.handle_command_message(
                {
                    "command_type": "RESERVE_OR_LOGIN_SLOT",
                    "command_id": "cmd-exness",
                    "trace_id": "trace-exness",
                    "account": {
                        "account_id": "acct-exness",
                        "broker": "Exness",
                        "server": "Exness-MT5Trial17",
                    },
                    "deployment_id": "dep-exness",
                    "runner_id": "runner-win-02",
                }
            )

            self.assertEqual(result.status, "failed")
            self.assertEqual(result.payload["reason"], "broker_not_supported_on_runner")
            self.assertEqual(deliveries[-1][1], "failed")
            self.assertEqual(events[-1].event_type, EventType.COMMAND_REJECTED)
            self.assertEqual(events[-1].payload["command_broker"], "exness")

    def test_control_plane_rejects_unsupported_start_broker_after_hydration(self) -> None:
        with TemporaryDirectory() as tmp_dir:
            env = SimpleNamespace(
                node_id="runner-win-02",
                redis_url="redis://127.0.0.1:1/0",
                runner_command_queue_key="mt5:runner:runner-win-02:commands",
                storage_dir=Path(tmp_dir),
                command_execution_timeout_sec=10.0,
                runner_pool="dbg",
                supported_brokers=["dbg"],
                supported_mt5_servers=["DBGMarkets-Live"],
            )
            events = []

            class Backend:
                enabled = True

                def fetch_deployment_package(self, deployment_id):
                    return {
                        "account": {
                            "account_id": "acct-exness",
                            "login": "1001",
                            "password": "pw",
                            "broker": "Exness",
                            "server": "Exness-MT5Trial17",
                        },
                        "deployment": {"deployment_id": deployment_id, "runner_id": "runner-win-02"},
                        "binding": {"runner_id": "runner-win-02", "slot_id": "slot-01"},
                        "bot": {"bot_name": "demo", "runtime_entry": "main.py", "language": "python"},
                    }

                def post_command_delivery(self, command_id, status, *, payload=None):
                    return {}

            class Manager:
                def __init__(self):
                    self.slot_manager = SimpleNamespace(list_records=lambda: [], metrics_snapshot=lambda: {})

                def submit_and_wait(self, *args, **kwargs):
                    raise AssertionError("unsupported broker should not dispatch")

            class Publisher:
                def publish_async(self, event):
                    events.append(event)

            manager = Manager()
            service = RunnerControlPlaneService(env, manager, backend_client=Backend(), publisher=Publisher())
            result = service.handle_command_message(
                {
                    "command_type": "START_BOT",
                    "command_id": "cmd-start-exness",
                    "account": {"account_id": "acct-exness"},
                    "deployment_id": "dep-exness",
                    "runner_id": "runner-win-02",
                    "bot": {"bot_name": "demo", "entrypoint": "main.py"},
                }
            )

            self.assertEqual(result.status, "failed")
            self.assertEqual(result.payload["reason"], "broker_not_supported_on_runner")
            self.assertEqual(events[-1].event_type, EventType.COMMAND_REJECTED)
            self.assertEqual(events[-1].payload["command_server"], "Exness-MT5Trial17")

    def test_control_plane_dispatches_supported_login_broker(self) -> None:
        with TemporaryDirectory() as tmp_dir:
            env = SimpleNamespace(
                node_id="runner-win-02",
                redis_url="redis://127.0.0.1:1/0",
                runner_command_queue_key="mt5:runner:runner-win-02:commands",
                storage_dir=Path(tmp_dir),
                command_execution_timeout_sec=10.0,
                runner_pool="dbg",
                supported_brokers=["dbg"],
                supported_mt5_servers=["DBGMarkets-Live"],
            )
            deliveries = []
            submitted = []

            class Backend:
                enabled = True

                def post_command_delivery(self, command_id, status, *, payload=None):
                    deliveries.append((command_id, status, dict(payload or {})))
                    return {}

            class Manager:
                def submit_and_wait(self, command, *, timeout_sec=None):
                    submitted.append(command)
                    return {"accepted": True, "slot_id": "slot-01"}

            service = RunnerControlPlaneService(env, Manager(), backend_client=Backend(), publisher=None)
            result = service.handle_command_message(
                {
                    "command_type": "RESERVE_OR_LOGIN_SLOT",
                    "command_id": "cmd-dbg",
                    "account": {
                        "account_id": "acct-dbg",
                        "broker": "DBG Markets",
                        "server": "DBGMarkets-Live",
                    },
                    "deployment_id": "dep-dbg",
                    "runner_id": "runner-win-02",
                }
            )

            self.assertEqual(result.status, "acknowledged")
            self.assertEqual(len(submitted), 1)
            self.assertEqual(deliveries[0][1], "dispatched")
            self.assertEqual(deliveries[-1][1], "acknowledged")

    def test_control_plane_dispatches_supported_exness_login_broker(self) -> None:
        with TemporaryDirectory() as tmp_dir:
            env = SimpleNamespace(
                node_id="runner-win-03",
                redis_url="redis://127.0.0.1:1/0",
                runner_command_queue_key="mt5:runner:runner-win-03:commands",
                storage_dir=Path(tmp_dir),
                command_execution_timeout_sec=10.0,
                runner_pool="exness",
                supported_brokers=["exness"],
                supported_mt5_servers=["Exness-MT5Trial17"],
            )
            deliveries = []
            submitted = []

            class Backend:
                enabled = True

                def post_command_delivery(self, command_id, status, *, payload=None):
                    deliveries.append((command_id, status, dict(payload or {})))
                    return {}

            class Manager:
                def submit_and_wait(self, command, *, timeout_sec=None):
                    submitted.append(command)
                    return {"accepted": True, "slot_id": "slot-01"}

            service = RunnerControlPlaneService(env, Manager(), backend_client=Backend(), publisher=None)
            result = service.handle_command_message(
                {
                    "command_type": "RESERVE_OR_LOGIN_SLOT",
                    "command_id": "cmd-exness-ok",
                    "account": {
                        "account_id": "acct-exness",
                        "broker": "Exness",
                        "server": "Exness-MT5Trial17",
                    },
                    "deployment_id": "dep-exness",
                    "runner_id": "runner-win-03",
                }
            )

            self.assertEqual(result.status, "acknowledged")
            self.assertEqual(len(submitted), 1)
            self.assertEqual(deliveries[0][1], "dispatched")
            self.assertEqual(deliveries[-1][1], "acknowledged")

    def test_control_plane_rejects_dbg_login_on_exness_runner(self) -> None:
        with TemporaryDirectory() as tmp_dir:
            env = SimpleNamespace(
                node_id="runner-win-03",
                redis_url="redis://127.0.0.1:1/0",
                runner_command_queue_key="mt5:runner:runner-win-03:commands",
                storage_dir=Path(tmp_dir),
                command_execution_timeout_sec=10.0,
                runner_pool="exness",
                supported_brokers=["exness"],
                supported_mt5_servers=["Exness-MT5Trial17"],
            )
            deliveries = []

            class Backend:
                enabled = True

                def post_command_delivery(self, command_id, status, *, payload=None):
                    deliveries.append((command_id, status, dict(payload or {})))
                    return {}

            class Manager:
                def submit_and_wait(self, *args, **kwargs):
                    raise AssertionError("unsupported broker should not dispatch")

            service = RunnerControlPlaneService(env, Manager(), backend_client=Backend(), publisher=None)
            result = service.handle_command_message(
                {
                    "command_type": "RESERVE_OR_LOGIN_SLOT",
                    "command_id": "cmd-dbg-on-exness",
                    "account": {
                        "account_id": "acct-dbg",
                        "broker": "DBG Markets",
                        "server": "DBGMarkets-Live",
                    },
                    "deployment_id": "dep-dbg",
                    "runner_id": "runner-win-03",
                }
            )

            self.assertEqual(result.status, "failed")
            self.assertEqual(result.payload["reason"], "broker_not_supported_on_runner")
            self.assertEqual(deliveries[-1][1], "failed")

    def test_control_plane_does_not_broker_guard_stop_bot(self) -> None:
        with TemporaryDirectory() as tmp_dir:
            env = SimpleNamespace(
                node_id="runner-win-02",
                redis_url="redis://127.0.0.1:1/0",
                runner_command_queue_key="mt5:runner:runner-win-02:commands",
                storage_dir=Path(tmp_dir),
                command_execution_timeout_sec=10.0,
                runner_pool="dbg",
                supported_brokers=["dbg"],
                supported_mt5_servers=["DBGMarkets-Live"],
            )
            submitted = []

            class Backend:
                enabled = True

                def post_command_delivery(self, command_id, status, *, payload=None):
                    return {}

            class Manager:
                def submit_and_wait(self, command, *, timeout_sec=None):
                    submitted.append(command)
                    return {"accepted": True, "slot_id": "slot-01"}

            service = RunnerControlPlaneService(env, Manager(), backend_client=Backend(), publisher=None)
            result = service.handle_command_message(
                {
                    "command_type": "STOP_BOT",
                    "command_id": "cmd-stop-exness-on-dbg",
                    "account": {
                        "account_id": "acct-exness",
                        "broker": "Exness",
                        "server": "Exness-MT5Trial17",
                    },
                    "deployment_id": "dep-exness",
                    "runner_id": "runner-win-02",
                }
            )

            self.assertEqual(result.status, "acknowledged")
            self.assertEqual(len(submitted), 1)

    def test_heartbeat_includes_broker_capabilities_and_slot_metadata(self) -> None:
        env = SimpleNamespace(
            runner_pool="dbg",
            supported_brokers=["dbg"],
            supported_mt5_servers=["DBGMarkets-Live"],
        )
        events = []

        class Publisher:
            def __init__(self):
                self.agent = None

            def publish_async(self, event):
                events.append(event)
                self.agent._stop.set()

        class SlotManager:
            def metrics_snapshot(self):
                return {
                    "slots_total": 1,
                    "slot_inventory": [
                        {"slot_id": "slot-01", "status": "ready"},
                    ],
                }

        publisher = Publisher()
        agent = HeartbeatAgent(
            publisher,
            SlotManager(),
            runner_id="runner-win-02",
            interval_sec=3.0,
            capability_provider=lambda: {
                **broker_capabilities_payload(env),
                "capability_tags": broker_capability_tags(env),
            },
        )
        publisher.agent = agent
        agent._run()

        heartbeat = events[-1]
        self.assertEqual(heartbeat.event_type, EventType.HEARTBEAT)
        self.assertEqual(heartbeat.payload["runner_pool"], "dbg")
        self.assertEqual(heartbeat.payload["supported_brokers"], ["dbg"])
        self.assertEqual(heartbeat.payload["supported_mt5_servers"], ["DBGMarkets-Live"])
        self.assertTrue(heartbeat.payload["capabilities"]["supports_pending_limit_orders"])
        self.assertEqual(heartbeat.payload["capabilities"]["runner_order_contract_version"], 3)
        self.assertEqual(heartbeat.payload["capabilities"]["supported_sl_tp_units"], ["price_distance"])
        self.assertIn("pending_limit_orders", heartbeat.payload["capability_tags"])
        self.assertEqual(heartbeat.payload["slot_inventory"][0]["runner_pool"], "dbg")
        self.assertEqual(heartbeat.payload["slot_inventory"][0]["supported_brokers"], ["dbg"])
        self.assertTrue(heartbeat.payload["slot_inventory"][0]["capabilities"]["supports_limit_orders"])

    def test_print_version_cli(self) -> None:
        out = StringIO()
        with redirect_stdout(out):
            self.assertEqual(print_version_main(["--pretty"]), 0)
        self.assertIn("Windows runner build identity", out.getvalue())

    def test_execution_bridge_atomic_write_retries_locked_replace(self) -> None:
        with TemporaryDirectory() as tmp_dir:
            target = Path(tmp_dir) / "slot_06.json"
            original_replace = Path.replace
            calls = {"count": 0}

            def flaky_replace(self: Path, target_path: Path) -> Path:
                calls["count"] += 1
                if calls["count"] == 1:
                    raise PermissionError("target briefly locked")
                return original_replace(self, target_path)

            with (
                patch.object(Path, "replace", flaky_replace),
                patch("runner.app.shared.execution_bridge_files.time.sleep", return_value=None) as sleep_mock,
            ):
                write_json_atomic(target, {"ok": True})

            self.assertEqual(json.loads(target.read_text(encoding="utf-8")), {"ok": True})
            self.assertEqual(calls["count"], 2)
            sleep_mock.assert_called_once()

    def test_execution_bridge_read_json_retries_transient_locked_file(self) -> None:
        with TemporaryDirectory() as tmp_dir:
            target = Path(tmp_dir) / "slot_06.json"
            target.write_text(json.dumps({"ok": True}), encoding="utf-8")
            original_read_text = Path.read_text
            calls = {"count": 0}

            def flaky_read_text(self: Path, *args, **kwargs) -> str:
                if self == target and calls["count"] == 0:
                    calls["count"] += 1
                    raise PermissionError("target briefly locked")
                calls["count"] += 1
                return original_read_text(self, *args, **kwargs)

            with (
                patch.object(Path, "read_text", flaky_read_text),
                patch("runner.app.shared.execution_bridge_files.time.sleep", return_value=None) as sleep_mock,
            ):
                payload = read_json(target, deadline=time.time() + 1.0, poll_sec=0.01)

            self.assertEqual(payload, {"ok": True})
            self.assertEqual(calls["count"], 2)
            sleep_mock.assert_called_once()

    def test_execution_bridge_read_json_accepts_utf8_bom(self) -> None:
        with TemporaryDirectory() as tmp_dir:
            target = Path(tmp_dir) / "cleanup_pending_slot_06.json"
            target.write_text(json.dumps({"ok": True}), encoding="utf-8-sig")

            payload = read_json(target)

            self.assertEqual(payload, {"ok": True})


if __name__ == "__main__":
    unittest.main()
