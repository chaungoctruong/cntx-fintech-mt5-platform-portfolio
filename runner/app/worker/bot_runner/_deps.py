"""Optional / lazy-friendly imports shared by bot_runner submodules."""
from __future__ import annotations

try:
    from worker.mt5_surgeon import kill_existing_terminal, prepare_files
except Exception:
    from runner.app.worker.mt5_surgeon import kill_existing_terminal, prepare_files

try:
    from worker._mt5_warm_hot_swap_helpers import (
        hot_swap_precheck,
        mt5_login_with_timeout,
        verify_login_session,
    )
except Exception:
    from runner.app.worker._mt5_warm_hot_swap_helpers import (
        hot_swap_precheck,
        mt5_login_with_timeout,
        verify_login_session,
    )

try:
    import MetaTrader5 as mt5
except ImportError:
    mt5 = None

try:
    import redis as redis_lib
except ImportError:
    redis_lib = None
