"""Operator helper: print the active runner build identity.

Usage:
    python -m runner.tools.print_version
    python -m runner.tools.print_version --pretty

The values come from runner._version which reads RUNNER_VERSION,
RUNNER_GIT_SHA, RUNNER_BUILD_TIME env vars (set by the deployment
script). If env vars are missing, RUNNER_VERSION falls back to the
repo-root VERSION file and the other fields show "unknown".
"""

from __future__ import annotations

import argparse
import json
import sys

from runner._version import runner_version_info


def main() -> int:
    parser = argparse.ArgumentParser(description="Print Windows runner build identity.")
    parser.add_argument("--pretty", action="store_true", help="Pretty-print JSON.")
    args = parser.parse_args()
    info = runner_version_info()
    indent = 2 if args.pretty else None
    sys.stdout.write(json.dumps(info, ensure_ascii=False, indent=indent))
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
