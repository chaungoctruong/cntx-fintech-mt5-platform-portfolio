from __future__ import annotations

import ast
import json
from pathlib import Path
from typing import Any


_MANIFEST_NAMES = (
    "bot.json",
    "bot_manifest.json",
    "manifest.json",
)
_STRICT_MANIFEST_NAMES = ("bot_manifest.json",)
_SECRET_KEY_PARTS = ("password", "secret", "token", "api_key", "apikey", "private_key")
_ROOT_POLICY_NAME = "_catalog_policy.json"
_SKIP_DIR_NAMES = {"__pycache__", "node_modules", "venv", ".venv"}


def parse_excluded_bots(value: Any) -> set[str]:
    if value is None:
        return set()
    if isinstance(value, (list, tuple, set)):
        items = value
    else:
        text = str(value or "").strip()
        if not text or text.lower() in {"0", "false", "no", "none", "off"}:
            return set()
        items = text.replace(";", ",").split(",")
    return {_normalize_bot_key(item) for item in items if _normalize_bot_key(item)}


def bot_identifier_excluded(values: Any, excluded_bots: Any) -> bool:
    excluded = parse_excluded_bots(excluded_bots)
    if not excluded:
        return False
    if isinstance(values, (list, tuple, set)):
        candidates = values
    else:
        candidates = [values]
    return any(_normalize_bot_key(value) in excluded for value in candidates)


def discover_bot_catalog(root: str | Path, *, enabled: bool = True, excluded_bots: Any = None) -> dict[str, Any]:
    """Scan bot package metadata without importing or executing bot code."""
    root_path = Path(root).expanduser()
    excluded = parse_excluded_bots(excluded_bots)
    policy = _read_root_policy(root_path)
    strict_registry = _strict_registry_mode(root_path, policy)
    result: dict[str, Any] = {
        "source": "disk" if strict_registry else "bot-trading",
        "root_name": root_path.name,
        "count": 0,
        "bots": [],
    }
    if strict_registry:
        result["registry_mode"] = "manifest_only"
    if excluded:
        result["excluded_bots"] = sorted(excluded)
    if not enabled:
        result["disabled"] = True
        return result
    try:
        root_path = root_path.resolve()
    except Exception:
        return result
    if not root_path.exists() or not root_path.is_dir():
        result["missing"] = True
        return result

    bots: list[dict[str, Any]] = []
    for child in sorted(root_path.iterdir(), key=lambda item: item.name.lower()):
        if not child.is_dir():
            continue
        if child.name.startswith((".", "_")) or child.name in _SKIP_DIR_NAMES:
            continue
        entry = _build_bot_entry(
            root_path,
            child,
            manifest_required=strict_registry,
            manifest_names=_STRICT_MANIFEST_NAMES if strict_registry else _MANIFEST_NAMES,
        )
        if entry and _bot_entry_excluded(entry, excluded):
            continue
        if entry:
            bots.append(entry)
    result["count"] = len(bots)
    result["bots"] = bots
    return result


def discover_bot_catalogs(roots: Any, *, enabled: bool = True, excluded_bots: Any = None) -> dict[str, Any]:
    """Scan one or more bot catalog roots without importing bot code.

    `bot-runner` remains the backend-signal catalog. `bot-ea` can be added as a
    sibling catalog root so EA bot packages are visible to Linux/backend without
    mixing lanes in one directory.
    """
    root_items = _catalog_roots(roots)
    if not root_items:
        return discover_bot_catalog("", enabled=enabled, excluded_bots=excluded_bots)
    if len(root_items) == 1:
        return discover_bot_catalog(root_items[0], enabled=enabled, excluded_bots=excluded_bots)

    excluded = parse_excluded_bots(excluded_bots)
    result: dict[str, Any] = {
        "source": "disk_multi",
        "root_name": "multi",
        "count": 0,
        "bots": [],
        "roots": [],
    }
    if excluded:
        result["excluded_bots"] = sorted(excluded)
    if not enabled:
        result["disabled"] = True
        return result

    bots: list[dict[str, Any]] = []
    seen_keys: set[str] = set()
    duplicates: list[dict[str, str]] = []
    for root in root_items:
        catalog = discover_bot_catalog(root, enabled=enabled, excluded_bots=excluded_bots)
        root_summary = {key: value for key, value in catalog.items() if key != "bots"}
        root_summary["path"] = str(Path(root).expanduser())
        result["roots"].append(root_summary)
        for entry in list(catalog.get("bots") or []):
            if not isinstance(entry, dict):
                continue
            key = _normalize_bot_key(entry.get("bot_code") or entry.get("bot_id") or entry.get("package_dir"))
            if not key:
                continue
            if key in seen_keys:
                duplicates.append({
                    "bot_key": key,
                    "catalog_root": str(catalog.get("root_name") or Path(root).name),
                })
                continue
            seen_keys.add(key)
            normalized = dict(entry)
            normalized.setdefault("catalog_root", str(catalog.get("root_name") or Path(root).name))
            normalized.setdefault("catalog_source", str(catalog.get("source") or "disk"))
            bots.append(normalized)

    result["count"] = len(bots)
    result["bots"] = bots
    if duplicates:
        result["duplicate_bots_skipped"] = duplicates
    return result


def available_bot_codes(catalog: dict[str, Any]) -> list[str]:
    return [
        str(item.get("bot_code") or item.get("bot_id") or "").strip()
        for item in list(catalog.get("bots") or [])
        if str(item.get("bot_code") or item.get("bot_id") or "").strip()
    ]


def available_bot_names(catalog: dict[str, Any]) -> list[str]:
    return [
        str(item.get("bot_name") or item.get("bot_code") or item.get("bot_id") or "").strip()
        for item in list(catalog.get("bots") or [])
        if str(item.get("bot_name") or item.get("bot_code") or item.get("bot_id") or "").strip()
    ]


def bot_catalog_payload_fields(catalog: dict[str, Any]) -> dict[str, Any]:
    """Return the normalized bot-catalog fields sent in registration/heartbeat.

    Linux consumes both the full catalog and the lightweight name/code lists.
    Keeping these fields identical across register and heartbeat lets Linux
    upsert newly added bot-trading packages and retire removed packages without
    Mini App/UI changes.
    """
    catalog = dict(catalog or {})
    codes = available_bot_codes(catalog)
    names = available_bot_names(catalog)
    return {
        "available_bots": codes,
        "available_bot_names": names,
        "bot_codes": codes,
        "bot_names": names,
        "bot_catalog": catalog,
    }


def _build_bot_entry(
    root: Path,
    package_dir: Path,
    *,
    manifest_required: bool = False,
    manifest_names: tuple[str, ...] = _MANIFEST_NAMES,
) -> dict[str, Any] | None:
    metadata = _read_manifest(package_dir, manifest_names=manifest_names)
    if manifest_required and not metadata:
        return None
    bootstrap = _read_bootstrap_metadata(package_dir / "app" / "bootstrap.py")
    merged = {**metadata, **bootstrap}

    bot_id = _string(merged.get("bot_id") or merged.get("id") or merged.get("bot_code"))
    if not bot_id and not manifest_required:
        bot_id = _string(package_dir.name)
    if not bot_id:
        return None
    bot_name = _string(merged.get("bot_name") or merged.get("name") or bot_id)
    entrypoint = _string(merged.get("entrypoint") or merged.get("runtime_entry") or _default_entrypoint(package_dir))
    config_path = _string(merged.get("config_path") or merged.get("default_config_path") or _default_config_path(package_dir))
    profile_class = _normalize_profile(merged.get("profile_class") or merged.get("profile") or "normal")
    runtime_language = _string(merged.get("runtime_language") or merged.get("language") or "python").lower()
    strategy_tags = _strategy_tags(package_dir, merged.get("strategy_tags"))
    resource_hints = _safe_mapping(merged.get("resource_hints") or {})
    catalog_lane = _string(merged.get("catalog_lane") or resource_hints.get("lane"))
    ea_metadata = _safe_mapping(merged.get("ea") or {})
    platform_contract = _safe_mapping(merged.get("platform_contract") or {})

    try:
        relative_path = str(package_dir.resolve().relative_to(root.resolve())).replace("\\", "/")
    except Exception:
        relative_path = package_dir.name

    return {
        "bot_id": bot_id,
        "bot_code": _string(merged.get("bot_code") or bot_id),
        "bot_name": bot_name,
        "version": _string(merged.get("version") or merged.get("bot_version") or _read_version(package_dir) or "unknown"),
        "runtime_language": runtime_language,
        "entrypoint": entrypoint,
        "config_path": config_path,
        "profile_class": profile_class,
        "catalog_lane": catalog_lane,
        "bot_type": _string(merged.get("bot_type")),
        "execution_owner": _string(merged.get("execution_owner")),
        "windows_role": _string(merged.get("windows_role")),
        "tradingview_webhook_owner": _string(merged.get("tradingview_webhook_owner")),
        "strategy_tags": strategy_tags,
        "resource_hints": resource_hints,
        "ea": ea_metadata,
        "platform_contract": platform_contract,
        "package_dir": relative_path,
        "catalog_root_path": str(root.resolve()),
        "manifest_source": _string(merged.get("manifest_source") or "discovered"),
        "last_modified_at": round(package_dir.stat().st_mtime, 3),
    }


def _bot_entry_excluded(entry: dict[str, Any], excluded: set[str]) -> bool:
    if not excluded:
        return False
    values = [
        entry.get("bot_id"),
        entry.get("bot_code"),
        entry.get("bot_name"),
        entry.get("package_dir"),
    ]
    return bot_identifier_excluded(values, excluded)


def _catalog_roots(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, (list, tuple, set)):
        raw_items = list(value)
    else:
        text = str(value or "").strip()
        if not text or text.lower() in {"0", "false", "no", "none", "off"}:
            return []
        raw_items = text.replace("\n", ";").replace(",", ";").split(";")
    roots: list[str] = []
    seen: set[str] = set()
    for item in raw_items:
        root = str(item or "").strip()
        if not root:
            continue
        key = root.casefold()
        if key in seen:
            continue
        seen.add(key)
        roots.append(root)
    return roots


def _read_manifest(package_dir: Path, *, manifest_names: tuple[str, ...] = _MANIFEST_NAMES) -> dict[str, Any]:
    for name in manifest_names:
        path = package_dir / name
        if not path.is_file():
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8-sig"))
        except Exception:
            continue
        if not isinstance(data, dict):
            continue
        return {**_safe_mapping(data), "manifest_source": name}
    return {}


def _read_root_policy(root_path: Path) -> dict[str, Any]:
    path = root_path / _ROOT_POLICY_NAME
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


def _strict_registry_mode(root_path: Path, policy: dict[str, Any]) -> bool:
    if root_path.name.casefold() == "bot-runner":
        return True
    value = policy.get("manifest_required")
    if isinstance(value, bool):
        return value
    return str(value or "").strip().lower() in {"1", "true", "yes", "on"}


def _read_bootstrap_metadata(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        tree = ast.parse(path.read_text(encoding="utf-8-sig"))
    except Exception:
        return {}

    constants: dict[str, Any] = {}
    for node in tree.body:
        target_name = ""
        value_node: ast.AST | None = None
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            target_name = node.targets[0].id
            value_node = node.value
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            target_name = node.target.id
            value_node = node.value
        if not target_name or value_node is None:
            continue
        try:
            constants[target_name] = ast.literal_eval(value_node)
        except Exception:
            continue

    result = {
        "bot_id": constants.get("BOT_ID"),
        "bot_code": constants.get("BOT_CODE") or constants.get("BOT_ID"),
        "bot_name": constants.get("BOT_NAME"),
        "version": constants.get("BOT_VERSION") or constants.get("VERSION"),
        "entrypoint": constants.get("ENTRYPOINT"),
        "runtime_language": constants.get("RUNTIME_LANGUAGE"),
        "profile_class": constants.get("PROFILE_CLASS"),
        "strategy_tags": constants.get("STRATEGY_TAGS"),
        "resource_hints": constants.get("RESOURCE_HINTS"),
        "manifest_source": "app/bootstrap.py",
    }
    return {key: value for key, value in result.items() if value not in (None, "", [], {})}


def _default_entrypoint(package_dir: Path) -> str:
    if (package_dir / "app" / "runner_impl.py").is_file():
        return "app.runner_impl:run"
    if (package_dir / "app" / "runner.py").is_file():
        return "app.runner:run"
    if (package_dir / "main.py").is_file():
        return "main.py"
    if (package_dir / "bot.py").is_file():
        return "bot.py"
    return ""


def _default_config_path(package_dir: Path) -> str:
    for candidate in (
        "config/settings.json",
        "config/settings.yaml",
        "config/default.json",
        "deploy/worker.config.template.json",
    ):
        if (package_dir / candidate).is_file():
            return candidate
    return ""


def _read_version(package_dir: Path) -> str:
    path = package_dir / "VERSION"
    if not path.is_file():
        return ""
    try:
        return path.read_text(encoding="utf-8-sig").strip()
    except Exception:
        return ""


def _strategy_tags(package_dir: Path, configured: Any) -> list[str]:
    raw: set[str] = set()
    if isinstance(configured, (list, tuple, set)):
        raw.update(_string(item) for item in configured)
    strategies_dir = package_dir / "strategies"
    if strategies_dir.is_dir():
        raw.update(path.stem for path in strategies_dir.glob("*.py") if path.stem != "__init__")
    config_dir = package_dir / "config" / "strategies"
    if config_dir.is_dir():
        raw.update(
            path.stem
            for path in config_dir.iterdir()
            if path.is_file() and path.suffix.lower() in {".json", ".yaml", ".yml"}
        )
    return sorted(item for item in raw if item)


def _safe_mapping(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        return {}
    result: dict[str, Any] = {}
    for key, item in value.items():
        key_text = _string(key)
        if not key_text or _is_secret_key(key_text):
            continue
        if isinstance(item, dict):
            result[key_text] = _safe_mapping(item)
        elif isinstance(item, (list, tuple)):
            result[key_text] = [
                _string(element) if not isinstance(element, dict) else _safe_mapping(element)
                for element in item
            ]
        elif isinstance(item, (str, int, float, bool)) or item is None:
            result[key_text] = item
    return result


def _is_secret_key(key: str) -> bool:
    lowered = key.lower()
    return any(part in lowered for part in _SECRET_KEY_PARTS)


def _normalize_profile(value: Any) -> str:
    raw = _string(value).lower()
    return raw if raw in {"light", "normal", "heavy"} else "normal"


def _string(value: Any) -> str:
    return str(value or "").strip()


def _normalize_bot_key(value: Any) -> str:
    return _string(value).casefold()
