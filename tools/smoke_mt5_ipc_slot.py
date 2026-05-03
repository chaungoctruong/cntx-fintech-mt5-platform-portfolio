from __future__ import annotations

import argparse
import json
import os
import statistics
import sys
import time
from pathlib import Path
from typing import Any

import MetaTrader5 as mt5


DEFAULT_LOGIN = 463298561
DEFAULT_SERVER = "Exness-MT5Trial17"
TIMEOUT_MS = 15_000


def _namedtuple_to_dict(value: Any) -> dict[str, Any] | None:
    if value is None:
        return None
    if hasattr(value, "_asdict"):
        return dict(value._asdict())
    return {"repr": repr(value)}


def _last_error() -> dict[str, Any]:
    err = mt5.last_error()
    if isinstance(err, tuple) and len(err) >= 2:
        return {"code": err[0], "message": err[1]}
    return {"raw": repr(err)}


def _elapsed_ms(started: float) -> int:
    return int((time.perf_counter() - started) * 1000)


def run_once(slot_id: str, terminal_path: Path, loop_index: int, login: int, server: str, password: str) -> dict[str, Any]:
    result: dict[str, Any] = {
        "slot_id": slot_id,
        "loop_index": loop_index,
        "terminal_path": str(terminal_path),
        "login": login,
        "server": server,
        "mt5_pip_version": getattr(mt5, "__version__", "unknown"),
        "initialize_ok": False,
        "login_ok": False,
        "account_login_ok": False,
        "positions_ok": False,
        "positions_count": None,
    }
    overall_started = time.perf_counter()

    try:
        init_started = time.perf_counter()
        init_ok = mt5.initialize(path=str(terminal_path), portable=True, timeout=TIMEOUT_MS)
        result["initialize_ok"] = bool(init_ok)
        result["initialize_elapsed_ms"] = _elapsed_ms(init_started)
        result["initialize_last_error"] = _last_error()
        if not init_ok:
            return result

        result["mt5_terminal_version"] = mt5.version()
        result["terminal_info"] = _namedtuple_to_dict(mt5.terminal_info())

        login_started = time.perf_counter()
        login_ok = mt5.login(login=login, password=password, server=server, timeout=TIMEOUT_MS)
        result["login_ok"] = bool(login_ok)
        result["login_elapsed_ms"] = _elapsed_ms(login_started)
        result["login_last_error"] = _last_error()

        account_started = time.perf_counter()
        account_info = mt5.account_info()
        result["account_info_elapsed_ms"] = _elapsed_ms(account_started)
        result["account_info_last_error"] = _last_error()
        account = _namedtuple_to_dict(account_info)
        if account is not None:
            result["account_info"] = {
                "login": account.get("login"),
                "server": account.get("server"),
                "trade_allowed": account.get("trade_allowed"),
                "trade_expert": account.get("trade_expert"),
                "balance": account.get("balance"),
                "currency": account.get("currency"),
            }
            result["account_login_ok"] = account.get("login") == login
        else:
            result["account_info"] = None

        positions_started = time.perf_counter()
        positions = mt5.positions_get()
        result["positions_elapsed_ms"] = _elapsed_ms(positions_started)
        result["positions_last_error"] = _last_error()
        if positions is not None:
            result["positions_ok"] = True
            result["positions_count"] = len(positions)

        return result
    except Exception as exc:
        result["exception"] = repr(exc)
        return result
    finally:
        result["overall_elapsed_ms"] = _elapsed_ms(overall_started)
        try:
            mt5.shutdown()
        except Exception as exc:
            result["shutdown_exception"] = repr(exc)


def summarize(slot_id: str, results: list[dict[str, Any]]) -> dict[str, Any]:
    elapsed = [int(r.get("overall_elapsed_ms") or 0) for r in results]
    elapsed_sorted = sorted(elapsed)
    p50 = statistics.median(elapsed_sorted) if elapsed_sorted else None
    p95 = None
    if elapsed_sorted:
        index = max(0, min(len(elapsed_sorted) - 1, int((len(elapsed_sorted) * 0.95) - 1)))
        p95 = elapsed_sorted[index]
    return {
        "slot_id": slot_id,
        "loops": len(results),
        "initialize_ok": sum(1 for r in results if r.get("initialize_ok")),
        "login_ok": sum(1 for r in results if r.get("login_ok")),
        "account_login_ok": sum(1 for r in results if r.get("account_login_ok")),
        "positions_ok": sum(1 for r in results if r.get("positions_ok")),
        "p50_overall_elapsed_ms": p50,
        "p95_overall_elapsed_ms": p95,
        "max_overall_elapsed_ms": max(elapsed_sorted) if elapsed_sorted else None,
        "pass": all(
            r.get("initialize_ok")
            and r.get("login_ok")
            and r.get("account_login_ok")
            and r.get("positions_ok")
            for r in results
        ),
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--slot-id", required=True)
    parser.add_argument("--terminal-path", required=True)
    parser.add_argument("--loops", type=int, default=20)
    parser.add_argument("--login", type=int, default=DEFAULT_LOGIN)
    parser.add_argument("--server", default=DEFAULT_SERVER)
    parser.add_argument("--fail-fast", action="store_true")
    args = parser.parse_args()

    terminal_path = Path(args.terminal_path)
    password = os.environ.get("SMOKE_MT5_PASSWORD")
    if not password:
        print(json.dumps({"error": "SMOKE_MT5_PASSWORD is required"}), flush=True)
        return 2
    if not terminal_path.exists():
        print(json.dumps({"error": "terminal_path_missing", "terminal_path": str(terminal_path)}), flush=True)
        return 2

    print(
        json.dumps(
            {
                "slot_id": args.slot_id,
                "terminal_path": str(terminal_path),
                "python": sys.version.split()[0],
                "mt5_pip_version": getattr(mt5, "__version__", "unknown"),
                "loops": args.loops,
                "login": args.login,
                "server": args.server,
                "password_present": True,
            },
            ensure_ascii=True,
        ),
        flush=True,
    )

    results = []
    for idx in range(1, args.loops + 1):
        item = run_once(
            args.slot_id,
            terminal_path=terminal_path,
            loop_index=idx,
            login=args.login,
            server=args.server,
            password=password,
        )
        results.append(item)
        print(json.dumps({"result": item}, ensure_ascii=True, default=str), flush=True)
        if args.fail_fast and not (
            item.get("initialize_ok")
            and item.get("login_ok")
            and item.get("account_login_ok")
            and item.get("positions_ok")
        ):
            break

    summary = summarize(args.slot_id, results)
    print(json.dumps({"summary": summary}, ensure_ascii=True, default=str), flush=True)
    return 0 if summary["pass"] else 3


if __name__ == "__main__":
    raise SystemExit(main())
