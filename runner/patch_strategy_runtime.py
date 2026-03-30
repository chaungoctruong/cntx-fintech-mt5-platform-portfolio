from pathlib import Path

p = Path(__file__).resolve().parent / "app" / "worker" / "bot_runner" / "strategy.py"
t = p.read_text(encoding="utf-8")
old = """def _runtime_has_mt5_context(job: dict[str, Any], mt5_cfg_ctx: Any = None) -> bool:
    if mt5_cfg_ctx is not None:
        return True
    return any(
        job.get(k)
        for k in (
            \"account_login\",
            \"login\",
            \"account_server\",
            \"server\",
            \"terminal_path\",
            \"mt5_path\",
        )
    )"""
new = """def _runtime_has_mt5_context(job: dict[str, Any], mt5_cfg_ctx: Any = None) -> bool:
    if mt5_cfg_ctx is not None:
        return True
    try:
        ti_fn = getattr(mt5, \"terminal_info\", None)
        if callable(ti_fn) and ti_fn() is not None:
            return True
    except Exception:
        pass
    return any(
        job.get(k)
        for k in (
            \"account_login\",
            \"login\",
            \"account_server\",
            \"server\",
            \"terminal_path\",
            \"mt5_path\",
        )
    )"""
if old not in t:
    raise SystemExit("block not found")
p.write_text(t.replace(old, new, 1), encoding="utf-8")
print("ok")
