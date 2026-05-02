"""Audit MT5 templates/slots for credential state that can open Login modals.

Default mode is read-only. Use --fix-clean-template only during a maintenance
window after backing up the target. The fixer only clears the modal-triggering
case: Login nonzero + Password empty + Server present + AutoConnect=1.
It never deletes servers.dat/accounts.dat.
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import sys
import time
from pathlib import Path

_repo_root = Path(__file__).resolve().parents[2]
if str(_repo_root) not in sys.path:
    sys.path.insert(0, str(_repo_root))

from runner.app.shared.mt5_credential_state import (  # noqa: E402
    MT5_CREDENTIAL_DIRTY_LOGIN_WITHOUT_PASSWORD,
    detect_dirty_mt5_credential_state,
)


def _read_text_auto(path: Path) -> tuple[str, str]:
    raw = path.read_bytes()
    if raw.startswith(b"\xff\xfe"):
        return raw.decode("utf-16le", errors="ignore"), "utf-16le"
    sample = raw[:200]
    if sample and sample[1::2].count(0) > max(4, len(sample) // 6):
        return raw.decode("utf-16le", errors="ignore"), "utf-16le"
    return raw.decode("utf-8-sig", errors="ignore"), "utf-8"


def _write_text_auto(path: Path, text: str, encoding: str) -> None:
    path.write_text(text, encoding=encoding, newline="")


def _clear_modal_login_ini(path: Path, backup_root: Path) -> str:
    text, encoding = _read_text_auto(path)
    changed = text
    changed = re.sub(r"(?im)^\s*Login\s*=.*$", "Login=0", changed)
    changed = re.sub(r"(?im)^\s*Password\s*=.*$", "Password=", changed)
    changed = re.sub(r"(?im)^\s*AutoConnect\s*=.*$", "AutoConnect=0", changed)
    if changed == text:
        return ""
    rel = path.resolve().relative_to(_repo_root.resolve()) if path.resolve().is_relative_to(_repo_root.resolve()) else Path(path.name)
    backup_path = backup_root / rel
    backup_path.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(path, backup_path)
    _write_text_auto(path, changed, encoding)
    return str(backup_path)


def _candidate_targets(root: Path) -> list[Path]:
    if root.is_file():
        return [root]
    targets = [root]
    for child in sorted(root.iterdir(), key=lambda item: item.name.lower()) if root.is_dir() else []:
        if child.is_dir():
            targets.append(child)
    return targets


def main() -> int:
    parser = argparse.ArgumentParser(description="Audit MT5 credential state without printing secrets.")
    parser.add_argument("path", help="Template, slot, config folder, or ini path to inspect.")
    parser.add_argument("--clean-template", action="store_true", help="Treat target as a clean/golden template.")
    parser.add_argument("--fix-clean-template", action="store_true", help="Back up and clear modal-triggering clean template ini state.")
    parser.add_argument("--pretty", action="store_true")
    args = parser.parse_args()

    root = Path(args.path).expanduser().resolve()
    backup_root = _repo_root / "ops" / "mt5_maintenance" / "backups" / time.strftime("%Y%m%d_%H%M%S") / "credential_state"
    rows: list[dict[str, object]] = []
    exit_code = 0
    for target in _candidate_targets(root):
        state = detect_dirty_mt5_credential_state(target, clean_template=bool(args.clean_template))
        row: dict[str, object] = {
            "target": str(target),
            "status": state.status,
            "reason": state.reason,
            "source_path": state.source_path,
            "login_masked": state.login_masked,
            "server_present": state.server_present,
            "password_present": state.password_present,
            "autoconnect_enabled": state.autoconnect_enabled,
            "accounts_dat_count": state.accounts_dat_count,
            "servers_dat_count": state.servers_dat_count,
            "fixed": False,
            "backup_path": "",
        }
        if state.is_dirty:
            exit_code = 2
        if args.fix_clean_template and state.status == MT5_CREDENTIAL_DIRTY_LOGIN_WITHOUT_PASSWORD and state.source_path:
            backup_path = _clear_modal_login_ini(Path(state.source_path), backup_root)
            if backup_path:
                row["fixed"] = True
                row["backup_path"] = backup_path
        rows.append(row)

    payload = {"path": str(root), "clean_template": bool(args.clean_template), "results": rows}
    print(json.dumps(payload, ensure_ascii=False, indent=2 if args.pretty else None))
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
