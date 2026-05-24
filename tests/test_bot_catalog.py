from __future__ import annotations

import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from runner.control_plane.bot_catalog import bot_catalog_payload_fields, discover_bot_catalogs


def _write_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2), encoding="utf-8")


def _write_policy(root: Path, *, lane: str) -> None:
    _write_json(
        root / "_catalog_policy.json",
        {
            "schema_version": 1,
            "catalog_lane": lane,
            "manifest_required": True,
            "manifest_name": "bot_manifest.json",
            "skip_prefixes": ["_", "."],
        },
    )


class BotCatalogTests(unittest.TestCase):
    def test_discovers_backend_and_ea_catalog_roots_without_importing_code(self) -> None:
        with TemporaryDirectory() as tmp:
            base = Path(tmp)
            bot_runner = base / "bot-runner"
            bot_ea = base / "bot-ea"
            _write_policy(bot_runner, lane="backend_webhook")
            _write_policy(bot_ea, lane="bot_ea")
            _write_json(
                bot_runner / "gsalgovip" / "bot_manifest.json",
                {
                    "bot_id": "gsalgovip",
                    "bot_code": "gsalgovip",
                    "bot_name": "GsAlgo VIP",
                    "version": "0.3.0",
                    "runtime_language": "python",
                    "entrypoint": "app.runner_impl:run",
                    "config_path": "config/default.json",
                    "bot_type": "backend_webhook_signal",
                    "execution_owner": "linux_backend",
                    "windows_role": "mt5_executor_only",
                    "requires_executor_slot": True,
                    "resource_hints": {"lane": "backend_webhook"},
                },
            )
            _write_json(
                bot_ea / "sample_ea" / "bot_manifest.json",
                {
                    "bot_id": "sample_ea",
                    "bot_code": "sample_ea",
                    "bot_name": "Sample EA",
                    "version": "0.1.0",
                    "catalog_lane": "bot_ea",
                    "runtime_language": "adapter",
                    "entrypoint": "mql5/Experts/CNTX/SampleEA.ex5",
                    "config_path": "config/default.json",
                    "bot_type": "mt5_ea_runtime",
                    "execution_owner": "windows_runner",
                    "windows_role": "mt5_ea_runtime",
                    "requires_executor_slot": True,
                    "ea": {
                        "expert_name": "SampleEA",
                        "artifact_path": "mql5/Experts/CNTX/SampleEA.ex5",
                    },
                    "resource_hints": {"lane": "bot_ea", "requires_mt5": True},
                },
            )
            _write_json(
                bot_ea / "_templates" / "ignored_template" / "bot_manifest.json",
                {"bot_id": "ignored"},
            )

            catalog = discover_bot_catalogs([bot_runner, bot_ea])
            fields = bot_catalog_payload_fields(catalog)

            self.assertEqual(catalog["source"], "disk_multi")
            self.assertEqual(catalog["count"], 2)
            self.assertEqual(fields["available_bots"], ["gsalgovip", "sample_ea"])
            ea_entry = next(item for item in catalog["bots"] if item["bot_code"] == "sample_ea")
            self.assertEqual(ea_entry["catalog_lane"], "bot_ea")
            self.assertEqual(ea_entry["windows_role"], "mt5_ea_runtime")
            self.assertEqual(ea_entry["ea"]["artifact_path"], "mql5/Experts/CNTX/SampleEA.ex5")
            self.assertEqual(ea_entry["catalog_root"], "bot-ea")


if __name__ == "__main__":
    unittest.main()
