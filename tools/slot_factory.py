from __future__ import annotations

import argparse
import json
import os
import re
import stat
import shutil
import subprocess
import sys
import time
import traceback
from contextlib import contextmanager
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
from typing import Any


ROOT = Path(r"C:\hatang").resolve()
SLOTS_ROOT = ROOT / "engineer" / "slots"
TEMPLATES_ROOT = ROOT / "engineer" / "templates"
BACKUP_ROOT = ROOT / "_backup"
LOG_ROOT = ROOT / "runner" / "logs"
REPORT_ROOT = LOG_ROOT / "slot_factory"
ACTIVE_JOBS_DIR = ROOT / "runner" / "app" / "storage" / "active_jobs"
BOT_RUNTIMES_DIR = ROOT / "runner" / "app" / "storage" / "bot_runtimes"
WARM_GUARD_PAUSE = ROOT / "logs" / "warm_guard.pause"
PYTHON_EXE = ROOT / ".venv" / "Scripts" / "python.exe"
SMOKE_SCRIPT = ROOT / "tools" / "smoke_mt5_ipc_slot.py"
DRYRUN_SCRIPT = ROOT / "tools" / "run_gsalgo_dryrun_slot.py"
DEMO_LOGIN = "463298561"
DEMO_SERVER = "Exness-MT5Trial17"
DEMO_SYMBOL = "XAUUSDm"
DEFAULT_PASSWORD_ENV = "DEMO_MT5_PASSWORD"
PREFERRED_SLOT_ACCOUNTS = {
    "slot_01": {"login": "463298561", "server": "Exness-MT5Trial17"},
    "slot_02": {"login": "415572012", "server": "Exness-MT5Trial14"},
    "slot_03": {"login": "433511326", "server": "Exness-MT5Trial7"},
    "slot_04": {"login": "413715379", "server": "Exness-MT5Trial6"},
    "slot_05": {"login": "463346219", "server": "Exness-MT5Trial17"},
}


class SlotFactoryError(RuntimeError):
    def __init__(self, conclusion: str, message: str, details: dict[str, Any] | None = None):
        super().__init__(message)
        self.conclusion = conclusion
        self.details = details or {}


def _now_stamp() -> str:
    return datetime.now().strftime("%Y%m%d_%H%M%S")


def _iso_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _print_json(payload: dict[str, Any]) -> None:
    print(json.dumps(payload, ensure_ascii=False, indent=2, default=str), flush=True)


def _safe_slot_id(slot_id: str) -> str:
    value = str(slot_id or "").strip()
    if not re.fullmatch(r"slot_\d{2}", value):
        raise SlotFactoryError("REFUSED_UNSAFE_PATH", f"invalid slot id: {slot_id!r}")
    return value


def _slot_dir(slot_id: str) -> Path:
    slot = _safe_slot_id(slot_id)
    path = (SLOTS_ROOT / slot).resolve()
    _assert_inside(path, SLOTS_ROOT)
    return path


def _terminal_path(slot_id: str) -> Path:
    return _slot_dir(slot_id) / "terminal64.exe"


def _template_dir(template_name: str) -> Path:
    if not re.fullmatch(r"[A-Za-z0-9_.-]+", str(template_name or "")):
        raise SlotFactoryError("REFUSED_UNSAFE_PATH", f"invalid template name: {template_name!r}")
    path = (TEMPLATES_ROOT / template_name).resolve()
    _assert_inside(path, TEMPLATES_ROOT)
    return path


def _assert_inside(path: Path, root: Path) -> None:
    path = path.resolve()
    root = root.resolve()
    if path != root and root not in path.parents:
        raise SlotFactoryError("REFUSED_UNSAFE_PATH", f"path outside allowed root: {path}")


def _sha256_file(path: Path) -> str:
    h = sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest().upper()


def _remove_readonly_and_retry(func, path: str, exc_info) -> None:
    try:
        os.chmod(path, stat.S_IWRITE | stat.S_IREAD)
        func(path)
    except Exception:
        raise exc_info[1]


def _rmtree_inside(path: Path, root: Path) -> None:
    resolved = path.resolve()
    _assert_inside(resolved, root)
    if not resolved.exists():
        return
    shutil.rmtree(resolved, onerror=_remove_readonly_and_retry)


def _python_version() -> str:
    return sys.version.split()[0]


def _mt5_pip_version() -> str:
    try:
        import MetaTrader5 as mt5

        return str(getattr(mt5, "__version__", "unknown"))
    except Exception:
        return "unknown"


def _powershell(script: str, timeout: int = 30) -> str:
    completed = subprocess.run(
        ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", script],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        timeout=timeout,
    )
    if completed.returncode != 0:
        raise RuntimeError((completed.stderr or completed.stdout or "").strip())
    return completed.stdout.strip()


def _powershell_json(script: str, timeout: int = 30) -> Any:
    output = _powershell(script, timeout=timeout)
    if not output:
        return None
    return json.loads(output)


def _file_product_version(path: Path) -> str:
    if not path.exists():
        return ""
    script = f"(Get-Item -LiteralPath '{str(path)}').VersionInfo.ProductVersion"
    return _powershell(script)


def _terminal_processes(slot_id: str) -> list[dict[str, Any]]:
    terminal = str(_terminal_path(slot_id))
    script = f"""
$items = @()
$target = '{terminal}'
Get-CimInstance Win32_Process -Filter "Name='terminal64.exe'" | Where-Object {{ $_.ExecutablePath -eq $target }} | ForEach-Object {{
  $owner = ''
  try {{
    $o = Invoke-CimMethod -InputObject $_ -MethodName GetOwner
    $owner = $o.Domain + '\\' + $o.User
  }} catch {{}}
  $items += [pscustomobject]@{{
    process_id = $_.ProcessId
    parent_process_id = $_.ParentProcessId
    session_id = $_.SessionId
    user = $owner
    executable_path = $_.ExecutablePath
    command_line = $_.CommandLine
  }}
}}
$items | ConvertTo-Json -Depth 5
"""
    data = _powershell_json(script)
    if data is None:
        return []
    if isinstance(data, dict):
        return [data]
    return list(data)


def _active_jobs_for_slot(slot_id: str) -> list[dict[str, Any]]:
    jobs: list[dict[str, Any]] = []
    if not ACTIVE_JOBS_DIR.exists():
        return jobs
    for path in ACTIVE_JOBS_DIR.glob("*.json"):
        try:
            data = json.loads(path.read_text(encoding="utf-8", errors="ignore"))
        except Exception:
            continue
        if str(data.get("slot_id") or "") != slot_id:
            continue
        jobs.append(
            {
                "path": str(path),
                "profile_id": data.get("profile_id"),
                "account_id": data.get("account_id"),
                "deployment_id": data.get("deployment_id"),
                "pid": data.get("pid"),
                "runtime_state": data.get("runtime_state"),
                "terminal_path": data.get("terminal_path"),
            }
        )
    return jobs


def _refuse_if_active(slot_id: str) -> None:
    jobs = _active_jobs_for_slot(slot_id)
    if jobs:
        raise SlotFactoryError("REFUSED_ACTIVE_DEPLOYMENT", f"{slot_id} has active job", {"active_jobs": jobs})


def _inspect_slot(slot_id: str, credentials: dict[str, Any] | None = None) -> dict[str, Any]:
    slot_dir = _slot_dir(slot_id)
    terminal = _terminal_path(slot_id)
    processes = _terminal_processes(slot_id)
    registry_path = ROOT / "runner" / "app" / "storage" / "slot_registry" / f"{slot_id}.json"
    registry: dict[str, Any] | None = None
    if registry_path.exists():
        try:
            registry = json.loads(registry_path.read_text(encoding="utf-8", errors="ignore"))
        except Exception as exc:
            registry = {"error": repr(exc)}
    result = {
        "slot_id": slot_id,
        "slot_dir": str(slot_dir),
        "terminal_path": str(terminal),
        "terminal_exists": terminal.exists(),
        "terminal_pid": processes[0].get("process_id") if processes else None,
        "session_id": processes[0].get("session_id") if processes else None,
        "user": processes[0].get("user") if processes else "",
        "processes": processes,
        "mt5_build": _file_product_version(terminal) if terminal.exists() else "",
        "terminal_sha256": _sha256_file(terminal) if terminal.exists() else "",
        "metatrader5_pip_version": _mt5_pip_version(),
        "python_version": _python_version(),
        "active_jobs": _active_jobs_for_slot(slot_id),
        "slot_registry": registry,
    }
    if credentials is not None:
        result.update(
            {
                "selected_login": credentials.get("login"),
                "selected_server": credentials.get("server"),
                "password_present": bool(credentials.get("password")),
            }
        )
    return result


def _backup_slot(slot_id: str, *, label: str = "slot_factory") -> Path:
    slot_dir = _slot_dir(slot_id)
    if not slot_dir.exists():
        raise SlotFactoryError("REFUSED_UNSAFE_PATH", f"slot directory missing: {slot_dir}")
    backup = (BACKUP_ROOT / f"{slot_id}_before_{label}_{_now_stamp()}").resolve()
    _assert_inside(backup, BACKUP_ROOT)
    backup.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(slot_dir, backup)
    if not (backup / "terminal64.exe").exists():
        raise RuntimeError(f"backup verification failed: {backup}")
    return backup


@contextmanager
def _warm_guard_paused(reason: str):
    WARM_GUARD_PAUSE.parent.mkdir(parents=True, exist_ok=True)
    existed = WARM_GUARD_PAUSE.exists()
    if not existed:
        WARM_GUARD_PAUSE.write_text(reason, encoding="utf-8")
    try:
        yield
    finally:
        if not existed and WARM_GUARD_PAUSE.exists():
            WARM_GUARD_PAUSE.unlink()


def _kill_slot_terminal(slot_id: str, *, timeout_sec: float = 20.0) -> list[int]:
    killed: list[int] = []
    for proc in _terminal_processes(slot_id):
        pid = int(proc.get("process_id") or 0)
        executable = str(proc.get("executable_path") or "")
        if not pid or Path(executable).resolve() != _terminal_path(slot_id).resolve():
            continue
        subprocess.run(["taskkill", "/PID", str(pid), "/F"], cwd=str(ROOT), capture_output=True, text=True)
        killed.append(pid)
    deadline = time.time() + timeout_sec
    while time.time() < deadline:
        if not _terminal_processes(slot_id):
            return killed
        time.sleep(0.5)
    raise RuntimeError(f"slot terminal still running after kill: {slot_id}")


def _read_password_from_config(config_path: Path) -> str:
    raw = config_path.read_bytes()
    for encoding in ("utf-16le", "utf-8-sig", "utf-8"):
        text = raw.decode(encoding, errors="ignore")
        match = re.search(r"(?im)^Password=(.+)$", text)
        if match:
            return match.group(1).strip()
    raise RuntimeError(f"password not found: {config_path}")


def _preferred_account(slot_id: str) -> dict[str, str]:
    return dict(PREFERRED_SLOT_ACCOUNTS.get(slot_id, {"login": DEMO_LOGIN, "server": DEMO_SERVER}))


def _slot_config_values(slot_id: str) -> dict[str, str]:
    slot_dir = _slot_dir(slot_id)
    values: dict[str, str] = {}
    for config in (slot_dir / "Config" / "config.ini", slot_dir / "config" / "config.ini"):
        if not config.exists():
            continue
        raw = config.read_bytes()
        for encoding in ("utf-16le", "utf-8-sig", "utf-8"):
            text = raw.decode(encoding, errors="ignore")
            for key in ("Login", "Server", "Password"):
                match = re.search(rf"(?im)^{key}=(.+)$", text)
                if match:
                    values[key.lower()] = match.group(1).strip()
            if values:
                return values
    return values


def _resolve_credentials(
    slot_id: str,
    *,
    login: str | None = None,
    server: str | None = None,
    password: str | None = None,
    password_env: str | None = None,
    require_password: bool = True,
) -> dict[str, Any]:
    preferred = _preferred_account(slot_id)
    selected_login = str(login or preferred["login"]).strip()
    selected_server = str(server or preferred["server"]).strip()
    if not selected_login or not selected_login.isdigit():
        raise SlotFactoryError("REFUSED_UNSAFE_PATH", f"invalid login for {slot_id}: {selected_login!r}")
    if not selected_server:
        raise SlotFactoryError("REFUSED_UNSAFE_PATH", f"invalid server for {slot_id}: {selected_server!r}")

    env_names: list[str] = []
    if password_env:
        env_names.append(password_env)
    env_names.extend([DEFAULT_PASSWORD_ENV, "MT5_DEMO_PASSWORD", "SMOKE_MT5_PASSWORD"])

    resolved_password = ""
    password_source = ""
    for name in dict.fromkeys(env_names):
        value = os.getenv(name)
        if value:
            resolved_password = value
            password_source = f"env:{name}"
            break

    if not resolved_password and password:
        resolved_password = password
        password_source = "cli"

    if not resolved_password and require_password:
        slot_config = _slot_config_values(slot_id)
        if slot_config.get("password"):
            resolved_password = slot_config["password"]
            password_source = "slot_config"

    if require_password and not resolved_password:
        raise SlotFactoryError(
            "FAIL_LOGIN_LOG",
            f"password missing for {slot_id}; pass --password-env {DEFAULT_PASSWORD_ENV} or --password",
            {"selected_login": selected_login, "selected_server": selected_server, "password_present": False},
        )

    return {
        "login": selected_login,
        "server": selected_server,
        "password": resolved_password,
        "password_present": bool(resolved_password),
        "password_source": password_source or "missing",
    }


def _demo_password() -> tuple[str, str]:
    credentials = _resolve_credentials("slot_03", require_password=True)
    return str(credentials["password"]), str(credentials["password_source"])


def _write_demo_config(slot_dir: Path, password: str, *, login: str, server: str) -> Path:
    config_dir = slot_dir / "Config"
    config_dir.mkdir(parents=True, exist_ok=True)
    config_path = config_dir / "config.ini"
    text = f"""[Common]
Login={DEMO_LOGIN}
Password={password}
Server={DEMO_SERVER}
AutoConnect=1
ProxyEnable=0
ProxyType=0
CertInstall=1
CertConfirm=0
NewsEnable=0
SoundEnable=0
NotificationsEnable=0
EnableOpenCL=0

[Charts]
MaxBars=500
ChartHistory=0
ChartData=0
AutoScroll=0
PreloadCharts=0

[Experts]
AllowLiveTrading=1
AllowDllImport=1
AllowConfirms=0
ExpertsEnable=1
Enabled=1
"""
    text = text.replace(f"Login={DEMO_LOGIN}", f"Login={login}", 1).replace(
        f"Server={DEMO_SERVER}", f"Server={server}", 1
    )
    config_path.write_text(text, encoding="utf-8")
    return config_path


def _sanitize_tree(path: Path, *, neutralize_config: bool) -> dict[str, Any]:
    removed: list[str] = []
    for rel in ("logs", "MQL5/Logs", "MQL5/logs", "Tester/cache", "Tester/logs"):
        target = path / rel
        if target.exists():
            _rmtree_inside(target, path)
            removed.append(str(target))
        target.mkdir(parents=True, exist_ok=True)
    for pattern in ("*.log", "*.tmp", "*.pid", "*.lock", "*.bak", "*.old"):
        for item in path.rglob(pattern):
            if item.is_file():
                try:
                    item.unlink()
                    removed.append(str(item))
                except Exception:
                    pass
    if neutralize_config:
        config_dir = path / "Config"
        config_dir.mkdir(parents=True, exist_ok=True)
        (config_dir / "config.ini").write_text(
            """[Common]
Login=0
Password=
Server=
AutoConnect=0
NewsEnable=0
SoundEnable=0
NotificationsEnable=0
EnableOpenCL=0

[Charts]
MaxBars=500
ChartHistory=0
ChartData=0
AutoScroll=0
PreloadCharts=0

[Experts]
AllowLiveTrading=1
AllowDllImport=1
AllowConfirms=0
ExpertsEnable=1
Enabled=1
""",
            encoding="utf-8",
        )
    return {"removed": removed}


def _purge_appdata_hashes_for_slot(slot_id: str) -> dict[str, Any]:
    slot_dir = str(_slot_dir(slot_id).resolve()).lower()
    appdata = os.getenv("APPDATA")
    if not appdata:
        return {"purged": [], "skipped": ["APPDATA unset"]}
    root = Path(appdata) / "MetaQuotes" / "Terminal"
    purged: list[str] = []
    skipped: list[str] = []
    if not root.exists():
        return {"purged": [], "skipped": [f"missing:{root}"]}
    for child in root.iterdir():
        if not child.is_dir():
            continue
        origin = child / "origin.txt"
        if not origin.exists():
            continue
        try:
            value = origin.read_text(encoding="utf-8", errors="ignore").strip().strip("\ufeff").lower()
        except Exception as exc:
            skipped.append(f"{child}:read_error:{exc!r}")
            continue
        if value and slot_dir in value and r"c:\hatang\engineer\slots" in value:
            shutil.rmtree(child, ignore_errors=True)
            purged.append(str(child))
        else:
            skipped.append(f"{child}:origin_not_slot")
    return {"purged": purged, "skipped": skipped}


def _spawn_terminal(slot_id: str, config_path: Path) -> dict[str, Any]:
    terminal = _terminal_path(slot_id)
    subprocess.Popen(
        [str(terminal), "/portable", f"/config:{config_path}", "/nobanner"],
        cwd=str(terminal.parent),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        close_fds=True,
    )
    deadline = time.time() + 20
    while time.time() < deadline:
        procs = _terminal_processes(slot_id)
        if procs:
            return procs[0]
        time.sleep(0.5)
    return {}


def _wait_authorized(slot_id: str, *, login: str, server: str, timeout_sec: int = 90) -> dict[str, Any]:
    logs_dir = _slot_dir(slot_id) / "logs"
    deadline = time.time() + timeout_sec
    last_seen = ""
    while time.time() < deadline:
        for log_path in sorted(logs_dir.glob("*.log")):
            text = _read_text_best_effort(log_path)
            for line in text.splitlines():
                compact = line.replace("\x00", "")
                lower = compact.lower()
                if "authorized" in lower:
                    last_seen = compact
                if login in compact and "authorized on" in lower and server.lower() in lower:
                    return {"ok": True, "line": compact, "log_path": str(log_path)}
        time.sleep(2)
    return {"ok": False, "line": last_seen, "log_path": ""}


def _read_text_best_effort(path: Path) -> str:
    raw = path.read_bytes()
    best = ""
    for encoding in ("utf-8-sig", "utf-16le", "utf-8"):
        text = raw.decode(encoding, errors="ignore")
        if "authorized" in text.lower() or len(text) > len(best):
            best = text
    return best


def _make_golden_template(source_slot: str, template_name: str) -> dict[str, Any]:
    source_slot = _safe_slot_id(source_slot)
    _refuse_if_active(source_slot)
    source_dir = _slot_dir(source_slot)
    template_dir = _template_dir(template_name)
    with _warm_guard_paused(f"slot_factory make-golden {source_slot} {_iso_now()}"):
        _kill_slot_terminal(source_slot)
        backup_path = _backup_slot(source_slot, label="golden_source")
        if template_dir.exists():
            _assert_inside(template_dir, TEMPLATES_ROOT)
            _rmtree_inside(template_dir, TEMPLATES_ROOT)
        shutil.copytree(source_dir, template_dir)
        sanitize = _sanitize_tree(template_dir, neutralize_config=True)
        terminal = template_dir / "terminal64.exe"
        meta = {
            "source_slot": source_slot,
            "mt5_build": _file_product_version(terminal),
            "terminal_sha256": _sha256_file(terminal),
            "created_at": _iso_now(),
            "smoke_source_pass": True,
            "python_version": _python_version(),
            "metatrader5_pip_version": _mt5_pip_version(),
            "backup_path": str(backup_path),
            "sanitize": sanitize,
        }
        (template_dir / "template_meta.json").write_text(json.dumps(meta, indent=2, ensure_ascii=False), encoding="utf-8")
        credentials = _resolve_credentials(source_slot, require_password=True)
        config = _write_demo_config(
            source_dir,
            str(credentials["password"]),
            login=str(credentials["login"]),
            server=str(credentials["server"]),
        )
        proc = _spawn_terminal(source_slot, config)
        auth = _wait_authorized(source_slot, login=str(credentials["login"]), server=str(credentials["server"]))
    result = {"template_dir": str(template_dir), "backup_path": str(backup_path), "metadata": meta, "source_restart": proc, "source_authorized": auth}
    return result


def _rebuild_slot(slot_id: str, template_name: str, credentials: dict[str, Any]) -> dict[str, Any]:
    slot_id = _safe_slot_id(slot_id)
    _refuse_if_active(slot_id)
    slot_dir = _slot_dir(slot_id)
    template_dir = _template_dir(template_name)
    if not template_dir.exists():
        raise SlotFactoryError("REFUSED_UNSAFE_PATH", f"template missing: {template_dir}")
    if not (template_dir / "terminal64.exe").exists():
        raise SlotFactoryError("REFUSED_UNSAFE_PATH", f"template terminal missing: {template_dir}")
    login = str(credentials["login"])
    server = str(credentials["server"])
    password = str(credentials["password"])
    with _warm_guard_paused(f"slot_factory rebuild {slot_id} {_iso_now()}"):
        killed = _kill_slot_terminal(slot_id)
        backup_path = _backup_slot(slot_id, label="slot_factory")
        if slot_dir.exists():
            _assert_inside(slot_dir, SLOTS_ROOT)
            _rmtree_inside(slot_dir, SLOTS_ROOT)
        shutil.copytree(template_dir, slot_dir, ignore=shutil.ignore_patterns("template_meta.json"))
        sanitize = _sanitize_tree(slot_dir, neutralize_config=False)
        appdata_purge = _purge_appdata_hashes_for_slot(slot_id)
        config_path = _write_demo_config(slot_dir, password, login=login, server=server)
        proc = _spawn_terminal(slot_id, config_path)
        auth = _wait_authorized(slot_id, login=login, server=server)
    inspect = _inspect_slot(slot_id)
    return {
        "slot_id": slot_id,
        "template_name": template_name,
        "backup_path": str(backup_path),
        "selected_login": login,
        "selected_server": server,
        "password_present": bool(password),
        "killed_pids": killed,
        "config_path": str(config_path),
        "password_source": credentials.get("password_source"),
        "sanitize": sanitize,
        "appdata_purge": appdata_purge,
        "spawned_process": proc,
        "authorized_log_result": auth,
        "inspect": inspect,
    }


def _read_slot_password(slot_id: str) -> str:
    slot_dir = _slot_dir(slot_id)
    for config in (slot_dir / "Config" / "config.ini", slot_dir / "config" / "config.ini"):
        if config.exists():
            return _read_password_from_config(config)
    raise RuntimeError(f"slot config missing password: {slot_id}")


def _run_smoke_ipc(slot_id: str, loops: int, credentials: dict[str, Any]) -> dict[str, Any]:
    REPORT_ROOT.mkdir(parents=True, exist_ok=True)
    log_path = LOG_ROOT / f"smoke_mt5_ipc_{slot_id}_{loops}loop_{_now_stamp()}.jsonl"
    env = os.environ.copy()
    env["SMOKE_MT5_PASSWORD"] = str(credentials["password"])
    cmd = [
        str(PYTHON_EXE),
        str(SMOKE_SCRIPT),
        "--slot-id",
        slot_id,
        "--terminal-path",
        str(_terminal_path(slot_id)),
        "--loops",
        str(loops),
        "--login",
        str(credentials["login"]),
        "--server",
        str(credentials["server"]),
        "--fail-fast",
    ]
    timeout = max(180, loops * 20)
    with log_path.open("w", encoding="utf-8") as handle:
        completed = subprocess.run(cmd, cwd=str(ROOT), env=env, stdout=handle, stderr=subprocess.STDOUT, text=True, timeout=timeout)
    lines = log_path.read_text(encoding="utf-8", errors="ignore").splitlines()
    summary = _last_json_with_key(lines, "summary")
    results = [_parse_json_line(line).get("result") for line in lines if _parse_json_line(line).get("result")]
    result = {
        "log_path": str(log_path),
        "exit_code": completed.returncode,
        "summary": summary.get("summary") if summary else None,
        "results_observed": len(results),
        "pass": bool(summary and summary.get("summary", {}).get("pass") is True),
        "first_failure": next((item for item in results if not _smoke_item_pass(item)), None),
    }
    return result


def _parse_json_line(line: str) -> dict[str, Any]:
    try:
        value = json.loads(line)
        return value if isinstance(value, dict) else {}
    except Exception:
        return {}


def _last_json_with_key(lines: list[str], key: str) -> dict[str, Any] | None:
    for line in reversed(lines):
        data = _parse_json_line(line)
        if key in data:
            return data
    return None


def _smoke_item_pass(item: dict[str, Any] | None) -> bool:
    if not item:
        return False
    return bool(item.get("initialize_ok") and item.get("login_ok") and item.get("account_login_ok") and item.get("positions_ok"))


def _run_dryrun_bot(slot_id: str, minutes: float, credentials: dict[str, Any]) -> dict[str, Any]:
    _refuse_if_active(slot_id)
    launch_cmd = [
        str(PYTHON_EXE),
        str(DRYRUN_SCRIPT),
        "--slot-id",
        slot_id,
        "--observe-label",
        "slot_factory",
        "--login",
        str(credentials["login"]),
        "--server",
        str(credentials["server"]),
        "--password-env",
        "SLOT_FACTORY_MT5_PASSWORD",
    ]
    env = os.environ.copy()
    env["BOT_RUNTIME_DRY_RUN"] = "true"
    env["ALLOW_ORDER_SEND"] = "false"
    env["SLOT_FACTORY_MT5_PASSWORD"] = str(credentials["password"])
    launch = subprocess.run(launch_cmd, cwd=str(ROOT), env=env, capture_output=True, text=True, timeout=60)
    launch_lines = (launch.stdout or "").splitlines()
    launch_info = _last_plain_json_object(launch_lines) or {}
    if launch.returncode != 0 or not launch_info.get("worker_pid"):
        return {"pass": False, "phase": "launch", "exit_code": launch.returncode, "stdout": launch.stdout, "stderr": launch.stderr}

    config_path = Path(str(launch_info.get("gsalgo_config_path") or ""))
    runtime_dir = config_path.parents[1] if config_path.exists() else BOT_RUNTIMES_DIR / str(launch_info["deployment_id"]).replace("-", "_")
    bot_log = runtime_dir / "logs" / "bot.jsonl"
    observe_seconds = max(1, int(float(minutes) * 60))
    deadline = time.time() + observe_seconds
    first_preflight: dict[str, Any] | None = None
    last_alive: dict[str, Any] | None = None
    alive_count = 0
    errors: list[dict[str, Any]] = []
    while time.time() < deadline:
        parsed = _read_bot_log(bot_log)
        first_preflight = first_preflight or next((row for row in parsed if row.get("message") == "mt5_runtime_preflight_ok"), None)
        alive = [row for row in parsed if row.get("message") == "strategy_loop_alive"]
        if alive:
            alive_count = len(alive)
            last_alive = alive[-1]
        errors = [row for row in parsed if row.get("message") == "bot_loop_error"]
        if first_preflight and alive_count >= 1:
            # Continue observing for the requested soak window.
            pass
        time.sleep(5)

    parsed = _read_bot_log(bot_log)
    first_preflight = first_preflight or next((row for row in parsed if row.get("message") == "mt5_runtime_preflight_ok"), None)
    alive = [row for row in parsed if row.get("message") == "strategy_loop_alive"]
    alive_count = len(alive)
    last_alive = alive[-1] if alive else last_alive
    order_send_logs = [row for row in parsed if row.get("message") in {"mt5_order_send", "mt5_close_order_send"}]
    would_order_send_logs = [row for row in parsed if row.get("message") in {"would_order_send", "would_close_order_send"}]
    order_send_calls = int(getattr(_Obj(last_alive or {}), "order_send_calls", 0) or 0)
    preflight_ok = bool(
        first_preflight
        and first_preflight.get("login") == int(credentials["login"])
        and first_preflight.get("symbol_info_tick_ok") is True
        and first_preflight.get("positions_get_ok") is True
        and str(first_preflight.get("terminal_path") or "").lower() == str(_terminal_path(slot_id)).lower()
    )
    no_order = order_send_calls == 0 and not order_send_logs
    passed = bool(preflight_ok and alive_count >= 1 and no_order and not errors)
    _stop_dryrun_process_tree(launch_info)
    return {
        "pass": passed,
        "launch": launch_info,
        "bot_log": str(bot_log),
        "preflight": first_preflight,
        "strategy_loop_count": alive_count,
        "last_strategy_loop_alive": last_alive,
        "order_send_calls": order_send_calls,
        "mt5_order_send_logs": len(order_send_logs),
        "would_order_send_logs": len(would_order_send_logs),
        "bot_loop_errors": len(errors),
        "observed_seconds": observe_seconds,
    }


class _Obj:
    def __init__(self, values: dict[str, Any]):
        self.__dict__.update(values)


def _last_plain_json_object(lines: list[str]) -> dict[str, Any] | None:
    for line in reversed(lines):
        try:
            value = json.loads(line)
        except Exception:
            continue
        if isinstance(value, dict) and "slot_id" in value and "deployment_id" in value:
            return value
    return None


def _read_bot_log(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    rows: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8", errors="ignore").splitlines():
        row = _parse_json_line(line)
        if row:
            rows.append(row)
    return rows


def _stop_dryrun_process_tree(launch_info: dict[str, Any]) -> None:
    pid = int(launch_info.get("worker_pid") or 0)
    if pid:
        proc_info = _powershell_json(
            f"Get-CimInstance Win32_Process -Filter \"ProcessId={pid}\" | Select-Object ProcessId,ExecutablePath | ConvertTo-Json -Depth 3"
        )
        executable = str((proc_info or {}).get("ExecutablePath") or "")
        if executable and Path(executable).resolve().is_relative_to(ROOT):
            subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], cwd=str(ROOT), capture_output=True, text=True)
    active_job = Path(str(launch_info.get("active_job_path") or ""))
    if active_job.exists():
        resolved = active_job.resolve()
        _assert_inside(resolved, ACTIVE_JOBS_DIR)
        resolved.unlink()


def _write_repair_report(slot_id: str, stamp: str, report: dict[str, Any]) -> Path:
    REPORT_ROOT.mkdir(parents=True, exist_ok=True)
    path = REPORT_ROOT / f"{slot_id}_repair_{stamp}.json"
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    return path


def _repair(
    slot_id: str,
    template_name: str,
    smoke_loops: int,
    dryrun_minutes: float,
    credentials: dict[str, Any],
) -> dict[str, Any]:
    stamp = _now_stamp()
    report: dict[str, Any] = {
        "slot_id": slot_id,
        "template_name": template_name,
        "selected_login": credentials.get("login"),
        "selected_server": credentials.get("server"),
        "password_present": bool(credentials.get("password")),
        "created_at": _iso_now(),
        "terminal_path": str(_terminal_path(slot_id)),
        "conclusion": "",
        "next_action": "",
    }
    try:
        rebuild = _rebuild_slot(slot_id, template_name, credentials)
        report.update(
            {
                "backup_path": rebuild.get("backup_path"),
                "selected_login": rebuild.get("selected_login"),
                "selected_server": rebuild.get("selected_server"),
                "password_present": rebuild.get("password_present"),
                "authorized_log_result": rebuild.get("authorized_log_result"),
                "terminal_pid": rebuild.get("inspect", {}).get("terminal_pid"),
                "session_id": rebuild.get("inspect", {}).get("session_id"),
                "user": rebuild.get("inspect", {}).get("user"),
                "mt5_build": rebuild.get("inspect", {}).get("mt5_build"),
                "terminal_sha256": rebuild.get("inspect", {}).get("terminal_sha256"),
                "metatrader5_pip_version": rebuild.get("inspect", {}).get("metatrader5_pip_version"),
                "python_version": rebuild.get("inspect", {}).get("python_version"),
                "appdata_purge": rebuild.get("appdata_purge"),
            }
        )
        if not rebuild.get("authorized_log_result", {}).get("ok"):
            report["conclusion"] = "FAIL_LOGIN_LOG"
            report["next_action"] = "Inspect MT5 terminal log before smoke IPC."
            return report

        smoke = _run_smoke_ipc(slot_id, smoke_loops, credentials)
        summary = smoke.get("summary") or {}
        report.update(
            {
                "smoke_ipc_result": smoke,
                "smoke_loop_count": summary.get("loops"),
                "smoke_p50_ms": summary.get("p50_overall_elapsed_ms"),
                "smoke_p95_ms": summary.get("p95_overall_elapsed_ms"),
                "smoke_max_ms": summary.get("max_overall_elapsed_ms"),
            }
        )
        if not smoke.get("pass"):
            report["conclusion"] = "FAIL_IPC"
            report["next_action"] = "Do not continue rollout; debug IPC on this slot/template."
            return report

        dryrun = _run_dryrun_bot(slot_id, dryrun_minutes, credentials)
        report.update(
            {
                "dryrun_result": dryrun,
                "dryrun_minutes": dryrun_minutes,
                "strategy_loop_count": dryrun.get("strategy_loop_count"),
                "order_send_calls": dryrun.get("order_send_calls"),
            }
        )
        if not dryrun.get("pass"):
            report["conclusion"] = "FAIL_BOT_DRY_RUN"
            report["next_action"] = "Fix dry-run phase before next slot."
            return report

        report["conclusion"] = "SLOT_PASS"
        report["next_action"] = "Slot is ready; proceed only when explicitly instructed."
        return report
    except SlotFactoryError as exc:
        report["conclusion"] = exc.conclusion
        report["next_action"] = str(exc)
        report["error_details"] = exc.details
        return report
    except Exception as exc:
        report["conclusion"] = "FAIL_IPC"
        report["next_action"] = f"Unhandled slot_factory error: {exc!r}"
        report["failed_phase"] = "repair_pipeline"
        report["error_details"] = {"traceback": traceback.format_exc()}
        return report
    finally:
        path = _write_repair_report(slot_id, stamp, report)
        report["report_path"] = str(path)
        path.write_text(json.dumps(report, ensure_ascii=False, indent=2, default=str), encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(description="MT5 slot rebuild/repair/test factory")
    sub = parser.add_subparsers(dest="command", required=True)

    def add_account_args(p: argparse.ArgumentParser) -> None:
        p.add_argument("--login")
        p.add_argument("--server")
        p.add_argument("--password")
        p.add_argument("--password-env", default=DEFAULT_PASSWORD_ENV)

    p = sub.add_parser("inspect")
    p.add_argument("--slot", required=True)
    add_account_args(p)

    p = sub.add_parser("backup")
    p.add_argument("--slot", required=True)

    p = sub.add_parser("make-golden")
    p.add_argument("--source-slot", default="slot_03")
    p.add_argument("--template", default="exness_ipc_golden_5833")

    p = sub.add_parser("rebuild")
    p.add_argument("--slot", required=True)
    p.add_argument("--template", required=True)
    add_account_args(p)

    p = sub.add_parser("smoke-ipc")
    p.add_argument("--slot", required=True)
    p.add_argument("--loops", type=int, default=20)
    add_account_args(p)

    p = sub.add_parser("dryrun-bot")
    p.add_argument("--slot", required=True)
    p.add_argument("--minutes", type=float, default=15)
    add_account_args(p)

    p = sub.add_parser("repair")
    p.add_argument("--slot", required=True)
    p.add_argument("--template", required=True)
    p.add_argument("--smoke-loops", type=int, default=20)
    p.add_argument("--dryrun-minutes", type=float, default=15)
    add_account_args(p)

    args = parser.parse_args()
    try:
        if args.command == "inspect":
            slot_id = _safe_slot_id(args.slot)
            credentials = _resolve_credentials(
                slot_id,
                login=args.login,
                server=args.server,
                password=args.password,
                password_env=args.password_env,
                require_password=False,
            )
            _print_json(_inspect_slot(slot_id, credentials))
            return 0
        if args.command == "backup":
            slot_id = _safe_slot_id(args.slot)
            _refuse_if_active(slot_id)
            path = _backup_slot(slot_id)
            _print_json({"slot_id": slot_id, "backup_path": str(path)})
            return 0
        if args.command == "make-golden":
            _print_json(_make_golden_template(args.source_slot, args.template))
            return 0
        if args.command == "rebuild":
            slot_id = _safe_slot_id(args.slot)
            credentials = _resolve_credentials(
                slot_id,
                login=args.login,
                server=args.server,
                password=args.password,
                password_env=args.password_env,
                require_password=True,
            )
            _print_json(_rebuild_slot(slot_id, args.template, credentials))
            return 0
        if args.command == "smoke-ipc":
            slot_id = _safe_slot_id(args.slot)
            credentials = _resolve_credentials(
                slot_id,
                login=args.login,
                server=args.server,
                password=args.password,
                password_env=args.password_env,
                require_password=True,
            )
            result = _run_smoke_ipc(slot_id, args.loops, credentials)
            _print_json(result)
            return 0 if result.get("pass") else 3
        if args.command == "dryrun-bot":
            slot_id = _safe_slot_id(args.slot)
            credentials = _resolve_credentials(
                slot_id,
                login=args.login,
                server=args.server,
                password=args.password,
                password_env=args.password_env,
                require_password=True,
            )
            result = _run_dryrun_bot(slot_id, args.minutes, credentials)
            _print_json(result)
            return 0 if result.get("pass") else 4
        if args.command == "repair":
            slot_id = _safe_slot_id(args.slot)
            credentials = _resolve_credentials(
                slot_id,
                login=args.login,
                server=args.server,
                password=args.password,
                password_env=args.password_env,
                require_password=True,
            )
            report = _repair(slot_id, args.template, args.smoke_loops, args.dryrun_minutes, credentials)
            _print_json(report)
            return 0 if report.get("conclusion") == "SLOT_PASS" else 5
    except SlotFactoryError as exc:
        _print_json({"conclusion": exc.conclusion, "error": str(exc), "details": exc.details})
        return 2
    except Exception as exc:
        _print_json({"conclusion": "FAIL_IPC", "error": repr(exc)})
        return 1
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
