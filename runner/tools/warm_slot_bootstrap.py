"""Build warm MT5 runtime bootstrap packages from known-good slot patterns.

This tool exists because a clean MT5 broker package can be security-clean yet
still not be Python-IPC-ready.  The product contract is:

    clean broker package -> warm bootstrap candidate -> resident worker certifies IPC_READY

The bootstrap copy is not a START gate.  It only captures the runtime footprint
that repeatedly-working slots already have, while keeping START guarded by
resident-worker ownership and `ipc_ready=true`.

Secrets must never be printed.  Account state is quarantined by default.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

_repo_root = Path(__file__).resolve().parents[2]
if str(_repo_root) not in sys.path:
    sys.path.insert(0, str(_repo_root))

from runner.app.shared.mt5_credential_state import detect_dirty_mt5_credential_state

try:
    import psutil
except ImportError:  # pragma: no cover - depends on host package set.
    psutil = None


TEXT_EXTENSIONS = {
    ".cfg",
    ".conf",
    ".ini",
    ".json",
    ".log",
    ".md",
    ".set",
    ".txt",
    ".xml",
}
MAX_TEXT_SCAN_BYTES = 2 * 1024 * 1024
VOLATILE_DIR_NAMES = {
    "logs",
    "log",
    "__pycache__",
}
VOLATILE_RELATIVE_PARTS = {
    ("mql5", "logs"),
    ("mql5", "experts", "logs"),
    ("tester", "logs"),
}
TRANSIENT_FILE_NAMES = {
    "provisioning_login.ini",
}


@dataclass(slots=True)
class ProcessSnapshot:
    pid: int
    command_line: str = ""
    cwd: str = ""


@dataclass(slots=True)
class SlotAudit:
    slot_id: str
    path: str
    terminal_path: str
    terminal_exists: bool
    running_pids: list[int] = field(default_factory=list)
    launch_command: str = ""
    launch_cwd: str = ""
    config_accounts_dat: int = 0
    config_servers_dat: int = 0
    has_config_ini: bool = False
    has_common_ini: bool = False
    has_terminal_ini: bool = False
    has_terminal_license: bool = False
    credential_state: str = ""
    credential_state_reason: str = ""
    latest_authorized_server: str = ""
    latest_synchronized_company: str = ""
    template_meta_source_slot: str = ""
    template_meta_smoke_source_pass: bool | None = None
    manifest_state: str = ""
    manifest_ipc_ready: bool | None = None
    warm_pattern_candidate: bool = False
    risks: list[str] = field(default_factory=list)


@dataclass(slots=True)
class BootstrapBuildResult:
    built: bool
    dry_run: bool
    source_slot: str
    source_path: str
    base_path: str
    account_state_policy: str
    actions: list[str] = field(default_factory=list)
    secret_findings: list[str] = field(default_factory=list)
    manifest_path: str = ""
    risk: str = "LOW"
    reason: str = ""


@dataclass(slots=True)
class TargetPlan:
    slot_id: str
    path: str
    exists: bool
    running_pids: list[int] = field(default_factory=list)
    manifest_state: str = ""
    manifest_ipc_ready: bool | None = None
    planned_action: str = ""
    can_apply: bool = False
    risk: str = "LOW"
    reason: str = ""


@dataclass(slots=True)
class TargetApplyResult:
    slot_id: str
    path: str
    applied: bool
    actions: list[str] = field(default_factory=list)
    risk: str = "LOW"
    reason: str = ""
    manifest_path: str = ""


def _repo_path(*parts: str) -> Path:
    return _repo_root.joinpath(*parts).resolve()


def _slots_root() -> Path:
    return _repo_path("engineer", "slots")


def _runtime_bases_root() -> Path:
    return _repo_path("engineer", "runtime_bases")


def _reports_root() -> Path:
    return _repo_path("ops", "warm_slot_bootstrap_reports")


def _slot_name(value: int | str) -> str:
    text = str(value).strip()
    if text.lower().startswith("slot_"):
        return f"slot_{int(text.split('_', 1)[1]):02d}"
    return f"slot_{int(text):02d}"


def _parse_slot_range(text: str) -> list[str]:
    result: list[str] = []
    for chunk in str(text or "").split(","):
        part = chunk.strip()
        if not part:
            continue
        if "-" in part:
            start_text, end_text = part.split("-", 1)
            start = int(start_text.replace("slot_", ""))
            end = int(end_text.replace("slot_", ""))
            result.extend(_slot_name(number) for number in range(start, end + 1))
        else:
            result.append(_slot_name(part))
    return list(dict.fromkeys(result))


def _read_json(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        loaded = json.loads(path.read_text(encoding="utf-8-sig"))
    except Exception:
        return {}
    return loaded if isinstance(loaded, dict) else {}


def _count_config_file(slot_dir: Path, name: str) -> int:
    seen: set[str] = set()
    count = 0
    for config_name in ("Config", "config"):
        path = slot_dir / config_name / name
        try:
            key = str(path.resolve()).lower()
        except Exception:
            key = str(path).lower()
        if key in seen:
            continue
        seen.add(key)
        if path.is_file():
            count += 1
    return count


def _has_config_file(slot_dir: Path, name: str) -> bool:
    return _count_config_file(slot_dir, name) > 0


def _mask_login_text(text: str) -> str:
    def repl(match: re.Match[str]) -> str:
        value = match.group(1)
        if len(value) <= 4:
            return "'***'"
        return f"'{value[:2]}***{value[-2:]}'"

    return re.sub(r"'(\d{4,})'", repl, text or "")


def _safe_decode(raw: bytes) -> str:
    for encoding in ("utf-16le", "utf-8-sig", "utf-8", "cp1252"):
        try:
            return raw.decode(encoding, errors="ignore")
        except Exception:
            continue
    return raw.decode("utf-8", errors="ignore")


def _read_text_with_encoding(path: Path) -> tuple[str, str]:
    raw = path.read_bytes()
    if raw.startswith(b"\xff\xfe"):
        return raw.decode("utf-16le", errors="ignore"), "utf-16le"
    sample = raw[:200]
    if sample and sample[1::2].count(0) > max(4, len(sample) // 6):
        return raw.decode("utf-16le", errors="ignore"), "utf-16le"
    for encoding in ("utf-8-sig", "utf-8", "cp1252"):
        try:
            return raw.decode(encoding), encoding
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="ignore"), "utf-8"


def _processes_for_terminal(terminal_path: Path) -> list[ProcessSnapshot]:
    if not terminal_path:
        return []
    try:
        target = str(terminal_path.resolve()).lower()
    except Exception:
        target = str(terminal_path).lower()
    if psutil is None:
        return _processes_for_terminal_windows(target)
    matches: list[ProcessSnapshot] = []
    for proc in psutil.process_iter(attrs=["pid", "exe", "cmdline", "cwd"]):
        try:
            exe = str(proc.info.get("exe") or "").lower()
            cmdline_items = [str(item) for item in (proc.info.get("cmdline") or [])]
            command_line = " ".join(cmdline_items)
            normalized_cmd = command_line.replace("\\", "/").lower()
            normalized_target = target.replace("\\", "/").lower()
            if exe != target and normalized_target not in normalized_cmd:
                continue
            cwd = str(proc.info.get("cwd") or "")
            matches.append(ProcessSnapshot(int(proc.info["pid"]), command_line, cwd))
        except (psutil.AccessDenied, psutil.NoSuchProcess):
            continue
    return matches


def _processes_for_terminal_windows(target: str) -> list[ProcessSnapshot]:
    if os.name != "nt":
        return []
    command = (
        "$ErrorActionPreference='SilentlyContinue'; "
        "Get-CimInstance Win32_Process -Filter \"name='terminal64.exe'\" | "
        "Select-Object ProcessId,ExecutablePath,CommandLine | ConvertTo-Json -Compress"
    )
    try:
        raw = subprocess.check_output(
            ["powershell", "-NoProfile", "-Command", command],
            text=True,
            stderr=subprocess.DEVNULL,
            timeout=5,
        ).strip()
    except Exception:
        return []
    if not raw:
        return []
    try:
        loaded = json.loads(raw)
    except json.JSONDecodeError:
        return []
    items = loaded if isinstance(loaded, list) else [loaded]
    normalized_target = target.replace("\\", "/").lower()
    matches: list[ProcessSnapshot] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        exe = str(item.get("ExecutablePath") or "").replace("\\", "/").lower()
        cmd = str(item.get("CommandLine") or "")
        normalized_cmd = cmd.replace("\\", "/").lower()
        if exe != normalized_target and normalized_target not in normalized_cmd:
            continue
        try:
            pid = int(item.get("ProcessId") or 0)
        except (TypeError, ValueError):
            pid = 0
        if pid > 0:
            matches.append(ProcessSnapshot(pid=pid, command_line=cmd, cwd=""))
    return matches


def _latest_network_evidence(slot_dir: Path, expected_server: str = "") -> tuple[str, str]:
    logs_dir = slot_dir / "logs"
    if not logs_dir.is_dir():
        return "", ""
    try:
        logs = sorted(logs_dir.glob("*.log"), key=lambda item: item.stat().st_mtime, reverse=True)[:5]
    except OSError:
        return "", ""
    authorized_server = ""
    synchronized_company = ""
    auth_pattern = re.compile(r"authorized on ([A-Za-z0-9_.#\- ]+)")
    sync_pattern = re.compile(r"terminal synchronized with ([^:]+)")
    for log_path in logs:
        try:
            raw = log_path.read_bytes()[-512_000:]
        except OSError:
            continue
        text = _safe_decode(raw)
        for line in reversed(text.splitlines()):
            if not authorized_server and "authorized on" in line:
                masked = _mask_login_text(line)
                match = auth_pattern.search(masked)
                if match:
                    authorized_server = match.group(1).strip()
                    if expected_server and expected_server.lower() in authorized_server.lower():
                        # Keep exact known server name for clean evidence.
                        authorized_server = expected_server
            if not synchronized_company and "terminal synchronized with" in line:
                masked = _mask_login_text(line)
                match = sync_pattern.search(masked)
                if match:
                    synchronized_company = match.group(1).strip()
            if authorized_server and synchronized_company:
                return authorized_server, synchronized_company
    return authorized_server, synchronized_company


def audit_slot(slot_id: str, *, slots_root: Path | None = None, expected_server: str = "") -> SlotAudit:
    slot_id = _slot_name(slot_id)
    root = Path(slots_root or _slots_root()).resolve()
    slot_dir = root / slot_id
    terminal = slot_dir / "terminal64.exe"
    processes = _processes_for_terminal(terminal)
    credential = detect_dirty_mt5_credential_state(slot_dir, clean_template=False)
    meta = _read_json(slot_dir / "template_meta.json")
    manifest = _read_json(slot_dir / "slot_manifest.json")
    authorized_server, synchronized_company = _latest_network_evidence(slot_dir, expected_server=expected_server)

    risks: list[str] = []
    if not slot_dir.is_dir():
        risks.append("slot_missing")
    if not terminal.is_file():
        risks.append("terminal_missing")
    if credential.is_dirty:
        risks.append(f"dirty_credential_state:{credential.status}")
    if credential.accounts_dat_count <= 0:
        risks.append("no_accounts_dat_warm_state")
    if credential.servers_dat_count <= 0:
        risks.append("no_servers_dat")
    if not processes:
        risks.append("terminal_not_running")
    if expected_server and authorized_server and expected_server.lower() not in authorized_server.lower():
        risks.append("latest_server_mismatch")

    launch_command = processes[0].command_line if processes else ""
    warm_candidate = bool(
        slot_dir.is_dir()
        and terminal.is_file()
        and credential.accounts_dat_count > 0
        and credential.servers_dat_count > 0
        and not credential.is_dirty
        and _has_config_file(slot_dir, "config.ini")
        and (not expected_server or not authorized_server or expected_server.lower() in authorized_server.lower())
    )
    if processes and "/portable" not in launch_command.lower():
        risks.append("running_terminal_not_portable")
        warm_candidate = False

    return SlotAudit(
        slot_id=slot_id,
        path=str(slot_dir),
        terminal_path=str(terminal),
        terminal_exists=terminal.is_file(),
        running_pids=[item.pid for item in processes],
        launch_command=launch_command.replace("\\", "/"),
        launch_cwd=(processes[0].cwd.replace("\\", "/") if processes else ""),
        config_accounts_dat=credential.accounts_dat_count,
        config_servers_dat=credential.servers_dat_count,
        has_config_ini=_has_config_file(slot_dir, "config.ini"),
        has_common_ini=_has_config_file(slot_dir, "common.ini"),
        has_terminal_ini=_has_config_file(slot_dir, "terminal.ini"),
        has_terminal_license=_has_config_file(slot_dir, "terminal.lic"),
        credential_state=credential.status,
        credential_state_reason=credential.reason,
        latest_authorized_server=authorized_server,
        latest_synchronized_company=synchronized_company,
        template_meta_source_slot=str(meta.get("source_slot") or ""),
        template_meta_smoke_source_pass=meta.get("smoke_source_pass") if "smoke_source_pass" in meta else None,
        manifest_state=str(manifest.get("state") or ""),
        manifest_ipc_ready=manifest.get("ipc_ready") if "ipc_ready" in manifest else None,
        warm_pattern_candidate=warm_candidate,
        risks=risks,
    )


def choose_source_slot(audits: list[SlotAudit], explicit_source: str = "") -> SlotAudit | None:
    if explicit_source:
        wanted = _slot_name(explicit_source)
        return next((item for item in audits if item.slot_id == wanted), None)
    candidates = [item for item in audits if item.warm_pattern_candidate]
    if not candidates:
        return None

    def score(item: SlotAudit) -> tuple[int, int, int]:
        smoke = 1 if item.template_meta_smoke_source_pass else 0
        running = 1 if item.running_pids else 0
        # Prefer lower slot number for predictable output after quality ties.
        slot_number = int(item.slot_id.split("_", 1)[1])
        return (smoke, running, -slot_number)

    return sorted(candidates, key=score, reverse=True)[0]


def _should_skip_copy(path: Path, source_root: Path) -> bool:
    rel_parts = tuple(part.lower() for part in path.relative_to(source_root).parts)
    if path.name.lower() in TRANSIENT_FILE_NAMES:
        return True
    if rel_parts and rel_parts[0] in VOLATILE_DIR_NAMES:
        return True
    if path.is_dir() and path.name.lower() in VOLATILE_DIR_NAMES:
        return True
    for volatile in VOLATILE_RELATIVE_PARTS:
        if len(rel_parts) >= len(volatile) and rel_parts[: len(volatile)] == volatile:
            return True
    return False


def _copy_slot_tree(source: Path, target: Path) -> list[str]:
    actions: list[str] = []
    for item in sorted(source.rglob("*"), key=lambda p: str(p.relative_to(source)).lower()):
        if _should_skip_copy(item, source):
            if item.is_dir():
                actions.append(f"skip_dir:{item.relative_to(source)}")
            elif item.is_file():
                actions.append(f"skip_file:{item.relative_to(source)}")
            continue
        rel = item.relative_to(source)
        dest = target / rel
        if item.is_dir():
            dest.mkdir(parents=True, exist_ok=True)
            continue
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(item, dest)
        actions.append(f"copy_file:{rel}")
    return actions


def _quarantine_accounts_dat(base_template: Path) -> list[str]:
    actions: list[str] = []
    quarantine = base_template / "_quarantine_account_state"
    for config_name in ("Config", "config"):
        source = base_template / config_name / "accounts.dat"
        if not source.is_file():
            continue
        dest = quarantine / config_name / "accounts.dat"
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(source), str(dest))
        actions.append(f"quarantine_account_state:{source.relative_to(base_template)}")
    return actions


def _text_secret_findings(root: Path) -> list[str]:
    findings: list[str] = []
    key_pattern = re.compile(r"(?im)^[ \t]*(password|token|secret)[ \t]*=[ \t]*(\S+)")
    benign_values = {"0", "false", "no", "off", "none", "null", '""', "''"}
    for path in root.rglob("*"):
        if not path.is_file():
            continue
        if path.suffix.lower() not in TEXT_EXTENSIONS:
            continue
        try:
            if path.stat().st_size > MAX_TEXT_SCAN_BYTES:
                continue
            text = _safe_decode(path.read_bytes())
        except OSError:
            continue
        for match in key_pattern.finditer(text):
            value = str(match.group(2) or "").strip()
            if not value or value.lower() in benign_values or set(value) <= {"*"}:
                continue
            findings.append(str(path.relative_to(root)).replace("\\", "/"))
            break
    return findings


def _sanitize_text_secret_values(root: Path) -> list[str]:
    sanitized: list[str] = []
    secret_line = re.compile(r"(?im)^(\s*)(password|token|secret)(\s*=\s*)(.*)$")
    benign_values = {"", "0", "false", "no", "off", "none", "null", '""', "''"}
    for path in root.rglob("*"):
        if not path.is_file() or path.suffix.lower() not in TEXT_EXTENSIONS:
            continue
        try:
            if path.stat().st_size > MAX_TEXT_SCAN_BYTES:
                continue
            text, encoding = _read_text_with_encoding(path)
        except OSError:
            continue

        changed = False

        def repl(match: re.Match[str]) -> str:
            nonlocal changed
            value = str(match.group(4) or "").strip()
            if not value or value.lower() in benign_values or set(value) <= {"*"}:
                return match.group(0)
            changed = True
            return f"{match.group(1)}{match.group(2)}{match.group(3)}"

        new_text = secret_line.sub(repl, text)
        if not changed:
            continue
        path.write_text(new_text, encoding=encoding)
        sanitized.append(str(path.relative_to(root)).replace("\\", "/"))
    return sanitized


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _write_checksums(root: Path) -> Path:
    lines: list[str] = []
    for path in sorted(root.rglob("*"), key=lambda p: str(p.relative_to(root)).lower()):
        if not path.is_file():
            continue
        rel = str(path.relative_to(root)).replace("\\", "/")
        if rel == "CHECKSUMS.sha256":
            continue
        lines.append(f"{_sha256(path)}  {rel}")
    target = root / "CHECKSUMS.sha256"
    target.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")
    return target


def build_warm_bootstrap_base(
    source: SlotAudit,
    *,
    broker: str,
    server: str,
    account_state_policy: str = "quarantine",
    base_root: Path | None = None,
    dry_run: bool = True,
) -> BootstrapBuildResult:
    if not source.warm_pattern_candidate:
        return BootstrapBuildResult(
            built=False,
            dry_run=dry_run,
            source_slot=source.slot_id,
            source_path=source.path,
            base_path="",
            account_state_policy=account_state_policy,
            risk="HIGH",
            reason="source_not_warm_pattern_candidate",
        )

    ts = time.strftime("%Y%m%d_%H%M%S")
    root = Path(base_root or _runtime_bases_root()).resolve()
    base_path = root / f"{broker.lower()}_warm_slot_bootstrap_v{ts}"
    template_path = base_path / "slot_template"
    actions = [
        f"mkdir:{base_path}",
        f"copy_warm_footprint:{source.path} -> {template_path}",
    ]
    if account_state_policy == "quarantine":
        actions.append("quarantine_active_accounts_dat")
    elif account_state_policy == "preserve-source-state":
        actions.append("preserve_active_accounts_dat_with_security_notes")
    else:
        return BootstrapBuildResult(
            built=False,
            dry_run=dry_run,
            source_slot=source.slot_id,
            source_path=source.path,
            base_path=str(base_path),
            account_state_policy=account_state_policy,
            actions=actions,
            risk="HIGH",
            reason=f"unsupported_account_state_policy:{account_state_policy}",
        )

    if dry_run:
        return BootstrapBuildResult(
            built=False,
            dry_run=True,
            source_slot=source.slot_id,
            source_path=source.path,
            base_path=str(base_path),
            account_state_policy=account_state_policy,
            actions=actions,
            risk="MEDIUM" if account_state_policy == "preserve-source-state" else "LOW",
            reason="dry_run",
        )

    if base_path.exists():
        raise RuntimeError(f"bootstrap_base_already_exists:{base_path}")
    template_path.mkdir(parents=True, exist_ok=True)
    actions.extend(_copy_slot_tree(Path(source.path), template_path))
    if account_state_policy == "quarantine":
        actions.extend(_quarantine_accounts_dat(template_path))
    sanitized_text_secrets = _sanitize_text_secret_values(template_path)
    actions.extend(f"sanitize_text_secret:{item}" for item in sanitized_text_secrets)

    secret_findings = _text_secret_findings(template_path)
    manifest = {
        "package_name": base_path.name,
        "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "broker": broker,
        "server": server,
        "source_slot": source.slot_id,
        "source_path": source.path,
        "source_evidence": asdict(source),
        "runtime_base_type": "warm_slot_bootstrap",
        "not_clean_template": True,
        "use_for_runtime_clone": True,
        "use_for_verify_worker": False,
        "requires_resident_worker_certification": True,
        "requires_ipc_ready_before_start": True,
        "contains_plaintext_secret": bool(secret_findings),
        "secret_scan_findings_count": len(secret_findings),
        "sanitized_text_secret_files": sanitized_text_secrets,
        "account_state_policy": account_state_policy,
        "accounts_dat_active_in_template": account_state_policy == "preserve-source-state",
        "servers_dat_policy": "kept_for_broker_cache",
        "password_source_policy": "runtime_command_or_DPAPI_or_memory_only",
        "production_invariant": "1 account -> 1 slot -> 1 terminal64.exe -> 1 resident worker owns MT5",
    }
    manifest_path = base_path / "WARM_SLOT_BOOTSTRAP_MANIFEST.json"
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    (base_path / "README.md").write_text(
        "\n".join(
            [
                "# Warm Slot Bootstrap",
                "",
                "This package captures a known-good MT5 slot runtime footprint.",
                "It is not a clean broker package and it is not a START gate.",
                "A resident worker must certify every cloned slot as IPC_READY before use.",
                "",
                f"- Broker: {broker}",
                f"- Server: {server}",
                f"- Source slot: {source.slot_id}",
                f"- Account state policy: {account_state_policy}",
                "- Passwords must come from the runtime command/secret path, not this package.",
                "",
            ]
        ),
        encoding="utf-8",
    )
    (base_path / "SECURITY_NOTES.md").write_text(
        "\n".join(
            [
                "# Security Notes",
                "",
                "- No password/token/secret values should be stored in this package.",
                "- `accounts.dat` is quarantined by default unless an explicit parking-state policy is used.",
                "- `servers.dat` is kept as broker/server cache.",
                "- This package must not be used as a verify-worker source.",
                "",
            ]
        ),
        encoding="utf-8",
    )
    checksums = _write_checksums(base_path)
    actions.append(f"write_manifest:{manifest_path.name}")
    actions.append(f"write_checksums:{checksums.name}")
    return BootstrapBuildResult(
        built=True,
        dry_run=False,
        source_slot=source.slot_id,
        source_path=source.path,
        base_path=str(base_path),
        account_state_policy=account_state_policy,
        actions=actions,
        secret_findings=secret_findings,
        manifest_path=str(manifest_path),
        risk="HIGH" if secret_findings else ("MEDIUM" if account_state_policy == "preserve-source-state" else "LOW"),
        reason="built",
    )


def plan_target_slot(slot_id: str, *, base_path: str, slots_root: Path | None = None) -> TargetPlan:
    slot_id = _slot_name(slot_id)
    root = Path(slots_root or _slots_root()).resolve()
    slot_dir = root / slot_id
    terminal = slot_dir / "terminal64.exe"
    processes = _processes_for_terminal(terminal)
    manifest = _read_json(slot_dir / "slot_manifest.json")
    state = str(manifest.get("state") or "")
    ipc_ready = manifest.get("ipc_ready") if "ipc_ready" in manifest else None
    reason = ""
    risk = "LOW"
    can_apply = True
    if processes:
        reason = "target_terminal_running"
        risk = "HIGH"
        can_apply = False
    elif state in {"ACTIVE", "RUNNING", "RESERVED", "STOPPING"}:
        reason = f"target_state_not_safe:{state}"
        risk = "HIGH"
        can_apply = False
    elif state in {"DEGRADED", "REJECTED"}:
        reason = f"target_state_requires_quarantine:{state}"
        risk = "MEDIUM"
        can_apply = False
    elif slot_dir.exists():
        reason = "target_exists_requires_explicit_quarantine"
        risk = "MEDIUM"
        can_apply = False
    else:
        reason = "target_missing_ok"
    action = "copy_from_warm_bootstrap" if can_apply else "refuse_apply_until_quarantine_or_stop"
    if not base_path:
        action = "plan_only_no_base_selected"
    return TargetPlan(
        slot_id=slot_id,
        path=str(slot_dir),
        exists=slot_dir.exists(),
        running_pids=[item.pid for item in processes],
        manifest_state=state,
        manifest_ipc_ready=ipc_ready,
        planned_action=action,
        can_apply=can_apply,
        risk=risk,
        reason=reason,
    )


def apply_target_slot(
    slot_id: str,
    *,
    base_path: str,
    broker: str,
    server: str,
    slots_root: Path | None = None,
    quarantine_existing: bool = False,
) -> TargetApplyResult:
    plan = plan_target_slot(slot_id, base_path=base_path, slots_root=slots_root)
    if plan.running_pids:
        return TargetApplyResult(
            slot_id=plan.slot_id,
            path=plan.path,
            applied=False,
            risk="HIGH",
            reason="target_terminal_running_refuse_stop_or_overwrite",
        )
    base = Path(base_path).resolve()
    template = base / "slot_template"
    if not template.is_dir():
        return TargetApplyResult(
            slot_id=plan.slot_id,
            path=plan.path,
            applied=False,
            risk="HIGH",
            reason=f"bootstrap_template_missing:{template}",
        )

    target = Path(plan.path).resolve()
    actions: list[str] = []
    if target.exists():
        if not quarantine_existing:
            return TargetApplyResult(
                slot_id=plan.slot_id,
                path=str(target),
                applied=False,
                risk="MEDIUM",
                reason="target_exists_requires_quarantine_existing",
            )
        quarantine_root = _repo_path(
            "ops",
            "warm_slot_bootstrap_quarantine",
            f"{time.strftime('%Y%m%d_%H%M%S')}_target_rebuild",
        )
        quarantine_root.mkdir(parents=True, exist_ok=True)
        destination = quarantine_root / plan.slot_id
        if destination.exists():
            destination = quarantine_root / f"{plan.slot_id}_{int(time.time())}"
        shutil.move(str(target), str(destination))
        actions.append(f"quarantine_existing:{destination}")

    shutil.copytree(template, target)
    actions.append(f"copy_bootstrap_template:{template} -> {target}")
    manifest = {
        "slot_id": plan.slot_id,
        "broker": broker,
        "server": server,
        "source_bootstrap": str(base),
        "state": "SEEDED",
        "ipc_ready": False,
        "last_ipc_healthcheck_result": "NOT_RUN",
        "resident_worker_required": True,
        "requires_ipc_ready_before_start": True,
        "contains_plaintext_secret": False,
        "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    manifest_path = target / "slot_manifest.json"
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    actions.append("write_manifest:slot_manifest.json")
    return TargetApplyResult(
        slot_id=plan.slot_id,
        path=str(target),
        applied=True,
        actions=actions,
        manifest_path=str(manifest_path),
        reason="applied",
    )


def _write_report(payload: dict[str, Any], report_dir: Path | None = None) -> Path:
    root = Path(report_dir or _reports_root()).resolve()
    root.mkdir(parents=True, exist_ok=True)
    ts = time.strftime("%Y%m%d_%H%M%S")
    path = root / f"warm_slot_bootstrap_report_{ts}.md"
    lines = [
        "# Warm Slot Bootstrap Report",
        "",
        f"- Generated at: {time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())}",
        f"- Broker: {payload.get('broker', '')}",
        f"- Server: {payload.get('server', '')}",
        f"- Source selected: {payload.get('selected_source_slot', '')}",
        f"- Base path: {payload.get('base', {}).get('base_path', '') if isinstance(payload.get('base'), dict) else ''}",
        "",
        "## Source Audits",
        "",
        "| Slot | Candidate | PIDs | accounts.dat | servers.dat | Latest Server | Credential State | Risks |",
        "|---|---:|---:|---:|---:|---|---|---|",
    ]
    for item in payload.get("source_audits", []):
        lines.append(
            "| {slot_id} | {candidate} | {pids} | {accounts} | {servers} | {server} | {cred} | {risks} |".format(
                slot_id=item.get("slot_id", ""),
                candidate="YES" if item.get("warm_pattern_candidate") else "NO",
                pids=",".join(str(pid) for pid in item.get("running_pids", [])),
                accounts=item.get("config_accounts_dat", 0),
                servers=item.get("config_servers_dat", 0),
                server=item.get("latest_authorized_server", ""),
                cred=item.get("credential_state", ""),
                risks=", ".join(item.get("risks", [])),
            )
        )
    lines.extend(["", "## Target Plan", "", "| Slot | Exists | PIDs | State | IPC Ready | Action | Risk | Reason |", "|---|---:|---:|---|---|---|---|---|"])
    for item in payload.get("target_plans", []):
        lines.append(
            "| {slot_id} | {exists} | {pids} | {state} | {ready} | {action} | {risk} | {reason} |".format(
                slot_id=item.get("slot_id", ""),
                exists="YES" if item.get("exists") else "NO",
                pids=",".join(str(pid) for pid in item.get("running_pids", [])),
                state=item.get("manifest_state", ""),
                ready=item.get("manifest_ipc_ready", ""),
                action=item.get("planned_action", ""),
                risk=item.get("risk", ""),
                reason=item.get("reason", ""),
            )
        )
    if payload.get("target_apply_results"):
        lines.extend(["", "## Target Apply", "", "| Slot | Applied | Risk | Reason |", "|---|---:|---|---|"])
        for item in payload.get("target_apply_results", []):
            lines.append(
                "| {slot_id} | {applied} | {risk} | {reason} |".format(
                    slot_id=item.get("slot_id", ""),
                    applied="YES" if item.get("applied") else "NO",
                    risk=item.get("risk", ""),
                    reason=item.get("reason", ""),
                )
            )
    lines.extend(
        [
            "",
            "## Verdict",
            "",
            f"- WARM_PATTERN_SOURCE_FOUND = {'YES' if payload.get('selected_source_slot') else 'NO'}",
            f"- WARM_BOOTSTRAP_BASE_BUILT = {'YES' if payload.get('base', {}).get('built') else 'NO'}",
            f"- SLOT_TARGETS_APPLIED = {'YES' if any(item.get('applied') for item in payload.get('target_apply_results', [])) else 'NO'}",
            "- NEXT_GATE = stop/quarantine degraded targets, clone from bootstrap, then resident-worker certify IPC_READY",
            "",
        ]
    )
    path.write_text("\n".join(lines), encoding="utf-8")
    return path


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Audit warm MT5 slots and build a warm runtime bootstrap package")
    parser.add_argument("--source-slots", default="1-9", help="Source slot list/range, e.g. 1-9 or slot_01,slot_03")
    parser.add_argument("--target-slots", default="", help="Target slot list/range for planning, e.g. 10-15")
    parser.add_argument("--source-slot", default="", help="Explicit source slot. Defaults to best warm candidate.")
    parser.add_argument("--broker", default="DBGMarkets")
    parser.add_argument("--server", default="DBGMarkets-Live")
    parser.add_argument("--account-state-policy", choices=("quarantine", "preserve-source-state"), default="quarantine")
    parser.add_argument("--build-base", action="store_true")
    parser.add_argument("--apply-base", action="store_true", help="Actually write the warm bootstrap package")
    parser.add_argument("--apply-targets", action="store_true", help="Copy bootstrap into target slots when safe")
    parser.add_argument("--quarantine-existing", action="store_true", help="Move existing non-running targets to quarantine before copy")
    parser.add_argument("--base-root", default="")
    parser.add_argument("--base-path", default="", help="Existing warm bootstrap base for target planning/apply")
    parser.add_argument("--pretty", action="store_true")
    return parser.parse_args()


def main() -> int:
    args = _parse_args()
    source_slots = _parse_slot_range(args.source_slots)
    audits = [audit_slot(slot, expected_server=args.server) for slot in source_slots]
    selected = choose_source_slot(audits, explicit_source=args.source_slot)
    base_result: BootstrapBuildResult | None = None
    if args.build_base:
        if selected is None:
            base_result = BootstrapBuildResult(
                built=False,
                dry_run=not args.apply_base,
                source_slot="",
                source_path="",
                base_path="",
                account_state_policy=args.account_state_policy,
                risk="HIGH",
                reason="no_warm_pattern_source_found",
            )
        else:
            base_result = build_warm_bootstrap_base(
                selected,
                broker=args.broker,
                server=args.server,
                account_state_policy=args.account_state_policy,
                base_root=Path(args.base_root).resolve() if args.base_root else None,
                dry_run=not args.apply_base,
            )

    base_path = str(Path(args.base_path).resolve()) if args.base_path else (base_result.base_path if base_result else "")
    target_plans = [
        plan_target_slot(slot, base_path=base_path)
        for slot in _parse_slot_range(args.target_slots)
    ]
    target_apply_results: list[TargetApplyResult] = []
    if args.apply_targets:
        for slot in _parse_slot_range(args.target_slots):
            target_apply_results.append(
                apply_target_slot(
                    slot,
                    base_path=base_path,
                    broker=args.broker,
                    server=args.server,
                    quarantine_existing=bool(args.quarantine_existing),
                )
            )
    payload: dict[str, Any] = {
        "broker": args.broker,
        "server": args.server,
        "source_slots": source_slots,
        "selected_source_slot": selected.slot_id if selected else "",
        "source_audits": [asdict(item) for item in audits],
        "base": asdict(base_result) if base_result else {},
        "target_plans": [asdict(item) for item in target_plans],
        "target_apply_results": [asdict(item) for item in target_apply_results],
    }
    report = _write_report(payload)
    payload["report_path"] = str(report)
    print(json.dumps(payload, ensure_ascii=False, indent=2 if args.pretty else None))
    return 0 if selected is not None and not (base_result and base_result.secret_findings) else 2


if __name__ == "__main__":
    raise SystemExit(main())
