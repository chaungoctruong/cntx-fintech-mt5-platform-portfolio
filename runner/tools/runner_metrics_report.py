"""Read-only runner metrics snapshot writer.

Usage:
    python -m runner.tools.runner_metrics_report
    python -m runner.tools.runner_metrics_report --pretty
    python -m runner.tools.runner_metrics_report --out runner/logs/runner_metrics.json
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from runner.monitoring.runner_metrics import collect_runner_metrics, default_project_root, write_runner_metrics


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Write a read-only Windows runner metrics snapshot.")
    parser.add_argument(
        "--out",
        default="",
        help="Output JSON path. Defaults to runner/logs/runner_metrics.json.",
    )
    parser.add_argument("--pretty", action="store_true", help="Print the snapshot JSON to stdout.")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    root = default_project_root()
    output = Path(args.out).resolve() if str(args.out or "").strip() else None
    payload = write_runner_metrics(root, output_path=output)
    if args.pretty:
        sys.stdout.write(json.dumps(payload, ensure_ascii=False, indent=2))
        sys.stdout.write("\n")
    else:
        target = output or (root / "runner" / "logs" / "runner_metrics.json")
        compact = {
            "path": str(target),
            "runner_id": payload.get("runner_id"),
            "running_slots": payload.get("running_slots"),
            "ready_slots": payload.get("ready_slots"),
            "degraded_slots": payload.get("degraded_slots"),
            "broken_slots": payload.get("broken_slots"),
        }
        sys.stdout.write(json.dumps(compact, ensure_ascii=False))
        sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
