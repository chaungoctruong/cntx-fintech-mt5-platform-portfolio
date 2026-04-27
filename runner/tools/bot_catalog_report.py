from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from runner.app.shared.config import RunnerEnv, load_env
from runner.control_plane.bot_catalog import discover_bot_catalog


def parse_args() -> argparse.Namespace:
    ap = argparse.ArgumentParser(description="Print bot-trading catalog metadata sent to Linux")
    ap.add_argument("--root", default="", help="Override bot-trading root path")
    ap.add_argument("--pretty", action="store_true", help="Pretty-print JSON")
    return ap.parse_args()


def main() -> None:
    args = parse_args()
    load_env()
    env = RunnerEnv()
    catalog = discover_bot_catalog(
        args.root or env.bot_trading_root,
        enabled=bool(env.runner_bot_catalog_enabled),
        excluded_bots=getattr(env, "runner_bot_catalog_excluded_bots", []),
    )
    print(json.dumps(catalog, indent=2 if args.pretty else None))


if __name__ == "__main__":
    main()
