from __future__ import annotations

import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from runner.mt5_executor.direct_ea_runtime import (
    direct_ea_runtime_enabled,
    prepare_direct_ea_slot,
    resolve_direct_ea_spec,
)


class _Log:
    def info(self, *args, **kwargs) -> None:
        pass

    def warning(self, *args, **kwargs) -> None:
        pass

    def debug(self, *args, **kwargs) -> None:
        pass


def _read_utf16(path: Path) -> str:
    return path.read_text(encoding="utf-16le", errors="ignore")


def _base_job(package_dir: Path) -> dict:
    return {
        "cmd_type": "start_bot",
        "bot_id": "sample_ea",
        "bot_code": "sample_ea",
        "strategy_id": "sample_ea",
        "bot_version": "0.1.0",
        "catalog_lane": "bot_ea",
        "bot_type": "mt5_ea_runtime",
        "execution_owner": "windows_runner",
        "windows_role": "mt5_ea_runtime",
        "requires_executor_slot": True,
        "runtime_language": "adapter",
        "entrypoint": "mql5/Experts/CNTX/SampleEA.ex5",
        "package_dir": str(package_dir),
        "deployment_id": "dep-1",
        "account_id": "acct-1",
        "account_login": "123456",
        "account_server": "Exness-Test",
        "slot_id": "slot_01",
        "runner_id": "runner-win-01",
        "cmd_id": "cmd-1",
        "trace_id": "trace-1",
        "symbol": "XAUUSDm",
        "payload": {"symbol": "XAUUSDm", "password": "do-not-leak"},
        "strategy_params": {"timeframe": "M1"},
        "ea": {
            "expert_name": "SampleEA",
            "artifact_path": "mql5/Experts/CNTX/SampleEA.ex5",
            "source_path": "mql5/Experts/CNTX/SampleEA.mq5",
            "preset_template_path": "presets/default.set",
            "chart_timeframe_default": "M5",
        },
        "resource_hints": {"lane": "bot_ea", "requires_mt5": True},
    }


class DirectEARuntimeTests(unittest.TestCase):
    def test_prepare_direct_ea_slot_deploys_ex5_preset_and_startup_config_only(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            package = root / "bot-ea" / "sample_ea"
            artifact = package / "mql5" / "Experts" / "CNTX" / "SampleEA.ex5"
            source = artifact.with_suffix(".mq5")
            preset = package / "presets" / "default.set"
            artifact.parent.mkdir(parents=True)
            artifact.write_bytes(b"compiled-ex5")
            source.write_text("// source stays in package", encoding="utf-8")
            preset.parent.mkdir(parents=True)
            preset.write_text("Lots=0.01\r\n", encoding="ascii")

            slot = root / "slot_01"
            config = slot / "config" / "config.ini"
            config.parent.mkdir(parents=True)
            config.write_text("[Common]\r\nLogin=123456\r\n", encoding="utf-16le")

            result = prepare_direct_ea_slot(
                slot_dir=str(slot),
                config_path=str(config),
                job=_base_job(package),
                log=_Log(),
            )

            target_ex5 = slot / "MQL5" / "Experts" / "CNTX" / "SampleEA.ex5"
            target_mq5 = target_ex5.with_suffix(".mq5")
            target_preset = slot / "MQL5" / "Presets" / "SampleEA.set"
            self.assertTrue(target_ex5.is_file())
            self.assertEqual(target_ex5.read_bytes(), b"compiled-ex5")
            self.assertFalse(target_mq5.exists())
            self.assertTrue(target_preset.is_file())
            text = _read_utf16(config)
            self.assertIn("Expert=CNTX\\SampleEA", text)
            self.assertIn("ExpertParameters=SampleEA.set", text)
            self.assertIn("Symbol=XAUUSDm", text)
            self.assertIn("Period=M1", text)
            self.assertIn("AllowLiveTrading=1", text)
            context = json.loads(Path(result["runtime_context_path"]).read_text(encoding="utf-8"))
            self.assertEqual(context["mode"], "direct_mt5_ea")
            self.assertEqual(context["payload"]["password"], "***redacted***")

    def test_missing_ex5_rejects_without_falling_back_to_source(self) -> None:
        with TemporaryDirectory() as tmp:
            package = Path(tmp) / "bot-ea" / "sample_ea"
            source = package / "mql5" / "Experts" / "CNTX" / "SampleEA.mq5"
            source.parent.mkdir(parents=True)
            source.write_text("// source only", encoding="utf-8")
            preset = package / "presets" / "default.set"
            preset.parent.mkdir(parents=True)
            preset.write_text("Lots=0.01\r\n", encoding="ascii")

            with self.assertRaisesRegex(FileNotFoundError, "direct_ea_artifact_missing"):
                resolve_direct_ea_spec(_base_job(package))

    def test_mq5_entrypoint_is_rejected(self) -> None:
        with TemporaryDirectory() as tmp:
            package = Path(tmp) / "bot-ea" / "sample_ea"
            source = package / "mql5" / "Experts" / "CNTX" / "SampleEA.mq5"
            source.parent.mkdir(parents=True)
            source.write_text("// source", encoding="utf-8")
            job = _base_job(package)
            job["entrypoint"] = "mql5/Experts/CNTX/SampleEA.mq5"
            job["ea"] = {"artifact_path": "mql5/Experts/CNTX/SampleEA.mq5"}

            with self.assertRaisesRegex(RuntimeError, "direct_ea_artifact_must_be_ex5"):
                resolve_direct_ea_spec(job)

    def test_direct_ea_runtime_classifier_gate(self) -> None:
        with TemporaryDirectory() as tmp:
            job = _base_job(Path(tmp) / "sample_ea")
            self.assertTrue(direct_ea_runtime_enabled(job))
            job["catalog_lane"] = "backend_webhook"
            job["bot_type"] = "backend_webhook_signal"
            job["windows_role"] = "mt5_executor_only"
            self.assertFalse(direct_ea_runtime_enabled(job))


if __name__ == "__main__":
    unittest.main()
