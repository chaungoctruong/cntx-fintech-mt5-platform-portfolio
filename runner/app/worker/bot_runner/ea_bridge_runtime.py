from __future__ import annotations

"""Backward-compatible import shim for the MT5 EA bridge runtime.

The implementation lives in :mod:`runner.mt5_executor.ea_bridge_runtime`.
Keep this module only so older imports do not break; new production code should
import from ``runner.mt5_executor`` to avoid coupling EA execution to local bot
strategy runtime naming.
"""

from runner.mt5_executor import ea_bridge_runtime as _impl

__all__ = [name for name in dir(_impl) if not name.startswith("__")]
globals().update({name: getattr(_impl, name) for name in __all__})
