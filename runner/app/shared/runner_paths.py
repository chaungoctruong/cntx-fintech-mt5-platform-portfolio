from __future__ import annotations

import json
import os
import re
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Mapping, Sequence


def _project_root(start: Path | None = None) -> Path:
    current = (start or Path(__file__)).resolve()
    for parent in (current, *current.parents):
        if (parent / "runner").is_dir():
            return parent
    return Path.cwd().resolve()


def _env(mapping: Mapping[str, str], *names: str, default: str = "") -> str:
    for name in names:
        value = str(mapping.get(name, "") or "").strip()
        if value:
            return value
    return default


def _env_int(mapping: Mapping[str, str], *names: str, default: int) -> int:
    raw = _env(mapping, *names, default=str(default))
    try:
        return int(raw)
    except Exception:
        return default


def _env_bool(mapping: Mapping[str, str], *names: str, default: bool) -> bool:
    raw = _env(mapping, *names, default="true" if default else "false").lower()
    return raw in {"1", "true", "yes", "on"}


def _resolve_path(value: str | os.PathLike[str], *, root: Path) -> Path:
    path = Path(str(value)).expanduser()
    if not path.is_absolute():
        path = root / path
    return path.resolve()


def _normalize_name(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", str(value or "").lower())


@dataclass(frozen=True, slots=True)
class RunnerPathConfig:
    runner_id: str
    broker: str
    slots_root: Path
    templates_root: Path
    packages_root: Path
    verify_root: Path
    ops_root: Path
    max_slots: int
    verify_workers_per_broker: int
    interactive_session_required: bool

    def to_dict(self) -> dict[str, object]:
        payload = asdict(self)
        for key in ("slots_root", "templates_root", "packages_root", "verify_root", "ops_root"):
            payload[key] = str(payload[key])
        return payload


@dataclass(frozen=True, slots=True)
class BrokerConfig:
    name: str
    servers: tuple[str, ...]
    package_path: Path
    verify_workers: tuple[Path, ...]
    slots_root: Path

    def matches(self, *, broker: str = "", server: str = "") -> bool:
        broker_key = _normalize_name(broker)
        server_key = _normalize_name(server)
        if broker_key and broker_key == _normalize_name(self.name):
            return True
        return bool(server_key and any(server_key == _normalize_name(item) for item in self.servers))

    def to_dict(self) -> dict[str, object]:
        return {
            "name": self.name,
            "servers": list(self.servers),
            "package_path": str(self.package_path),
            "verify_workers": [str(path) for path in self.verify_workers],
            "slots_root": str(self.slots_root),
        }


@dataclass(frozen=True, slots=True)
class SlotInventoryEntry:
    slot_id: str
    exists: bool
    path: Path
    terminal_path: Path | None
    manifest_path: Path | None
    broker: str
    server: str
    state: str
    ipc_ready: bool | None
    accounts_dat: bool
    servers_dat: bool
    dirty_credential_pattern: bool
    provisioning_login_ini: bool
    recommendation: str

    def to_dict(self) -> dict[str, object]:
        payload = asdict(self)
        payload["path"] = str(self.path)
        payload["terminal_path"] = str(self.terminal_path) if self.terminal_path else ""
        payload["manifest_path"] = str(self.manifest_path) if self.manifest_path else ""
        return payload


def load_runner_path_config(
    env: Mapping[str, str] | None = None,
    *,
    project_root: Path | None = None,
) -> RunnerPathConfig:
    mapping = env or os.environ
    root = (project_root or _project_root()).resolve()
    return RunnerPathConfig(
        runner_id=_env(mapping, "RUNNER_ID", "NODE_ID", default="runner-win-01"),
        broker=_env(mapping, "RUNNER_BROKER", default=""),
        slots_root=_resolve_path(
            _env(mapping, "RUNNER_SLOTS_ROOT", "MT5_INSTANCES_DIR", default=str(root / "engineer" / "slots")),
            root=root,
        ),
        templates_root=_resolve_path(
            _env(mapping, "RUNNER_TEMPLATES_ROOT", "TEMPLATES_ROOT", default=str(root / "engineer" / "templates")),
            root=root,
        ),
        packages_root=_resolve_path(
            _env(mapping, "RUNNER_PACKAGES_ROOT", default=str(root / "engineer" / "packages")),
            root=root,
        ),
        verify_root=_resolve_path(
            _env(mapping, "RUNNER_VERIFY_ROOT", default=str(root / "engineer" / "verify")),
            root=root,
        ),
        ops_root=_resolve_path(_env(mapping, "RUNNER_OPS_ROOT", default=str(root / "ops")), root=root),
        max_slots=max(1, _env_int(mapping, "RUNNER_MAX_SLOTS", "MT5_MAX_INSTANCES", "MAX_SLOTS", default=15)),
        verify_workers_per_broker=max(0, _env_int(mapping, "RUNNER_VERIFY_WORKERS_PER_BROKER", default=0)),
        interactive_session_required=_env_bool(mapping, "RUNNER_INTERACTIVE_SESSION_REQUIRED", default=True),
    )


def _broker_config_path(
    env: Mapping[str, str],
    *,
    project_root: Path,
    config_path: str | os.PathLike[str] | None,
) -> Path | None:
    if config_path:
        return _resolve_path(config_path, root=project_root)
    configured = _env(env, "RUNNER_BROKERS_CONFIG", default="")
    if configured:
        return _resolve_path(configured, root=project_root)
    candidate = project_root / "runner" / "config" / "brokers.json"
    return candidate if candidate.exists() else None


def _default_broker_configs(paths: RunnerPathConfig) -> dict[str, BrokerConfig]:
    return {
        "DBGMarkets": BrokerConfig(
            name="DBGMarkets",
            servers=("DBGMarkets-Live",),
            package_path=(paths.packages_root / "dbgmarkets").resolve(),
            verify_workers=tuple(),
            slots_root=paths.slots_root,
        ),
        "Exness": BrokerConfig(
            name="Exness",
            servers=("Exness-MT5Trial17",),
            package_path=(paths.packages_root / "exness").resolve(),
            verify_workers=tuple(),
            slots_root=paths.slots_root,
        ),
    }


def load_broker_configs(
    env: Mapping[str, str] | None = None,
    *,
    project_root: Path | None = None,
    config_path: str | os.PathLike[str] | None = None,
) -> dict[str, BrokerConfig]:
    mapping = env or os.environ
    root = (project_root or _project_root()).resolve()
    paths = load_runner_path_config(mapping, project_root=root)
    path = _broker_config_path(mapping, project_root=root, config_path=config_path)
    if path is None or not path.exists():
        return _default_broker_configs(paths)

    raw = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(raw, dict):
        raise ValueError("broker_config_must_be_object")

    configs: dict[str, BrokerConfig] = {}
    for name, payload in raw.items():
        if not isinstance(payload, dict):
            continue
        servers = tuple(str(item).strip() for item in payload.get("servers", []) if str(item).strip())
        package_path = _resolve_path(
            str(payload.get("package_path") or paths.packages_root / _normalize_name(name)),
            root=root,
        )
        slots_root = _resolve_path(str(payload.get("slots_root") or paths.slots_root), root=root)
        verify_workers = tuple(
            _resolve_path(str(item), root=root)
            for item in payload.get("verify_workers", [])
            if str(item).strip()
        )
        configs[str(name)] = BrokerConfig(
            name=str(name),
            servers=servers,
            package_path=package_path,
            verify_workers=verify_workers,
            slots_root=slots_root,
        )
    return configs or _default_broker_configs(paths)


def resolve_broker_config(
    *,
    broker: str = "",
    server: str = "",
    configs: Mapping[str, BrokerConfig] | None = None,
    env: Mapping[str, str] | None = None,
    project_root: Path | None = None,
    config_path: str | os.PathLike[str] | None = None,
) -> BrokerConfig | None:
    broker_configs = dict(configs or load_broker_configs(env, project_root=project_root, config_path=config_path))
    for item in broker_configs.values():
        if item.matches(broker=broker, server=server):
            return item
    return None


def canonical_broker_name(
    *,
    broker: str = "",
    server: str = "",
    env: Mapping[str, str] | None = None,
    project_root: Path | None = None,
    config_path: str | os.PathLike[str] | None = None,
) -> str:
    """Return the configured broker name even when callers pass a server.

    Linux/account payloads sometimes carry broker-ish values from broker,
    server, or provider fields. Runtime slot matching must compare canonical
    broker names so `DBGMarkets-Live` does not reject a `DBGMarkets` slot.
    Unknown brokers intentionally fall back to the raw broker string.
    """
    raw_broker = str(broker or "").strip()
    resolved = resolve_broker_config(
        broker=raw_broker,
        server=str(server or "").strip(),
        env=env,
        project_root=project_root,
        config_path=config_path,
    )
    return resolved.name if resolved is not None else raw_broker


def _read_text(path: Path) -> str:
    try:
        raw = path.read_bytes()
    except Exception:
        return ""
    if raw.startswith(b"\xff\xfe"):
        return raw.decode("utf-16le", errors="ignore")
    sample = raw[:200]
    if sample and sample[1::2].count(0) > max(4, len(sample) // 6):
        return raw.decode("utf-16le", errors="ignore")
    for encoding in ("utf-8-sig", "utf-16", "utf-16le", "cp1252"):
        try:
            return raw.decode(encoding, errors="ignore")
        except Exception:
            continue
    return ""


def _read_json(path: Path) -> dict[str, object]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8-sig"))
    except Exception:
        return {}
    return dict(payload) if isinstance(payload, dict) else {}


def _manifest_value(manifest: Mapping[str, object], names: Sequence[str]) -> object:
    for name in names:
        if name in manifest:
            return manifest[name]
    return None


def _config_files(slot_path: Path, name: str) -> list[Path]:
    candidates = [
        slot_path / name,
        slot_path / "config" / name,
        slot_path / "Config" / name,
    ]
    return [path for path in candidates if path.exists() and path.is_file()]


def _ini_value(paths: Sequence[Path], key: str) -> str:
    pattern = re.compile(rf"^\s*{re.escape(key)}\s*=\s*(.*?)\s*$", re.IGNORECASE | re.MULTILINE)
    for path in paths:
        match = pattern.search(_read_text(path))
        if match:
            return match.group(1).strip().strip('"')
    return ""


def has_dirty_credential_pattern(paths: Sequence[Path]) -> bool:
    for path in paths:
        text = _read_text(path)
        has_runtime_autologin = (
            re.search(r"^\s*Login\s*=\s*[1-9][0-9]*\s*$", text, re.IGNORECASE | re.MULTILINE)
            and re.search(r"^\s*Password\s*=", text, re.IGNORECASE | re.MULTILINE)
            and re.search(r"^\s*Server\s*=\s*\S+", text, re.IGNORECASE | re.MULTILINE)
            and re.search(r"^\s*AutoConnect\s*=\s*1\s*$", text, re.IGNORECASE | re.MULTILINE)
        )
        if (
            has_runtime_autologin
            or (
                re.search(r"^\s*Login\s*=\s*[1-9][0-9]*\s*$", text, re.IGNORECASE | re.MULTILINE)
                and re.search(r"^\s*Password\s*=\s*$", text, re.IGNORECASE | re.MULTILINE)
                and re.search(r"^\s*AutoConnect\s*=\s*1\s*$", text, re.IGNORECASE | re.MULTILINE)
            )
        ):
            return True
    return False


def _recommendation(*, exists: bool, terminal: bool, state: str, ipc_ready: bool | None, dirty: bool, provisioning_login: bool) -> str:
    if not exists:
        return "REBUILD_CANDIDATE"
    if state.upper() in {"DEGRADED", "BROKEN", "REJECTED"}:
        return "DEGRADED_DO_NOT_USE"
    if dirty or provisioning_login:
        return "REBUILD_CANDIDATE"
    if terminal and ipc_ready is True:
        return "KEEP_READY"
    return "KEEP_BUT_REVIEW"


def scan_slots(
    slots_root: str | os.PathLike[str],
    *,
    slot_start: int = 1,
    slot_count: int | None = None,
    max_slots: int | None = None,
) -> list[SlotInventoryEntry]:
    root = Path(slots_root).expanduser().resolve()
    if slot_count is None:
        if max_slots is not None:
            slot_count = max(0, int(max_slots) - int(slot_start) + 1)
        elif root.exists():
            slot_count = len([path for path in root.iterdir() if path.is_dir() and re.match(r"slot_[0-9]{2}$", path.name)])
        else:
            slot_count = 0

    entries: list[SlotInventoryEntry] = []
    for idx in range(int(slot_start), int(slot_start) + int(slot_count or 0)):
        slot_id = f"slot_{idx:02d}"
        slot_path = root / slot_id
        exists = slot_path.exists() and slot_path.is_dir()
        terminal = slot_path / "terminal64.exe"
        terminal_path = terminal if terminal.exists() else None
        manifest_path = slot_path / "slot_manifest.json"
        manifest = _read_json(manifest_path) if manifest_path.exists() else {}
        ini_paths = [
            *_config_files(slot_path, "common.ini"),
            *_config_files(slot_path, "config.ini"),
            *_config_files(slot_path, "terminal.ini"),
        ] if exists else []
        accounts_dat = bool(_config_files(slot_path, "accounts.dat")) if exists else False
        servers_dat = bool(_config_files(slot_path, "servers.dat")) if exists else False
        provisioning_login = bool(_config_files(slot_path, "provisioning_login.ini")) if exists else False
        dirty = has_dirty_credential_pattern(ini_paths)
        broker = str(_manifest_value(manifest, ("broker", "broker_name", "runner_broker")) or "").strip()
        server = str(_manifest_value(manifest, ("server", "mt5_server", "broker_server")) or "").strip()
        if not server:
            server = _ini_value(ini_paths, "Server")
        if not broker and server:
            resolved = resolve_broker_config(server=server)
            broker = resolved.name if resolved else ""
        raw_ipc = _manifest_value(manifest, ("ipc_ready", "ipcReady", "IPC_READY"))
        ipc_ready = raw_ipc if isinstance(raw_ipc, bool) else None
        state = str(_manifest_value(manifest, ("state", "slot_state", "runtime_state")) or "").strip()
        entries.append(
            SlotInventoryEntry(
                slot_id=slot_id,
                exists=exists,
                path=slot_path,
                terminal_path=terminal_path,
                manifest_path=manifest_path if manifest_path.exists() else None,
                broker=broker,
                server=server,
                state=state,
                ipc_ready=ipc_ready,
                accounts_dat=accounts_dat,
                servers_dat=servers_dat,
                dirty_credential_pattern=dirty,
                provisioning_login_ini=provisioning_login,
                recommendation=_recommendation(
                    exists=exists,
                    terminal=terminal_path is not None,
                    state=state,
                    ipc_ready=ipc_ready,
                    dirty=dirty,
                    provisioning_login=provisioning_login,
                ),
            )
        )
    return entries
