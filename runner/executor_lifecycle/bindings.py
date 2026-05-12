from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any


class ExecutorBindingStore:
    def __init__(self, env_or_root: Any) -> None:
        if isinstance(env_or_root, (str, Path)):
            root = Path(env_or_root)
        else:
            storage_dir = Path(getattr(env_or_root, "storage_dir")).resolve()
            root = storage_dir / "executor_bindings"
        self.root = root.resolve()
        self.root.mkdir(parents=True, exist_ok=True)

    def path_for(self, deployment_id: str) -> Path:
        safe_id = _safe_id(deployment_id, "deployment")
        return self.root / f"{safe_id}.json"

    def load(self, deployment_id: str) -> dict[str, Any]:
        path = self.path_for(deployment_id)
        if not path.is_file():
            return {}
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            return {}
        return dict(data) if isinstance(data, dict) else {}

    def save(self, deployment_id: str, payload: dict[str, Any]) -> Path:
        path = self.path_for(deployment_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(json.dumps(dict(payload or {}), ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(path)
        return path

    def delete(self, deployment_id: str) -> bool:
        path = self.path_for(deployment_id)
        try:
            path.unlink(missing_ok=True)
            return True
        except Exception:
            return False

    def find_by_account(self, account_id: str) -> dict[str, Any]:
        expected = str(account_id or "").strip()
        if not expected:
            return {}
        for path in sorted(self.root.glob("*.json")):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except Exception:
                continue
            if isinstance(data, dict) and str(data.get("account_id") or "").strip() == expected:
                return data
        return {}


def _safe_id(value: Any, fallback: str) -> str:
    text = re.sub(r"[^A-Za-z0-9_.-]+", "_", str(value or "").strip()).strip("._-")
    return (text or fallback)[:96]
