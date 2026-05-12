from __future__ import annotations

import os
from typing import Any

from ...events import _make_error_event, _push_event


def local_bot_trading_is_locked(
    *,
    job: dict[str, Any],
    log: Any,
    profile_id: str,
    slot_id: str,
    strategy_id: str,
    stop_hb: Any,
    worker_exec_bridge_thread: Any,
) -> bool:
    """Return True when Windows local bot-trading execution must stay locked.

    Context: production bot execution is currently routed through the Linux
    backend TradingView webhook flow. Keep this Windows runner from loading and
    running bot-trading/<bot_code>/app/runner_impl.py locally, otherwise the
    same account/deployment can be driven by two execution paths.

    Manual unlock checklist for a future agent/operator:
    1. Confirm the Linux TradingView webhook/backend flow no longer owns this
       account/deployment execution path.
    2. Set RUNNER_ENABLE_LOCAL_BOT_TRADING=1 in .env.
    3. Restart the Windows runner worker/service so this env var is reloaded.
    4. Watch logs for "[LOCAL_BOT_TRADING_LOCK] unlocked" before testing.
    """

    unlocked = str(os.getenv("RUNNER_ENABLE_LOCAL_BOT_TRADING", "0")).strip().lower() in (
        "1",
        "true",
        "yes",
        "on",
    )
    if unlocked:
        log.warning(
            "[LOCAL_BOT_TRADING_LOCK] unlocked profile_id=%s slot_id=%s strategy_id=%s",
            profile_id,
            slot_id,
            strategy_id,
        )
        return False

    log.warning(
        "[LOCAL_BOT_TRADING_LOCK] locked profile_id=%s slot_id=%s strategy_id=%s "
        "reason=linux_tradingview_webhook_backend_owns_execution",
        profile_id,
        slot_id,
        strategy_id,
    )
    _push_event(
        _make_error_event(
            job,
            "local_bot_trading_locked",
            "Windows local bot-trading execution is locked; Linux TradingView webhook backend owns execution",
            "start_bot",
        )
    )
    stop_hb.set()
    if worker_exec_bridge_thread is not None:
        try:
            worker_exec_bridge_thread.join(timeout=2.0)
        except Exception:
            pass
    return True
