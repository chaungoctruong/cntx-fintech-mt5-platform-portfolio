from __future__ import annotations

import argparse
import json
from typing import Any

from runner._version import runner_version_info


def _pretty_lines(info: dict[str, Any]) -> list[str]:
    return [
        "Windows runner build identity",
        f"  runner_version: {info.get('runner_version')}",
        f"  runner_git_sha: {info.get('runner_git_sha')}",
        f"  runner_build_time: {info.get('runner_build_time')}",
    ]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Print Windows runner build identity.")
    parser.add_argument("--pretty", action="store_true", help="Print a human-readable summary.")
    args = parser.parse_args(argv)

    info = runner_version_info()
    if args.pretty:
        print("\n".join(_pretty_lines(info)))
    else:
        print(json.dumps(info, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
