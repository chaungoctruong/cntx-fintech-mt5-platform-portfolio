from __future__ import annotations

import json
import tempfile
import time
import unittest
import urllib.request
from pathlib import Path

from runner.command_channel.listener_api import CommandListenerAPI
from runner.monitoring.runner_metrics import collect_runner_metrics, write_runner_metrics


def _write_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload), encoding="utf-8")


class RunnerMetricsTests(unittest.TestCase):
    def test_metrics_report_does_not_crash_when_files_are_missing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)

            payload = collect_runner_metrics(root, timestamp=1000.0)

            self.assertEqual(payload["runner_id"], "unknown")
            self.assertEqual(payload["running_slots"], 0)
            self.assertEqual(payload["ready_slots"], 0)
            self.assertEqual(payload["event_retry_pending"], 0)
            self.assertIsNone(payload["verification_latency_p50_ms"])

    def test_metrics_report_counts_slot_states(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            registry = root / "runner" / "app" / "storage" / "slot_registry"
            _write_json(registry / "slot_01.json", {"runner_id": "node-metrics", "state": "READY"})
            _write_json(registry / "slot_02.json", {"runner_id": "node-metrics", "state": "DEGRADED"})
            _write_json(registry / "slot_03.json", {"runner_id": "node-metrics", "state": "BROKEN"})
            _write_json(registry / "slot_04.json", {"runner_id": "node-metrics", "state": "VERIFYING"})
            _write_json(root / "logs" / "warm_pool_report.json", {"runner_id": "node-metrics", "running_slots": 4})

            payload = collect_runner_metrics(root, timestamp=1000.0)

            self.assertEqual(payload["runner_id"], "node-metrics")
            self.assertEqual(payload["running_slots"], 4)
            self.assertEqual(payload["ready_slots"], 1)
            self.assertEqual(payload["degraded_slots"], 1)
            self.assertEqual(payload["broken_slots"], 1)
            self.assertEqual(payload["verifying_slots"], 1)

    def test_metrics_use_effective_selected_slots_and_expose_registry_total(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            registry = root / "runner" / "app" / "storage" / "slot_registry"
            selected = [f"slot_{idx:02d}" for idx in range(1, 11)]
            for idx in range(1, 16):
                _write_json(registry / f"slot_{idx:02d}.json", {"runner_id": "node-metrics", "slot_id": f"slot_{idx:02d}", "state": "READY"})
            _write_json(
                root / "logs" / "warm_pool_report.json",
                {
                    "runner_id": "node-metrics",
                    "requested_slot_ids": selected,
                    "running_slots": 10,
                    "slots": [{"slot_id": slot_id, "running": True} for slot_id in selected],
                },
            )

            payload = collect_runner_metrics(root, timestamp=1000.0)

            self.assertEqual(payload["configured_slots"], 10)
            self.assertEqual(payload["selected_slots_count"], 10)
            self.assertEqual(payload["running_slots"], 10)
            self.assertEqual(payload["ready_slots"], 10)
            self.assertEqual(payload["registry_ready_slots_total"], 15)

    def test_metrics_exposes_slot_manager_ipc_readiness_summary(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            summary = {
                "slots_registered": 15,
                "slots_ipc_ready": 1,
                "slots_start_eligible": 1,
                "accepting_new_accounts": True,
                "scale_vps": {
                    "allow_start_on_this_runner": True,
                    "reason": "scale_vps_capacity_available",
                },
            }

            payload = collect_runner_metrics(root, slot_summary=summary, timestamp=1000.0)

            self.assertEqual(payload["slots_registered"], 15)
            self.assertEqual(payload["slots_ipc_ready"], 1)
            self.assertEqual(payload["slots_start_eligible"], 1)
            self.assertTrue(payload["accepting_new_accounts"])
            self.assertTrue(payload["scale_vps"]["allow_start_on_this_runner"])

    def test_metrics_report_redacts_by_omission_and_writes_snapshot(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            now = time.time()
            _write_json(
                root / "runner" / "app" / "storage" / "control_plane" / "verifications" / "1.json",
                {
                    "status": "completed",
                    "completed": True,
                    "received_at": now - 2.0,
                    "callback_started_at": now - 1.0,
                    "queue_payload": {"password": "super-secret-password"},
                },
            )
            output = root / "runner" / "logs" / "runner_metrics.json"

            payload = write_runner_metrics(root, output_path=output)
            text = output.read_text(encoding="utf-8")

            self.assertTrue(output.is_file())
            self.assertNotIn("super-secret-password", text)
            self.assertNotIn("password", text.lower())
            self.assertEqual(payload["verification_latency_p50_ms"], 1000.0)

    def test_command_listener_exposes_read_only_metrics_endpoint(self) -> None:
        listener = CommandListenerAPI(
            "127.0.0.1",
            0,
            metrics_provider=lambda: {"runner_id": "node-http", "ready_slots": 2},
        )
        listener.start()
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{listener.port}/ops/metrics", timeout=5) as response:
                payload = json.loads(response.read().decode("utf-8"))
            self.assertEqual(response.status, 200)
            self.assertEqual(payload["runner_id"], "node-http")
            self.assertEqual(payload["ready_slots"], 2)
        finally:
            listener.stop()


if __name__ == "__main__":
    unittest.main()
