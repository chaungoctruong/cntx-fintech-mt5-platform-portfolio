from __future__ import annotations

import json
import os
import re
import stat
import time
import uuid
from pathlib import Path
from typing import Any


def _safe_id(value: Any, fallback: str = "runtime") -> str:
    text = re.sub(r"[^A-Za-z0-9_.-]+", "_", str(value or "").strip()).strip("._-")
    return (text or fallback)[:64]


def runtime_secrets_dir(env: Any) -> Path:
    configured = str(getattr(env, "runtime_secrets_dir", "") or "").strip()
    root = Path(configured).resolve() if configured else (Path(getattr(env, "storage_dir")).resolve() / "runtime_secrets")
    root.mkdir(parents=True, exist_ok=True)
    _harden_path_best_effort(root, directory=True)
    return root


def _write_json_atomic(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    _harden_path_best_effort(tmp)
    tmp.replace(path)
    _harden_path_best_effort(path)


def _harden_path_best_effort(path: Path, *, directory: bool = False) -> None:
    try:
        mode = stat.S_IRUSR | stat.S_IWUSR | (stat.S_IXUSR if directory else 0)
        os.chmod(path, mode)
    except Exception:
        pass


def write_runtime_password_secret(
    env: Any,
    *,
    profile_id: str,
    password: str,
    command_id: str = "",
    trace_id: str = "",
    ttl_sec: float | None = None,
) -> dict[str, Any]:
    secret = str(password or "")
    if not secret:
        raise RuntimeError("missing_runtime_credentials")
    now = time.time()
    ttl = float(ttl_sec if ttl_sec is not None else getattr(env, "runtime_secret_ttl_sec", 600.0) or 600.0)
    secret_id = f"{_safe_id(profile_id, 'profile')}-{uuid.uuid4().hex}"
    path = runtime_secrets_dir(env) / f"{secret_id}.json"
    _write_json_atomic(
        path,
        {
            "version": 1,
            "kind": "runtime_password",
            "secret_id": secret_id,
            "profile_id": str(profile_id or "").strip(),
            "command_id": str(command_id or "").strip(),
            "trace_id": str(trace_id or "").strip(),
            "password": secret,
            "created_at": now,
            "expires_at": now + max(1.0, ttl),
        },
    )
    return {
        "kind": "runtime_password_file",
        "secret_id": secret_id,
        "path": str(path.resolve()),
        "created_at": now,
        "expires_at": now + max(1.0, ttl),
    }


def _resolve_ref_path(env: Any, credential_ref: Any) -> Path:
    ref = dict(credential_ref or {}) if isinstance(credential_ref, dict) else {}
    if str(ref.get("kind") or "").strip() != "runtime_password_file":
        raise RuntimeError("missing_runtime_credentials")
    raw_path = str(ref.get("path") or "").strip()
    if not raw_path:
        raise RuntimeError("missing_runtime_credentials")
    path = Path(raw_path).resolve()
    root = runtime_secrets_dir(env).resolve()
    try:
        path.relative_to(root)
    except ValueError as exc:
        raise RuntimeError("runtime_secret_outside_root") from exc
    return path


def consume_runtime_password_secret(
    env: Any,
    credential_ref: Any,
    *,
    profile_id: str = "",
    delete: bool = True,
) -> str:
    path = _resolve_ref_path(env, credential_ref)
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise RuntimeError("missing_runtime_credentials") from exc
    except Exception as exc:
        raise RuntimeError("runtime_secret_unreadable") from exc
    if not isinstance(payload, dict) or payload.get("kind") != "runtime_password":
        raise RuntimeError("runtime_secret_invalid")
    expected_profile = str(profile_id or "").strip()
    actual_profile = str(payload.get("profile_id") or "").strip()
    if expected_profile and actual_profile and expected_profile != actual_profile:
        raise RuntimeError("runtime_secret_profile_mismatch")
    try:
        expires_at = float(payload.get("expires_at") or 0.0)
    except Exception:
        expires_at = 0.0
    if expires_at > 0.0 and time.time() > expires_at:
        try:
            path.unlink(missing_ok=True)
        except Exception:
            pass
        raise RuntimeError("runtime_secret_expired")
    password = str(payload.get("password") or "")
    if not password:
        raise RuntimeError("missing_runtime_credentials")
    if delete:
        try:
            path.unlink(missing_ok=True)
        except Exception:
            pass
    return password


def cleanup_runtime_secret_ref(env: Any, credential_ref: Any) -> bool:
    try:
        path = _resolve_ref_path(env, credential_ref)
    except Exception:
        return False
    try:
        path.unlink(missing_ok=True)
        return True
    except Exception:
        return False


def cleanup_stale_runtime_secrets(env: Any, *, now: float | None = None, ttl_sec: float | None = None) -> list[Path]:
    root = runtime_secrets_dir(env)
    cutoff = float(now if now is not None else time.time())
    fallback_ttl = float(ttl_sec if ttl_sec is not None else getattr(env, "runtime_secret_ttl_sec", 600.0) or 600.0)
    removed: list[Path] = []
    for path in root.glob("*.json"):
        should_remove = False
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
            expires_at = float(payload.get("expires_at") or 0.0) if isinstance(payload, dict) else 0.0
            should_remove = bool(expires_at > 0.0 and expires_at <= cutoff)
        except Exception:
            try:
                should_remove = (cutoff - float(path.stat().st_mtime)) > fallback_ttl
            except Exception:
                should_remove = False
        if should_remove:
            try:
                path.unlink(missing_ok=True)
                removed.append(path)
            except Exception:
                pass
    return removed


def scrub_plaintext_password_fields(payload: dict[str, Any]) -> bool:
    had_password = bool(str(payload.get("account_password") or payload.get("password") or "").strip())
    payload.pop("account_password", None)
    payload.pop("password", None)
    if had_password or payload.get("credential_ref"):
        payload["password_present"] = True
        payload["account_password_present"] = True
    return had_password
