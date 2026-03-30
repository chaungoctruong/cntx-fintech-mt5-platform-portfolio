from pathlib import Path

FUNC = r'''

def _warn_open_margin_shortfall(symbol: str, order_type: int, volume: float, price: float) -> None:
    try:
        calc = getattr(mt5, "order_calc_margin", None)
        if not callable(calc):
            return
        ai = mt5.account_info()
        if ai is None:
            return
        free = float(getattr(ai, "margin_free", 0.0) or 0.0)
        need = float(calc(order_type, symbol, float(volume), float(price)) or 0.0)
        if need <= 0:
            return
        if free < need * 1.08:
            log.warning(
                "[RUN][MARGIN] margin_free=%.2f can_du_khoang=%.2f cho %s lot=%s — thieu tien (10019); giam ENTRY_LOT trong bot_framework.env hoac nap demo",
                free,
                need,
                symbol,
                volume,
            )
    except Exception:
        pass

'''

OLD = """    if tp > 0.0:
        req[\"tp\"] = tp
    return _send_request(req, label=\"open_market\")


def _dispatch_action_locally"""

NEW = """    if tp > 0.0:
        req[\"tp\"] = tp
    _warn_open_margin_shortfall(symbol, order_type, volume, float(price or 0.0))
    return _send_request(req, label=\"open_market\")


def _dispatch_action_locally"""

ANCHOR = "def _dispatch_log_action(action: Any) -> None:"


def main() -> None:
    root = Path(__file__).resolve().parents[1]
    for sub in (
        root.parent / "engineer" / "XAUUSD-DCA-SNIFF" / "src" / "app" / "runner_impl.py",
        root.parent / "engineer" / "XAUUSD-hdf-SNIFF" / "src" / "app" / "runner_impl.py",
    ):
        p = sub.resolve()
        if not p.exists():
            print("missing", p)
            continue
        t = p.read_text(encoding="utf-8")
        if "_warn_open_margin_shortfall" in t:
            print(p.name, "already patched")
            continue
        if ANCHOR not in t or OLD not in t:
            print(p.name, "pattern missing")
            continue
        t = t.replace(ANCHOR, FUNC + ANCHOR, 1)
        t = t.replace(OLD, NEW, 1)
        p.write_text(t, encoding="utf-8")
        print(p.name, "ok")


if __name__ == "__main__":
    main()
