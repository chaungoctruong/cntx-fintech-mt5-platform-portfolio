from __future__ import annotations

import os
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from runner.app.shared.config import RunnerEnv
from runner.models.slot_runtime import RunnerProfileClass
from runner.schemas.commands import (
    AccountCredentials,
    BotPackageSpec,
    CommandType,
    RunnerCommand,
    RuntimeLanguage,
)


@contextmanager
def runner_test_env(*, max_slots: int = 4, extra_env: dict[str, str] | None = None):
    with TemporaryDirectory() as tmpdir:
        root = Path(tmpdir)
        (root / "templates").mkdir(parents=True, exist_ok=True)
        (root / "templates" / "terminal64.exe").write_text("template-binary", encoding="utf-8")
        env_patch = {
            "NODE_ID": "test-node",
            "TEMPLATES_ROOT": str((root / "templates").resolve()),
            "RUNNER_STORAGE_DIR": str((root / "storage").resolve()),
            "RUNNER_LOGS_DIR": str((root / "logs").resolve()),
            "MT5_MAX_INSTANCES": str(max_slots),
            "MAX_SLOTS": str(max_slots),
            "WARM_POOL_SIZE": "0",
            "FORCE_COLD_START": "1",
            "RUNNER_PROFILE_CLASS": "normal",
            "RUNNER_VERIFICATION_SUBPROCESS_ENABLED": "0",
            "RUNNER_INTERACTIVE_VERIFICATION_HANDOFF_ENABLED": "0",
            "RUNNER_REQUIRE_IPC_READY_FOR_START": "0",
            "RUNNER_REQUIRE_RESIDENT_WORKER_FOR_START": "0",
            "RUNNER_ALWAYS_ON_SLOTS_ENABLED": "0",
            "RUNNER_ALWAYS_ON_SLOT_IDS": "",
            "RUNNER_ALWAYS_ON_SLOT_COUNT": "0",
        }
        if extra_env:
            env_patch.update({str(k): str(v) for k, v in extra_env.items()})
        with patch.dict(os.environ, env_patch, clear=False):
            yield RunnerEnv(), root


def build_command(
    *,
    command_type: CommandType = CommandType.START_BOT,
    account_id: str = "acc-01",
    deployment_id: str = "dep-01",
    runtime_language: RuntimeLanguage = RuntimeLanguage.PYTHON,
    profile_class: RunnerProfileClass = RunnerProfileClass.NORMAL,
    payload: dict | None = None,
) -> RunnerCommand:
    bot = None
    if command_type == CommandType.START_BOT:
        bot = BotPackageSpec(
            bot_name="mean-reversion-bot",
            bot_version="1.2.3",
            runtime_language=runtime_language,
            entrypoint="bots/main.py" if runtime_language == RuntimeLanguage.PYTHON else "bots/main.exe",
            config_path="bots/configs/default.json",
            profile_class=profile_class,
            strategy_tags=["ema", "mt5"],
            resource_hints={"lookback": 200},
        )
    return RunnerCommand(
        command_type=command_type,
        account=AccountCredentials(
            account_id=account_id,
            login=account_id.replace("acc-", "10"),
            password="secret",
            server="Exness-MT5",
            broker="Exness",
        ),
        deployment_id=deployment_id,
        bot=bot,
        payload=dict(payload or {}),
        strategy_params={"ema_fast": 20, "ema_slow": 100},
        broker_metadata={"broker": "Exness"},
    )
