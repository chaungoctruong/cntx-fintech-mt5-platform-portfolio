from __future__ import annotations


def bootstrap(*_args, **_kwargs) -> dict[str, object]:
    return {"ready": True, "runtime": "mt5_runner_canary"}
