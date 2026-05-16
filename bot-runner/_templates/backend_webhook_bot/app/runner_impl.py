from __future__ import annotations


def run(ctx):
    raise RuntimeError(
        "This backend-owned TradingView bot is catalog-only on Windows. "
        "Do not run it locally on the Windows runner."
    )
