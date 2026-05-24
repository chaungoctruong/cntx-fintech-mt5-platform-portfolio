from __future__ import annotations

import unittest

from runner.schemas.bot_runtime_classifier import BotRuntimeKind, classify_bot_runtime
from runner.schemas.commands import (
    AccountCredentials,
    BotPackageSpec,
    CommandType,
    RunnerCommand,
    is_backend_webhook_signal_bot,
    is_mt5_ea_runtime_bot,
    is_mt5_executor_only_bot,
)


def _start_command(bot: BotPackageSpec) -> RunnerCommand:
    return RunnerCommand(
        command_type=CommandType.START_BOT,
        account=AccountCredentials(account_id="132", login="463422165", server="Exness-MT5Trial17"),
        deployment_id="824",
        slot_id="slot_01",
        bot=bot,
    )


class BotRuntimeClassifierTest(unittest.TestCase):
    def test_windows_python_mt5_bot_is_not_backend_signal_executor(self) -> None:
        command = _start_command(
            BotPackageSpec(
                bot_name="Windows Python MT5 Bot",
                entrypoint="app.runner_impl:run",
                bot_type="windows_python_mt5_runtime",
                execution_owner="windows_runner",
                windows_role="python_mt5_runtime",
                requires_executor_slot=True,
                resource_hints={
                    "bot_type": "windows_python_mt5_runtime",
                    "execution_owner": "windows_runner",
                    "windows_role": "python_mt5_runtime",
                    "requires_executor_slot": True,
                },
            )
        )

        classification = classify_bot_runtime(command)

        self.assertIs(classification.kind, BotRuntimeKind.WINDOWS_PYTHON_MT5)
        self.assertTrue(classification.requires_executor_slot)
        self.assertFalse(is_backend_webhook_signal_bot(command))
        self.assertFalse(is_mt5_executor_only_bot(command))

    def test_backend_webhook_mt5_executor_bot_keeps_executor_classification(self) -> None:
        command = _start_command(
            BotPackageSpec(
                bot_name="DBG Signal Bot",
                entrypoint="app.runner_impl:run",
                bot_type="backend_webhook_signal",
                execution_owner="linux_backend",
                windows_role="mt5_executor_only",
                requires_executor_slot=True,
                resource_hints={
                    "bot_type": "backend_webhook_signal",
                    "execution_owner": "linux_backend",
                    "windows_role": "mt5_executor_only",
                    "requires_executor_slot": True,
                },
            )
        )

        classification = classify_bot_runtime(command)

        self.assertIs(classification.kind, BotRuntimeKind.MT5_EXECUTOR_ONLY)
        self.assertTrue(is_backend_webhook_signal_bot(command))
        self.assertTrue(is_mt5_executor_only_bot(command))

    def test_linux_backend_signal_role_keeps_backend_signal_classification(self) -> None:
        command = _start_command(
            BotPackageSpec(
                bot_name="Backend Signal Bot",
                entrypoint="app.runner_impl:run",
                execution_owner="linux_backend",
                windows_role="backend_webhook_signal_executor",
                requires_executor_slot=False,
            )
        )

        classification = classify_bot_runtime(command)

        self.assertIs(classification.kind, BotRuntimeKind.BACKEND_WEBHOOK_SIGNAL)
        self.assertTrue(is_backend_webhook_signal_bot(command))
        self.assertFalse(is_mt5_executor_only_bot(command))

    def test_generic_windows_runner_slot_bot_is_not_backend_signal_executor(self) -> None:
        command = _start_command(
            BotPackageSpec(
                bot_name="Windows Slot Bot",
                entrypoint="app.runner_impl:run",
                execution_owner="windows_runner",
                requires_executor_slot=True,
            )
        )

        classification = classify_bot_runtime(command)

        self.assertIs(classification.kind, BotRuntimeKind.WINDOWS_RUNNER)
        self.assertTrue(classification.requires_executor_slot)
        self.assertFalse(is_backend_webhook_signal_bot(command))
        self.assertFalse(is_mt5_executor_only_bot(command))

    def test_mt5_ea_runtime_is_distinct_from_webhook_and_python_runtime(self) -> None:
        command = _start_command(
            BotPackageSpec(
                bot_id="sample_ea",
                bot_code="sample_ea",
                bot_name="Sample EA",
                entrypoint="mql5/Experts/CNTX/SampleEA.ex5",
                runtime_language="adapter",
                catalog_lane="bot_ea",
                bot_type="mt5_ea_runtime",
                execution_owner="windows_runner",
                windows_role="mt5_ea_runtime",
                requires_executor_slot=True,
                ea={"artifact_path": "mql5/Experts/CNTX/SampleEA.ex5"},
                resource_hints={"lane": "bot_ea", "requires_mt5": True},
            )
        )

        classification = classify_bot_runtime(command)

        self.assertIs(classification.kind, BotRuntimeKind.MT5_EA_RUNTIME)
        self.assertEqual(classification.catalog_lane, "bot_ea")
        self.assertTrue(is_mt5_ea_runtime_bot(command))
        self.assertFalse(is_backend_webhook_signal_bot(command))
        self.assertFalse(is_mt5_executor_only_bot(command))

    def test_active_job_payload_with_windows_python_hints_is_local_runtime(self) -> None:
        classification = classify_bot_runtime(
            {
                "strategy_id": "Windows Python MT5 Bot",
                "entrypoint": "app.runner_impl:run",
                "resource_hints": {
                    "bot_type": "windows_python_mt5_runtime",
                    "execution_owner": "windows_runner",
                    "windows_role": "python_mt5_runtime",
                    "requires_executor_slot": True,
                },
            }
        )

        self.assertIs(classification.kind, BotRuntimeKind.WINDOWS_PYTHON_MT5)
        self.assertTrue(classification.requires_executor_slot)
        self.assertFalse(classification.is_backend_signal_executor)


if __name__ == "__main__":
    unittest.main()
