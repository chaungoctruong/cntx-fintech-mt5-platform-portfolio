"""One-shot probe to compare MT5 bar-fetching APIs against a live broker.

Usage:
    python runner\\tools\\probe_copy_rates_from.py

Safety:
- Attaches to an EXISTING terminal via path; does NOT spawn or kill any terminal.
- Performs ONLY read operations (copy_rates_*, account_info, terminal_info, symbol_info).
- Never calls order_send / order_close / order_modify / order_check.
- mt5.shutdown() at the end ends only this Python IPC channel; the terminal stays alive.
- Exits non-zero on any failure so the caller can decide.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import MetaTrader5 as mt5

DEFAULT_TERMINAL = r"C:\hatang\engineer\slots\slot_01\terminal64.exe"
DEFAULT_SYMBOL = "XAUUSD.G"
DEFAULT_TARGET = 5001


def _safe_int(value, default=0):
    try:
        return int(value or default)
    except (TypeError, ValueError):
        return default


def _try_attach(terminal_path: str, login: int | None, password: str | None, server: str | None) -> bool:
    kwargs: dict = {"path": terminal_path}
    if login:
        kwargs["login"] = int(login)
    if password:
        kwargs["password"] = password
    if server:
        kwargs["server"] = server
    ok = mt5.initialize(**kwargs)
    if not ok:
        print(f"[INIT] FAIL kwargs_keys={sorted(kwargs.keys())} last_error={mt5.last_error()}", flush=True)
    return ok


def _summarize_rates(label: str, rates) -> dict:
    if rates is None:
        info = {"label": label, "len": None, "last_error": str(mt5.last_error())}
        print(f"[{label}] rates=None last_error={mt5.last_error()}", flush=True)
        return info
    n = len(rates)
    if n == 0:
        info = {"label": label, "len": 0, "last_error": str(mt5.last_error())}
        print(f"[{label}] len=0 last_error={mt5.last_error()}", flush=True)
        return info
    first_ts = int(rates[0]["time"])
    last_ts = int(rates[-1]["time"])
    span_minutes = max(0, (last_ts - first_ts) // 60)
    info = {
        "label": label,
        "len": n,
        "first_time_utc": datetime.fromtimestamp(first_ts, tz=timezone.utc).isoformat(),
        "last_time_utc": datetime.fromtimestamp(last_ts, tz=timezone.utc).isoformat(),
        "span_minutes": span_minutes,
    }
    print(
        f"[{label}] len={n} first_utc={info['first_time_utc']} last_utc={info['last_time_utc']} span_min={span_minutes}",
        flush=True,
    )
    return info


def main() -> int:
    parser = argparse.ArgumentParser(description="Probe MT5 bar-fetch APIs (read-only).")
    parser.add_argument("--terminal", default=DEFAULT_TERMINAL, help="Path to terminal64.exe to attach.")
    parser.add_argument("--symbol", default=DEFAULT_SYMBOL, help="Symbol to query.")
    parser.add_argument("--target-bars", type=int, default=DEFAULT_TARGET, help="Number of bars to request.")
    parser.add_argument("--login", type=int, default=None, help="Optional explicit login (else attach existing session).")
    parser.add_argument("--password", default=None, help="Optional password (only if --login set).")
    parser.add_argument("--server", default=None, help="Optional server (only if --login set).")
    parser.add_argument("--lookback-days", type=int, default=7, help="copy_rates_range lookback window in days.")
    parser.add_argument("--report", default=str(Path(__file__).resolve().parents[1] / "logs" / "probe_copy_rates_from.json"))
    args = parser.parse_args()

    report = {
        "args": {
            "terminal": args.terminal,
            "symbol": args.symbol,
            "target_bars": args.target_bars,
            "lookback_days": args.lookback_days,
            "login_provided": bool(args.login),
        },
        "started_at_utc": datetime.now(timezone.utc).isoformat(),
        "results": {},
        "diagnostics": {},
    }

    if not Path(args.terminal).exists():
        print(f"[ERROR] terminal path does not exist: {args.terminal}", flush=True)
        report["error"] = "terminal_path_missing"
        Path(args.report).parent.mkdir(parents=True, exist_ok=True)
        Path(args.report).write_text(json.dumps(report, indent=2), encoding="utf-8")
        return 2

    print(f"[INIT] attaching to terminal={args.terminal}", flush=True)
    attach_ok = _try_attach(args.terminal, args.login, args.password, args.server)
    if not attach_ok:
        report["error"] = "mt5_initialize_failed"
        report["last_error"] = list(mt5.last_error())
        Path(args.report).parent.mkdir(parents=True, exist_ok=True)
        Path(args.report).write_text(json.dumps(report, indent=2), encoding="utf-8")
        return 3

    try:
        terminal_info = mt5.terminal_info()
        account_info = mt5.account_info()
        symbol_info = mt5.symbol_info(args.symbol)

        diag = {
            "terminal_connected": bool(terminal_info and getattr(terminal_info, "connected", False)),
            "terminal_company": getattr(terminal_info, "company", "") if terminal_info else "",
            "terminal_path": getattr(terminal_info, "path", "") if terminal_info else "",
            "account_login": getattr(account_info, "login", None) if account_info else None,
            "account_server": getattr(account_info, "server", "") if account_info else "",
            "account_company": getattr(account_info, "company", "") if account_info else "",
            "symbol_present": symbol_info is not None,
            "symbol_visible": bool(getattr(symbol_info, "visible", False)) if symbol_info else False,
        }
        print(f"[DIAG] {json.dumps(diag, ensure_ascii=False)}", flush=True)
        report["diagnostics"] = diag

        if symbol_info is not None and not getattr(symbol_info, "visible", False):
            mt5.symbol_select(args.symbol, True)

        tick = mt5.symbol_info_tick(args.symbol)
        print(
            f"[TICK] symbol={args.symbol} bid={getattr(tick, 'bid', None)} ask={getattr(tick, 'ask', None)} time={getattr(tick, 'time', None)}",
            flush=True,
        )
        report["diagnostics"]["tick"] = {
            "bid": getattr(tick, "bid", None),
            "ask": getattr(tick, "ask", None),
            "time": getattr(tick, "time", None),
        }

        target = max(1, int(args.target_bars))

        for label, count in (
            ("pos_5", 5),
            ("pos_100", 100),
            ("pos_200", 200),
            ("pos_300", 300),
            ("pos_500", 500),
            ("pos_750", 750),
            ("pos_999", 999),
            ("pos_1000", 1000),
            ("pos_1001", 1001),
            ("pos_2000", 2000),
        ):
            r = mt5.copy_rates_from_pos(args.symbol, mt5.TIMEFRAME_M1, 0, count)
            report["results"][label] = _summarize_rates(label, r)

        for label, count in (
            ("from_500", 500),
            ("from_1000", 1000),
            ("from_2000", 2000),
            ("from_5001", 5001),
        ):
            anchor = datetime.now(timezone.utc)
            r = mt5.copy_rates_from(args.symbol, mt5.TIMEFRAME_M1, anchor, count)
            report["results"][label] = _summarize_rates(label, r)

        print(f"\n[TEST 1/4] copy_rates_from_pos({args.symbol!r}, M1, 1, {target})  (chart-buffer-bound)", flush=True)
        rates_pos = mt5.copy_rates_from_pos(args.symbol, mt5.TIMEFRAME_M1, 1, target)
        report["results"]["copy_rates_from_pos"] = _summarize_rates("copy_rates_from_pos", rates_pos)

        print(f"\n[TEST 2/4] copy_rates_from({args.symbol!r}, M1, now_utc, {target})  (history-database)", flush=True)
        anchor = datetime.now(timezone.utc)
        rates_from = mt5.copy_rates_from(args.symbol, mt5.TIMEFRAME_M1, anchor, target)
        report["results"]["copy_rates_from"] = _summarize_rates("copy_rates_from", rates_from)

        days = max(1, int(args.lookback_days))
        rng_to = datetime.now(timezone.utc)
        rng_from = rng_to - timedelta(days=days)
        print(f"\n[TEST 3/4] copy_rates_range({args.symbol!r}, M1, {rng_from.isoformat()}, {rng_to.isoformat()})", flush=True)
        rates_rng = mt5.copy_rates_range(args.symbol, mt5.TIMEFRAME_M1, rng_from, rng_to)
        report["results"]["copy_rates_range"] = _summarize_rates("copy_rates_range", rates_rng)

        print(f"\n[TEST 4/4] copy_rates_from_pos({args.symbol!r}, M5, 0, 1000)  (M5 sanity check)", flush=True)
        rates_m5 = mt5.copy_rates_from_pos(args.symbol, mt5.TIMEFRAME_M5, 0, 1000)
        report["results"]["copy_rates_from_pos_m5"] = _summarize_rates("copy_rates_from_pos_m5", rates_m5)

        print("\n[STRATEGY-A] chunk by from_pos then walk by broker-time", flush=True)
        chunk_size = 999
        wanted = 5000
        all_bars: list = []
        seen_times: set = set()
        chunk_log = []

        first = mt5.copy_rates_from_pos(args.symbol, mt5.TIMEFRAME_M1, 1, chunk_size)
        if first is None:
            print(f"  step1 FAIL last_error={mt5.last_error()}", flush=True)
        else:
            for b in first:
                t = int(b["time"])
                if t not in seen_times:
                    seen_times.add(t)
                    all_bars.append(b)
            chunk_log.append({"idx": 1, "method": "from_pos(1, 999)", "got": len(first), "total": len(all_bars)})
            print(f"  step1 from_pos(1, 999) got={len(first)} total={len(all_bars)}", flush=True)

        chunk_idx = 1
        while len(all_bars) < wanted and chunk_idx < 12:
            chunk_idx += 1
            oldest_t = min(seen_times)
            anchor_ts = oldest_t - 60
            anchor_dt = datetime.fromtimestamp(anchor_ts, tz=timezone.utc)
            r = mt5.copy_rates_from(args.symbol, mt5.TIMEFRAME_M1, anchor_dt, chunk_size)
            if r is None or len(r) == 0:
                chunk_log.append({"idx": chunk_idx, "method": "from(anchor_broker, 999)", "anchor_ts": anchor_ts, "got": 0, "err": str(mt5.last_error())})
                print(f"  step{chunk_idx} from(broker_ts={anchor_ts}={anchor_dt.isoformat()}) got=0 err={mt5.last_error()}", flush=True)
                break
            new_bars = [b for b in r if int(b["time"]) not in seen_times]
            for b in new_bars:
                seen_times.add(int(b["time"]))
            all_bars.extend(new_bars)
            min_t = int(min(b["time"] for b in r))
            chunk_log.append({
                "idx": chunk_idx,
                "method": "from(anchor_broker, 999)",
                "anchor_ts": anchor_ts,
                "raw": len(r),
                "new": len(new_bars),
                "total": len(all_bars),
                "oldest_ts": min_t,
            })
            print(f"  step{chunk_idx} from(ts={anchor_ts}) got={len(r)} new={len(new_bars)} total={len(all_bars)} oldest_ts={min_t} oldest={datetime.fromtimestamp(min_t, tz=timezone.utc).isoformat()}", flush=True)
            if len(new_bars) == 0:
                break

        report["results"]["chunk_strategy_A"] = {
            "wanted": wanted,
            "got_total": len(all_bars),
            "chunks": chunk_log,
        }
        print(f"\n[STRATEGY-A RESULT] wanted={wanted} got={len(all_bars)} chunks={chunk_idx}", flush=True)

        print("\n[STRATEGY-B] copy_rates_range time-window walk (broker-time anchors)", flush=True)
        range_log = []
        all_bars_b: list = []
        seen_b: set = set()
        first_b = mt5.copy_rates_from_pos(args.symbol, mt5.TIMEFRAME_M1, 1, chunk_size)
        if first_b is None:
            print(f"  rangeB step1 FAIL last_error={mt5.last_error()}", flush=True)
        else:
            for b in first_b:
                t = int(b["time"])
                if t not in seen_b:
                    seen_b.add(t)
                    all_bars_b.append(b)
            print(f"  rangeB step1 from_pos(1, 999) got={len(first_b)} total={len(all_bars_b)}", flush=True)

        idx_b = 1
        while len(all_bars_b) < wanted and idx_b < 12:
            idx_b += 1
            oldest_t = min(seen_b)
            window_to = oldest_t - 60
            window_from = window_to - chunk_size * 60
            r = mt5.copy_rates_range(
                args.symbol,
                mt5.TIMEFRAME_M1,
                datetime.fromtimestamp(window_from, tz=timezone.utc),
                datetime.fromtimestamp(window_to, tz=timezone.utc),
            )
            if r is None or len(r) == 0:
                range_log.append({"idx": idx_b, "from_ts": window_from, "to_ts": window_to, "got": 0, "err": str(mt5.last_error())})
                print(f"  rangeB step{idx_b} window={window_from}->{window_to} got=0 err={mt5.last_error()}", flush=True)
                break
            new_b = [b for b in r if int(b["time"]) not in seen_b]
            for b in new_b:
                seen_b.add(int(b["time"]))
            all_bars_b.extend(new_b)
            print(f"  rangeB step{idx_b} window=[{datetime.fromtimestamp(window_from, tz=timezone.utc).isoformat()} .. {datetime.fromtimestamp(window_to, tz=timezone.utc).isoformat()}] got={len(r)} new={len(new_b)} total={len(all_bars_b)}", flush=True)
            range_log.append({"idx": idx_b, "from_ts": window_from, "to_ts": window_to, "raw": len(r), "new": len(new_b), "total": len(all_bars_b)})
            if len(new_b) == 0:
                break

        report["results"]["chunk_strategy_B"] = {
            "wanted": wanted,
            "got_total": len(all_bars_b),
            "chunks": range_log,
        }
        print(f"\n[STRATEGY-B RESULT] wanted={wanted} got={len(all_bars_b)} chunks={idx_b}", flush=True)

        print("\n[TF-DEPTH] How many bars available across timeframes (max 999/call):", flush=True)
        tf_results = {}
        for tf_name, tf_const in (
            ("M1", mt5.TIMEFRAME_M1),
            ("M5", mt5.TIMEFRAME_M5),
            ("M15", mt5.TIMEFRAME_M15),
            ("M30", mt5.TIMEFRAME_M30),
            ("H1", mt5.TIMEFRAME_H1),
            ("H4", mt5.TIMEFRAME_H4),
            ("D1", mt5.TIMEFRAME_D1),
        ):
            r = mt5.copy_rates_from_pos(args.symbol, tf_const, 0, 999)
            if r is None or len(r) == 0:
                tf_results[tf_name] = {"len": 0, "err": str(mt5.last_error())}
                print(f"  {tf_name:5s} pos(0,999) -> 0 err={mt5.last_error()}", flush=True)
                continue
            n = len(r)
            first_t = int(r[0]["time"])
            last_t = int(r[-1]["time"])
            tf_results[tf_name] = {
                "len": n,
                "first_ts": first_t,
                "last_ts": last_t,
                "first_utc": datetime.fromtimestamp(first_t, tz=timezone.utc).isoformat(),
                "last_utc": datetime.fromtimestamp(last_t, tz=timezone.utc).isoformat(),
            }
            print(f"  {tf_name:5s} pos(0,999) -> {n} bars, oldest={tf_results[tf_name]['first_utc']}, latest={tf_results[tf_name]['last_utc']}", flush=True)

            walk_total = n
            walk_anchor = first_t - 60
            walk_chunks = 1
            while walk_total < 5000 and walk_chunks < 8:
                walk_chunks += 1
                rr = mt5.copy_rates_from(args.symbol, tf_const, datetime.fromtimestamp(walk_anchor, tz=timezone.utc), 999)
                if rr is None or len(rr) == 0:
                    break
                first_rr = int(rr[0]["time"])
                walk_total += len(rr)
                walk_anchor = first_rr - 60
            tf_results[tf_name]["walk_max"] = walk_total
            print(f"        walk_max~{walk_total} bars (chunks={walk_chunks})", flush=True)
        report["results"]["tf_depth"] = tf_results

        print("\n[FAR-PAST] Test if Python API can read older bars from .hcc files", flush=True)
        far_past_results = {}
        for label, year, month, day in (
            ("2025-12-01", 2025, 12, 1),
            ("2025-06-01", 2025, 6, 1),
            ("2024-06-01", 2024, 6, 1),
            ("2023-06-01", 2023, 6, 1),
        ):
            anchor = datetime(year, month, day, 12, 0, 0, tzinfo=timezone.utc)
            r = mt5.copy_rates_from(args.symbol, mt5.TIMEFRAME_M1, anchor, 999)
            if r is None or len(r) == 0:
                far_past_results[label] = {"len": 0, "err": str(mt5.last_error())}
                print(f"  copy_rates_from(M1, {label}, 999) -> 0 err={mt5.last_error()}", flush=True)
            else:
                first_t = int(r[0]["time"])
                last_t = int(r[-1]["time"])
                far_past_results[label] = {
                    "len": len(r),
                    "first_utc": datetime.fromtimestamp(first_t, tz=timezone.utc).isoformat(),
                    "last_utc": datetime.fromtimestamp(last_t, tz=timezone.utc).isoformat(),
                }
                print(f"  copy_rates_from(M1, {label}, 999) -> {len(r)} bars [{far_past_results[label]['first_utc']} .. {far_past_results[label]['last_utc']}]", flush=True)
        report["results"]["far_past_M1"] = far_past_results

        print("\n[POS-WALK] copy_rates_from_pos with increasing start_pos (count<=999)", flush=True)
        pos_walk = {}
        for start_pos in (0, 500, 999, 1000, 1500, 1998, 2997, 3996, 4995):
            r = mt5.copy_rates_from_pos(args.symbol, mt5.TIMEFRAME_M1, start_pos, 999)
            if r is None or len(r) == 0:
                pos_walk[str(start_pos)] = {"len": 0, "err": str(mt5.last_error())}
                print(f"  start_pos={start_pos:5d} count=999 -> 0 err={mt5.last_error()}", flush=True)
                continue
            first_t = int(r[0]["time"])
            last_t = int(r[-1]["time"])
            pos_walk[str(start_pos)] = {
                "len": len(r),
                "first_utc": datetime.fromtimestamp(first_t, tz=timezone.utc).isoformat(),
                "last_utc": datetime.fromtimestamp(last_t, tz=timezone.utc).isoformat(),
            }
            print(f"  start_pos={start_pos:5d} count=999 -> {len(r)} bars [{pos_walk[str(start_pos)]['first_utc']} .. {pos_walk[str(start_pos)]['last_utc']}]", flush=True)
        report["results"]["pos_walk"] = pos_walk

        print("\n[SUMMARY]", flush=True)
        for label, info in report["results"].items():
            print(f"  {label:25s} -> len={info.get('len')}", flush=True)

        report["finished_at_utc"] = datetime.now(timezone.utc).isoformat()
        Path(args.report).parent.mkdir(parents=True, exist_ok=True)
        Path(args.report).write_text(json.dumps(report, indent=2), encoding="utf-8")
        print(f"\n[REPORT] saved: {args.report}", flush=True)

        len_from = _safe_int(report["results"].get("copy_rates_from", {}).get("len"))
        if len_from >= target - 1:
            return 0
        if len_from > 0:
            return 4
        return 5

    finally:
        try:
            mt5.shutdown()
        except Exception:
            pass


if __name__ == "__main__":
    sys.exit(main())
