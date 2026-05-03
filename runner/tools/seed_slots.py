"""MANDATORY: Read repository-root AGENTS.md before editing slot seeding behavior."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
from pathlib import Path
from typing import Any

_repo_root = Path(__file__).resolve().parents[2]
if str(_repo_root) not in sys.path:
    sys.path.insert(0, str(_repo_root))

try:
    from shared.config import RunnerEnv, ensure_required_env, load_env
    from shared.mt5_credential_state import detect_dirty_mt5_credential_state
except Exception:
    from runner.app.shared.config import RunnerEnv, ensure_required_env, load_env
    from runner.app.shared.mt5_credential_state import detect_dirty_mt5_credential_state


EXTRA_DIRS = ("bases", "logs", "Tester")


def parse_args() -> argparse.Namespace:
    ap = argparse.ArgumentParser(description="Seed runner-owned MT5 slot directories up to the desired slot count")
    ap.add_argument("--from-slot", type=int, default=3, help="Start slot number, inclusive")
    ap.add_argument("--to-slot", type=int, default=15, help="End slot number, inclusive")
    ap.add_argument("--dry-run", action="store_true", help="Show the plan without writing files")
    ap.add_argument("--pretty", action="store_true", help="Pretty-print JSON output")
    return ap.parse_args()


def _slot_name(number: int) -> str:
    return f"slot_{int(number):02d}"


def _slot_root() -> Path:
    return (_repo_root / "engineer" / "slots").resolve()


def _ensure_template_exists(templates_root: Path) -> None:
    if not templates_root.exists() or not templates_root.is_dir():
        raise RuntimeError(f"templates_root_missing:{templates_root}")
    if templates_root.name.lower().startswith("verify-"):
        raise RuntimeError(f"templates_root_is_verify_worker_not_golden:{templates_root}")
    manifest = templates_root / "VERIFY_WORKER_MANIFEST.json"
    if manifest.exists():
        raise RuntimeError(f"templates_root_is_verify_worker_not_golden:{templates_root}")
    credential_state = detect_dirty_mt5_credential_state(templates_root, clean_template=True)
    if credential_state.is_dirty:
        raise RuntimeError(
            "templates_root_dirty_credential_state:"
            f"{credential_state.status}:{credential_state.reason}:{credential_state.source_path}"
        )


def _copy_tree_contents(source: Path, target: Path, *, dry_run: bool) -> list[str]:
    actions: list[str] = []
    for item in sorted(source.iterdir(), key=lambda p: p.name.lower()):
        destination = target / item.name
        if item.is_dir():
            actions.append(f"copy_dir:{item.name}")
            if not dry_run:
                shutil.copytree(item, destination, dirs_exist_ok=True)
            continue
        actions.append(f"seed_file:{item.name}")
        if dry_run:
            continue
        destination.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.link(str(item), str(destination))
        except Exception:
            shutil.copy2(item, destination)
    return actions


def _ensure_extra_dirs(slot_dir: Path, *, dry_run: bool) -> list[str]:
    actions: list[str] = []
    for name in EXTRA_DIRS:
        target = slot_dir / name
        if target.exists():
            continue
        actions.append(f"mkdir:{name}")
        if not dry_run:
            target.mkdir(parents=True, exist_ok=True)
    return actions


def _write_seed_manifest(slot_dir: Path, slot_name: str, templates_root: Path, *, dry_run: bool) -> list[str]:
    action = "write_manifest:slot_manifest.json"
    if dry_run:
        return [action]
    manifest = {
        "slot_id": slot_name,
        "source_template": str(templates_root),
        "state": "SEEDED",
        "ipc_ready": False,
        "last_ipc_healthcheck_result": "NOT_RUN",
        "provision_attempts": 0,
        "contains_plaintext_secret": False,
    }
    (slot_dir / "slot_manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    return [action]


def seed_slot_dir(number: int, templates_root: Path, *, dry_run: bool) -> dict[str, Any]:
    slot_name = _slot_name(number)
    slot_dir = _slot_root() / slot_name
    result: dict[str, Any] = {
        "slot": slot_name,
        "path": str(slot_dir),
        "created": False,
        "actions": [],
    }
    if slot_dir.exists():
        result["status"] = "exists"
        result["actions"] = _ensure_extra_dirs(slot_dir, dry_run=dry_run)
        return result

    result["status"] = "created" if not dry_run else "planned"
    result["created"] = True
    if not dry_run:
        slot_dir.mkdir(parents=True, exist_ok=True)
    result["actions"].extend(_copy_tree_contents(templates_root, slot_dir, dry_run=dry_run))
    result["actions"].extend(_ensure_extra_dirs(slot_dir, dry_run=dry_run))
    result["actions"].extend(_write_seed_manifest(slot_dir, slot_name, templates_root, dry_run=dry_run))
    return result


def main() -> int:
    args = parse_args()
    load_env()
    ensure_required_env()
    env = RunnerEnv()
    templates_root = Path(env.templates_root).resolve()
    _ensure_template_exists(templates_root)
    slots_root = _slot_root()
    slots_root.mkdir(parents=True, exist_ok=True)

    from_slot = max(1, int(args.from_slot))
    to_slot = max(from_slot, int(args.to_slot))

    results = [
        seed_slot_dir(number, templates_root, dry_run=bool(args.dry_run))
        for number in range(from_slot, to_slot + 1)
    ]
    payload = {
        "templates_root": str(templates_root),
        "slots_root": str(slots_root),
        "from_slot": from_slot,
        "to_slot": to_slot,
        "dry_run": bool(args.dry_run),
        "created_count": sum(1 for item in results if item.get("created")),
        "existing_count": sum(1 for item in results if item.get("status") == "exists"),
        "results": results,
    }
    if args.pretty:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(json.dumps(payload, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
