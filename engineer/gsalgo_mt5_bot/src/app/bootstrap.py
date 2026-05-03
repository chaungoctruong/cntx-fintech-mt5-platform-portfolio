from __future__ import annotations

# Required runtime wrapper marker.
# The Windows worker strategy loader resolves START jobs by strategy_id under
# engineer/<strategy_id>/src/app.  GsAlgo strategy code lives in bot-trading,
# but this thin wrapper is the stable product contract that bridges the worker
# loader to that external package.  Do not delete during cleanup unless the
# worker loader contract is changed and tested end-to-end.

BOT_CODE = "gsalgo_mt5_bot"
