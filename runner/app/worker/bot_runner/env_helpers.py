from __future__ import annotations

from typing import Any


def _runner_env_storage() -> Any:
    try:
        from shared.config import RunnerEnv

        return RunnerEnv()
    except Exception:
        from runner.app.shared.config import RunnerEnv

        return RunnerEnv()


def _warm_inbox_after_ttl(cfg: Any) -> bool:
    if getattr(cfg, "idle_template_mode", False) or getattr(cfg, "disable_warm_standby", False):
        return False
    return True


def _warm_inbox_after_detach(cfg: Any) -> bool:
    if getattr(cfg, "idle_template_mode", False) or getattr(cfg, "disable_warm_standby", False):
        return False
    if getattr(cfg, "kill_terminal_on_detach", False):
        return False
    return True
