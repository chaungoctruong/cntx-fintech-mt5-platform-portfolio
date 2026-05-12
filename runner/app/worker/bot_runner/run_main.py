from __future__ import annotations

"""Compatibility wrapper for the START_BOT runtime orchestrator.

The implementation lives under ``run_main_flow/`` so the Windows MT5 bot
runtime can be debugged by area without putting every lifecycle concern in one
large file. Keep this module as the stable import surface:

    from runner.app.worker.bot_runner.run_main import run_bot
"""

from .run_main_flow.orchestrator import run_bot

__all__ = ["run_bot"]
