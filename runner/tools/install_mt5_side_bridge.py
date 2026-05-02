from __future__ import annotations

import argparse
import json
import shutil
import time
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[2]
SOURCE_EA = REPO_ROOT / "engineer" / "mt5_side_bridge" / "CNTxMT5Bridge.mq5"


def install_bridge(slot_dir: str | Path, *, dry_run: bool = False) -> dict[str, object]:
    slot = Path(slot_dir).resolve()
    terminal = slot / "terminal64.exe"
    if not terminal.is_file():
        raise FileNotFoundError(f"terminal_missing:{terminal}")
    if not SOURCE_EA.is_file():
        raise FileNotFoundError(f"bridge_source_missing:{SOURCE_EA}")

    expert_dir = slot / "MQL5" / "Experts" / "CNTxLabs"
    files_root = slot / "MQL5" / "Files" / "CNTxBridge"
    target_ea = expert_dir / "CNTxMT5Bridge.mq5"
    bridge_dirs = [
        files_root / "requests",
        files_root / "processing",
        files_root / "responses",
        files_root / "deadletter",
    ]

    actions: list[str] = []
    if not dry_run:
        expert_dir.mkdir(parents=True, exist_ok=True)
        shutil.copy2(SOURCE_EA, target_ea)
        actions.append(f"copied:{target_ea}")
        for path in bridge_dirs:
            path.mkdir(parents=True, exist_ok=True)
            actions.append(f"created_dir:{path}")
        manifest_path = files_root / "bridge_manifest.json"
        manifest = {
            "bridge_name": "CNTxMT5Bridge",
            "bridge_type": "mt5_ea_file_queue",
            "schema_version": 1,
            "installed_at": time.time(),
            "slot_dir": str(slot),
            "ea_path": str(target_ea),
            "bridge_root": str(files_root),
            "live_order_enabled": False,
            "contains_plaintext_secret": False,
        }
        manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
        actions.append(f"wrote_manifest:{manifest_path}")
    else:
        actions.append(f"would_copy:{target_ea}")
        for path in bridge_dirs:
            actions.append(f"would_create_dir:{path}")

    return {
        "slot_dir": str(slot),
        "terminal": str(terminal),
        "target_ea": str(target_ea),
        "bridge_root": str(files_root),
        "dry_run": bool(dry_run),
        "actions": actions,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Install CNTx MT5-side bridge into a slot folder.")
    parser.add_argument("--slot-dir", required=True)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    result = install_bridge(args.slot_dir, dry_run=args.dry_run)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

