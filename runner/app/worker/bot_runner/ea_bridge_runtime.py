from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

try:
    from shared.config import RunnerEnv, load_env
    from shared.event_contract import normalize_slot_id
    from shared.execution_bridge_files import (
        iter_requests_for_worker,
        read_json,
        remove_request_artifact,
        request_id_from_processing_path,
        request_is_expired,
        write_json_atomic,
    )
except Exception:
    from runner.app.shared.config import RunnerEnv, load_env
    from runner.app.shared.event_contract import normalize_slot_id
    from runner.app.shared.execution_bridge_files import (
        iter_requests_for_worker,
        read_json,
        remove_request_artifact,
        request_id_from_processing_path,
        request_is_expired,
        write_json_atomic,
    )

try:
    from .active_job_owner import active_job_pid_matches_current_process
except Exception:
    from runner.app.worker.bot_runner.active_job_owner import active_job_pid_matches_current_process


EA_NAME = "CNTX_EABridge_Lab"
EA_RELATIVE = Path("MQL5") / "Experts" / "CNTX" / f"{EA_NAME}.mq5"
EA_EX5_RELATIVE = Path("MQL5") / "Experts" / "CNTX" / f"{EA_NAME}.ex5"


def _truthy(name: str, default: bool = False) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return bool(default)
    return str(raw).strip().lower() in {"1", "true", "yes", "on"}


def ea_bridge_enabled(cmd_type: str) -> bool:
    normalized = str(cmd_type or "").strip().lower()
    return normalized in {"prepare_account", "start_bot"} and _truthy("RUNNER_EA_BRIDGE_ENABLED", False)


def bridge_id_for_slot(slot_id: str) -> str:
    runner = str(os.getenv("RUNNER_ID") or os.getenv("NODE_ID") or "runner").strip() or "runner"
    return f"{runner}_{normalize_slot_id(slot_id)}"


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[4]


def _source_mq5() -> Path:
    configured = str(os.getenv("RUNNER_EA_BRIDGE_SOURCE_MQ5") or "").strip()
    if configured:
        path = Path(configured).expanduser()
        if not path.is_absolute():
            path = _repo_root() / path
        return path.resolve()
    return (_repo_root() / "labs" / "ea_bridge_minimal" / "mql5" / "Experts" / "CNTX" / f"{EA_NAME}.mq5").resolve()


def _copy_prebuilt_ex5_if_fresh(source_mq5: Path, target_ex5: Path, log) -> bool:
    source_ex5 = source_mq5.with_suffix(".ex5")
    if not source_ex5.is_file():
        return False
    try:
        if source_ex5.stat().st_mtime < source_mq5.stat().st_mtime:
            return False
        target_ex5.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source_ex5, target_ex5)
        log.info("[EA_BRIDGE] copied prebuilt bridge ex5 source=%s target=%s", source_ex5, target_ex5)
        return True
    except Exception as exc:
        log.warning("[EA_BRIDGE] prebuilt bridge ex5 copy skipped source=%s target=%s err=%s", source_ex5, target_ex5, exc)
        return False


def _read_text_auto(path: Path) -> str:
    raw = path.read_bytes()
    for enc in ("utf-16le", "utf-8-sig", "utf-8", "cp1252"):
        try:
            return raw.decode(enc)
        except Exception:
            continue
    return raw.decode("utf-8", errors="ignore")


def _write_utf16(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.{time.monotonic_ns()}.tmp")
    with open(tmp, "w", encoding="utf-16le", newline="") as fp:
        fp.write(text)
    delays = (0.05, 0.1, 0.2, 0.35, 0.5, 0.75, 1.0)
    last_exc: OSError | None = None
    try:
        for attempt in range(len(delays) + 1):
            try:
                if path.exists():
                    try:
                        path.chmod(0o666)
                    except OSError:
                        pass
                os.replace(str(tmp), str(path))
                return
            except OSError as exc:
                last_exc = exc
                if attempt >= len(delays):
                    raise
                time.sleep(delays[attempt])
    finally:
        if tmp.exists() and last_exc is not None:
            try:
                tmp.unlink()
            except OSError:
                pass


def _upsert_startup_config(config_path: Path, *, bridge_id: str, symbol: str, period: str) -> None:
    text = _read_text_auto(config_path) if config_path.is_file() else ""
    text = text.replace("\x00", "")
    text = re.sub(r"(?ims)^\[Start\]\s*.*?(?=^\[|\Z)", "", text).rstrip()
    text = re.sub(r"(?ims)^\[StartUp\]\s*.*?(?=^\[|\Z)", "", text).rstrip()
    start = (
        "\r\n\r\n[Start]\r\n"
        "Experts=1\r\n"
        "Onboarding=0\r\n"
        "Template=0\r\n"
    )
    startup = (
        "\r\n\r\n[StartUp]\r\n"
        f"Expert=CNTX\\{EA_NAME}\r\n"
        f"ExpertParameters={EA_NAME}.set\r\n"
        f"Symbol={symbol}\r\n"
        f"Period={period}\r\n"
    )
    if "[Experts]" not in text:
        text += "\r\n\r\n[Experts]\r\nEnabled=1\r\nExpertsEnable=1\r\nAllowLiveTrading=1\r\nAllowDllImport=0\r\nAllowConfirms=0\r\nAccount=0\r\nProfile=0\r\n"
    else:
        replacements = {
            "Enabled": "1",
            "ExpertsEnable": "1",
            "AllowLiveTrading": "1",
            "AllowDllImport": "0",
            "AllowConfirms": "0",
            "Account": "0",
            "Profile": "0",
        }
        for key, value in replacements.items():
            if re.search(rf"(?im)^{key}\s*=", text):
                text = re.sub(rf"(?im)^{key}\s*=\s*.*$", f"{key}={value}", text)
            else:
                text += f"\r\n{key}={value}"
    _write_utf16(config_path, text + start + startup)


def _upsert_terminal_experts_enabled(terminal_ini: Path) -> None:
    text = _read_text_auto(terminal_ini) if terminal_ini.is_file() else ""
    text = text.replace("\x00", "")
    text = re.sub(r"(?ims)^\[Start\]\s*.*?(?=^\[|\Z)", "", text).rstrip()
    text = re.sub(r"(?ims)^\[Experts\]\s*.*?(?=^\[|\Z)", "", text).rstrip()
    enabled = (
        "\r\n\r\n[Start]\r\n"
        "Experts=1\r\n"
        "Onboarding=0\r\n"
        "Template=0\r\n"
        "\r\n[Experts]\r\n"
        "Enabled=1\r\n"
        "ExpertsEnable=1\r\n"
        "AllowLiveTrading=1\r\n"
        "AllowDllImport=0\r\n"
        "AllowConfirms=0\r\n"
        "Account=0\r\n"
        "Profile=0\r\n"
    )
    _write_utf16(terminal_ini, text + enabled)


def _write_preset(slot_dir: Path, bridge_id: str) -> Path:
    preset_path = slot_dir / "MQL5" / "Presets" / f"{EA_NAME}.set"
    preset_path.parent.mkdir(parents=True, exist_ok=True)
    preset = (
        f"InpBridgeId={bridge_id}\r\n"
        f"InpPollMs={int(float(os.getenv('RUNNER_EA_BRIDGE_POLL_MS', '250') or 250))}\r\n"
        f"InpHeartbeatSec={int(float(os.getenv('RUNNER_EA_BRIDGE_HEARTBEAT_SEC', '1') or 1))}\r\n"
    )
    preset_path.write_text(preset, encoding="ascii")
    return preset_path


def _common_files_root() -> Path | None:
    appdata = os.getenv("APPDATA")
    candidates: list[Path] = []
    if appdata:
        candidates.append(Path(appdata) / "MetaQuotes" / "Terminal" / "Common" / "Files")
    try:
        candidates.append(Path.home() / "AppData" / "Roaming" / "MetaQuotes" / "Terminal" / "Common" / "Files")
    except Exception:
        pass
    for candidate in candidates:
        try:
            return candidate.resolve()
        except Exception:
            return candidate
    return None


def _bridge_roots(slot_dir: str, bridge_id: str) -> list[Path]:
    roots = [Path(slot_dir).resolve() / "MQL5" / "Files" / "CNTXBridge" / bridge_id]
    common_root = _common_files_root()
    if common_root is not None:
        roots.append(common_root / "CNTXBridge" / bridge_id)
    deduped: list[Path] = []
    seen: set[str] = set()
    for root in roots:
        key = str(root).lower()
        if key not in seen:
            seen.add(key)
            deduped.append(root)
    return deduped


def _cleanup_bridge_runtime_artifacts(root: Path, log) -> None:
    for name in ("heartbeat.json", "init_seen.json", "init_ready.json"):
        try:
            (root / name).unlink(missing_ok=True)
        except Exception as exc:
            log.debug("[EA_BRIDGE] runtime artifact cleanup skipped path=%s err=%s", root / name, exc)
    for subdir in ("requests", "responses"):
        path = root / subdir
        if not path.is_dir():
            continue
        for artifact in path.glob("*.json*"):
            try:
                artifact.unlink(missing_ok=True)
            except Exception as exc:
                log.debug("[EA_BRIDGE] runtime artifact cleanup skipped path=%s err=%s", artifact, exc)


def _redact_log_tail(text: str) -> str:
    text = re.sub(r"(?i)(password\s*[:=]\s*)\S+", r"\1***redacted***", text or "")
    text = re.sub(r"'(\d{2})\d{3,}(\d{2})'", r"'\1***\2'", text)
    text = re.sub(r"\b(\d{2})\d{3,}(\d{2})\b", r"\1***\2", text)
    return text[-2000:]


def _latest_log_tail(directory: Path, *, max_chars: int = 2000) -> str:
    try:
        logs = sorted(directory.glob("*.log"), key=lambda path: path.stat().st_mtime, reverse=True)
    except Exception:
        return ""
    for path in logs:
        try:
            raw = path.read_bytes()[-8192:]
            for enc in ("utf-8-sig", "utf-16le", "utf-8", "cp1252"):
                try:
                    return _redact_log_tail(raw.decode(enc))[-max_chars:]
                except Exception:
                    continue
            return _redact_log_tail(raw.decode("utf-8", errors="ignore"))[-max_chars:]
        except Exception:
            continue
    return ""


def _compile_mql_if_needed(slot_dir: Path, mq5: Path, ex5: Path, log) -> None:
    if ex5.is_file() and ex5.stat().st_mtime >= mq5.stat().st_mtime:
        return
    metaeditor = slot_dir / "MetaEditor64.exe"
    if not metaeditor.is_file():
        raise FileNotFoundError(f"MetaEditor64.exe not found: {metaeditor}")
    log_path = slot_dir / "MQL5" / "Logs" / "cntx_ea_bridge_compile.log"
    cmd = [str(metaeditor), f"/compile:{mq5}", f"/log:{log_path}"]
    subprocess.run(cmd, cwd=str(slot_dir), timeout=float(os.getenv("RUNNER_EA_BRIDGE_COMPILE_TIMEOUT_SEC", "90") or 90))
    if not ex5.is_file():
        detail = ""
        try:
            detail = log_path.read_text(encoding="utf-16le", errors="ignore")[-1000:]
        except Exception:
            pass
        raise RuntimeError(f"ea_bridge_compile_failed:{detail}")
    log.info("[EA_BRIDGE] compiled bridge slot_dir=%s ex5=%s", slot_dir, ex5)


def prepare_ea_bridge_slot(
    *,
    slot_dir: str,
    config_path: str,
    slot_id: str,
    log,
    attach_symbol: str = "",
    attach_period: str = "",
) -> dict[str, str]:
    slot = Path(slot_dir).resolve()
    bridge_id = bridge_id_for_slot(slot_id)
    source = _source_mq5()
    if not source.is_file():
        raise FileNotFoundError(f"EA bridge source missing: {source}")
    target = slot / EA_RELATIVE
    target.parent.mkdir(parents=True, exist_ok=True)
    target_ex5 = slot / EA_EX5_RELATIVE
    if _copy_prebuilt_ex5_if_fresh(source, target_ex5, log):
        if target.exists():
            target.unlink()
            log.info("[EA_BRIDGE] removed runtime bridge mq5 source target=%s", target)
    else:
        shutil.copy2(source, target)
        _compile_mql_if_needed(slot, target, target_ex5, log)
    preset = _write_preset(slot, bridge_id)
    load_env(override=True)
    symbol = str(
        os.getenv("EA_BRIDGE_ATTACH_SYMBOL")
        or os.getenv("RUNNER_EA_BRIDGE_ATTACH_SYMBOL")
        or attach_symbol
        or "EURUSD"
    ).strip() or "EURUSD"
    period = str(attach_period or os.getenv("RUNNER_EA_BRIDGE_ATTACH_PERIOD") or "H1").strip() or "H1"
    _upsert_startup_config(Path(config_path).resolve(), bridge_id=bridge_id, symbol=symbol, period=period)
    seen_terminal_ini: set[str] = set()
    for terminal_ini in (slot / "Config" / "terminal.ini", slot / "config" / "terminal.ini"):
        key = str(terminal_ini).lower()
        if key not in seen_terminal_ini:
            seen_terminal_ini.add(key)
            _upsert_terminal_experts_enabled(terminal_ini)
    roots = _bridge_roots(str(slot), bridge_id)
    for root in roots:
        _cleanup_bridge_runtime_artifacts(root, log)
        (root / "requests").mkdir(parents=True, exist_ok=True)
        (root / "responses").mkdir(parents=True, exist_ok=True)
    log.info(
        "[EA_BRIDGE] prepared slot_id=%s bridge_id=%s attach_symbol=%s period=%s source=%s preset=%s preset_exists=%s config=%s roots=%s",
        slot_id,
        bridge_id,
        symbol,
        period,
        source,
        preset,
        preset.is_file(),
        config_path,
        [str(root) for root in roots],
    )
    return {"bridge_id": bridge_id, "root": str(roots[0]), "roots": json.dumps([str(root) for root in roots])}


def _snapshot_from_heartbeat(
    heartbeat: dict[str, Any],
    *,
    slot_id: str,
    account_id: str,
    deployment_id: str = "",
    runtime_owner_token: str = "",
    runtime_generation: object = None,
    terminal_path: str = "",
) -> dict[str, Any]:
    account = dict(heartbeat.get("account") or {})
    positions = heartbeat.get("positions") if isinstance(heartbeat.get("positions"), list) else []
    orders = heartbeat.get("orders") if isinstance(heartbeat.get("orders"), list) else []
    return {
        "slot_id": normalize_slot_id(slot_id),
        "account_id": str(account_id or "").strip(),
        "mode": "ea_file_bridge",
        "updated_at": time.time(),
        "deployment_id": str(deployment_id or ""),
        "runtime_owner_token": str(runtime_owner_token or ""),
        "runtime_generation": runtime_generation or 0,
        "terminal_running": True,
        "bridge_available": True,
        "slot_adapter_ready": True,
        "positions": positions,
        "orders": orders,
        "account_info": account,
        "terminal_info": {
            "path": str(terminal_path or ""),
            "connected": bool(account.get("terminal_connected")),
            "trade_allowed": bool(account.get("terminal_trade_allowed")),
            "mql_trade_allowed": bool(account.get("mql_trade_allowed")),
            "bridge_id": str(heartbeat.get("bridge_id") or ""),
        },
    }


def check_ea_bridge_ready_once(
    *,
    env: RunnerEnv,
    slot_dir: str,
    slot_id: str,
    account_id: str,
    expected_login: int | str,
    expected_server: str,
    deployment_id: str = "",
    runtime_owner_token: str = "",
    runtime_generation: object = None,
    terminal_path: str = "",
    min_mtime: float = 0.0,
    log=None,
) -> tuple[bool, str]:
    bridge_id = bridge_id_for_slot(slot_id)
    heartbeat_paths = [root / "heartbeat.json" for root in _bridge_roots(slot_dir, bridge_id)]
    expected_login_text = str(int(expected_login or 0)) if str(expected_login or "").strip() else ""
    expected_server_text = str(expected_server or "").strip().lower()
    last_reason = "heartbeat_missing"
    for heartbeat_path in heartbeat_paths:
        try:
            if not heartbeat_path.is_file():
                continue
            try:
                heartbeat_mtime = heartbeat_path.stat().st_mtime
            except OSError:
                heartbeat_mtime = 0.0
            if min_mtime > 0 and heartbeat_mtime + 0.001 < min_mtime:
                last_reason = "heartbeat_stale"
                continue
            heartbeat = read_json(heartbeat_path)
            account = dict(heartbeat.get("account") or {})
            current_login = str(int(account.get("login") or 0)) if account.get("login") else ""
            current_server = str(account.get("server") or "").strip().lower()
            if expected_login_text and current_login != expected_login_text:
                last_reason = "account_login_mismatch"
            elif expected_server_text and current_server != expected_server_text:
                last_reason = "account_server_mismatch"
            elif not bool(account.get("terminal_connected")):
                last_reason = "terminal_not_connected"
            elif not bool(account.get("mql_trade_allowed")):
                last_reason = "mql_trade_not_allowed"
            else:
                snapshot = _snapshot_from_heartbeat(
                    heartbeat,
                    slot_id=slot_id,
                    account_id=account_id,
                    deployment_id=deployment_id,
                    runtime_owner_token=runtime_owner_token,
                    runtime_generation=runtime_generation,
                    terminal_path=terminal_path,
                )
                write_json_atomic(env.execution_snapshots_dir() / f"{normalize_slot_id(slot_id)}.json", snapshot)
                if log is not None:
                    log.info(
                        "[EA_BRIDGE] ready slot_id=%s bridge_id=%s login=%s server=%s heartbeat=%s source=heartbeat",
                        slot_id,
                        bridge_id,
                        current_login[:2] + "***" + current_login[-2:] if len(current_login) >= 4 else current_login,
                        account.get("server") or "",
                        heartbeat_path,
                    )
                return True, "ready"
        except Exception as exc:
            last_reason = f"heartbeat_read_failed:{exc}"
    return False, last_reason


def wait_for_ea_bridge_ready(
    *,
    env: RunnerEnv,
    slot_dir: str,
    slot_id: str,
    account_id: str,
    expected_login: int | str,
    expected_server: str,
    deployment_id: str = "",
    runtime_owner_token: str = "",
    runtime_generation: object = None,
    terminal_path: str = "",
    log,
) -> bool:
    bridge_id = bridge_id_for_slot(slot_id)
    heartbeat_paths = [root / "heartbeat.json" for root in _bridge_roots(slot_dir, bridge_id)]
    timeout = max(3.0, float(os.getenv("RUNNER_EA_BRIDGE_READY_TIMEOUT_SEC", "45") or 45))
    deadline = time.monotonic() + timeout
    last_reason = "heartbeat_missing"
    while time.monotonic() < deadline:
        ready, reason = check_ea_bridge_ready_once(
            env=env,
            slot_dir=slot_dir,
            slot_id=slot_id,
            account_id=account_id,
            expected_login=expected_login,
            expected_server=expected_server,
            deployment_id=deployment_id,
            runtime_owner_token=runtime_owner_token,
            runtime_generation=runtime_generation,
            terminal_path=terminal_path,
            log=log,
        )
        if ready:
            return True
        last_reason = reason
        time.sleep(0.25)
    marker_paths = {
        "init_seen": [root / "init_seen.json" for root in _bridge_roots(slot_dir, bridge_id)],
        "init_ready": [root / "init_ready.json" for root in _bridge_roots(slot_dir, bridge_id)],
    }
    init_seen = any(path.is_file() for path in marker_paths["init_seen"])
    init_ready = any(path.is_file() for path in marker_paths["init_ready"])
    terminal_tail = _latest_log_tail(Path(slot_dir) / "logs")
    mql5_tail = _latest_log_tail(Path(slot_dir) / "MQL5" / "Logs")
    terminal_tail_lower = terminal_tail.lower()
    if "symbol synchronization timeout" in terminal_tail_lower:
        last_reason = "attach_symbol_sync_timeout"
    elif "execution canceled" in terminal_tail_lower and "initializing of" in terminal_tail_lower:
        last_reason = "ea_init_execution_canceled"
    elif "loaded successfully" in terminal_tail_lower and not init_seen:
        last_reason = "ea_loaded_but_oninit_not_observed"
    elif init_seen and not init_ready:
        last_reason = "ea_oninit_entered_but_not_ready"
    elif init_ready:
        last_reason = "ea_timer_or_file_write_failed"
    log.error(
        "[EA_BRIDGE] ready_timeout slot_id=%s bridge_id=%s reason=%s heartbeat_paths=%s marker_paths=%s terminal_tail=%s mql5_tail=%s",
        slot_id,
        bridge_id,
        last_reason,
        [str(path) for path in heartbeat_paths],
        {name: [str(path) for path in paths] for name, paths in marker_paths.items()},
        terminal_tail.replace("\r", " ").replace("\n", " || "),
        mql5_tail.replace("\r", " ").replace("\n", " || "),
    )
    return False


class EAFileExecutionBridge:
    def __init__(
        self,
        env: RunnerEnv,
        *,
        slot_id: str,
        account_id: str,
        log,
        slot_dir: str,
        terminal_path: str = "",
        deployment_id: str = "",
        runtime_owner_token: str = "",
        runtime_generation: object = None,
    ) -> None:
        self.env = env
        self.slot_id = normalize_slot_id(slot_id)
        self.account_id = str(account_id or "").strip()
        self.log = log
        self.slot_dir = str(slot_dir)
        self.terminal_path = str(terminal_path or "")
        self.deployment_id = str(deployment_id or "")
        self.runtime_owner_token = str(runtime_owner_token or "")
        self.runtime_generation = runtime_generation or 0
        self.bridge_id = bridge_id_for_slot(self.slot_id)
        self.bridge_roots = _bridge_roots(slot_dir, self.bridge_id)
        self.bridge_root = self._select_bridge_root()
        self.ea_request_dir = self.bridge_root / "requests"
        self.ea_response_dir = self.bridge_root / "responses"
        self.request_dir = self.env.execution_requests_dir(self.slot_id)
        self.response_dir = self.env.execution_responses_dir(self.slot_id)
        self.snapshot_path = self.env.execution_snapshots_dir() / f"{self.slot_id}.json"

    def _owns_active_job(self) -> bool:
        path = self.env.active_jobs_dir().resolve() / f"{self.account_id}.json"
        if not path.exists():
            return False
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception as exc:
            self.log.debug("[EA_BRIDGE] active_job owner check skipped slot_id=%s err=%s", self.slot_id, exc)
            return True
        if normalize_slot_id(str(data.get("slot_id") or "")) != self.slot_id:
            return False
        if str(data.get("account_id") or "").strip() != self.account_id:
            return False
        recorded_token = str(data.get("runtime_owner_token") or "").strip()
        if recorded_token and self.runtime_owner_token and recorded_token != self.runtime_owner_token:
            return False
        recorded_generation = str(data.get("runtime_generation") or "").strip()
        my_generation = str(self.runtime_generation or "").strip()
        if recorded_generation and my_generation and recorded_generation != my_generation:
            return False
        return active_job_pid_matches_current_process(data, my_pid=os.getpid())

    def _select_bridge_root(self) -> Path:
        for root in self.bridge_roots:
            if (root / "heartbeat.json").is_file():
                return root
        return self.bridge_roots[0]

    def _refresh_snapshot_from_heartbeat(self) -> bool:
        heartbeat_path = self.bridge_root / "heartbeat.json"
        if not heartbeat_path.is_file():
            self.bridge_root = self._select_bridge_root()
            self.ea_request_dir = self.bridge_root / "requests"
            self.ea_response_dir = self.bridge_root / "responses"
            heartbeat_path = self.bridge_root / "heartbeat.json"
            if not heartbeat_path.is_file():
                return False
        heartbeat = read_json(heartbeat_path)
        snapshot = _snapshot_from_heartbeat(
            heartbeat,
            slot_id=self.slot_id,
            account_id=self.account_id,
            deployment_id=self.deployment_id,
            runtime_owner_token=self.runtime_owner_token,
            runtime_generation=self.runtime_generation,
            terminal_path=self.terminal_path,
        )
        write_json_atomic(self.snapshot_path, snapshot)
        return True

    def _write_runner_response(self, request: dict[str, Any], response: dict[str, Any]) -> None:
        payload = dict(response or {})
        payload.setdefault("request_id", request.get("request_id"))
        payload.setdefault("slot_id", self.slot_id)
        payload.setdefault("account_id", self.account_id)
        payload.setdefault("created_at", time.time())
        write_json_atomic(self.response_dir / f"{payload.get('request_id')}.json", payload)

    def _forward_to_ea(self, request: dict[str, Any]) -> dict[str, Any]:
        request_id = str(request.get("request_id") or "").strip()
        if not request_id:
            request_id = f"ea_{int(time.time() * 1000)}"
            request["request_id"] = request_id
        ea_request = self.ea_request_dir / f"{request_id}.json"
        ea_response = self.ea_response_dir / f"{request_id}.json"
        write_json_atomic(ea_request, request)
        timeout = max(1.0, float(os.getenv("RUNNER_EA_BRIDGE_REQUEST_TIMEOUT_SEC", "15") or 15))
        deadline = time.monotonic() + timeout
        read_deadline = time.time() + timeout
        while time.monotonic() < deadline:
            if ea_response.is_file():
                response = read_json(ea_response, deadline=read_deadline, poll_sec=0.05)
                try:
                    ea_response.unlink(missing_ok=True)
                except Exception:
                    pass
                return response
            time.sleep(0.05)
        return {
            "request_id": request_id,
            "accepted": False,
            "reason": "ea_bridge_response_timeout",
            "command_type": request.get("command_type"),
            "payload": {},
            "created_at": time.time(),
        }

    def process_once(self) -> int:
        processed = 0
        for processing_path in iter_requests_for_worker(self.request_dir):
            processed += 1
            try:
                request = read_json(processing_path)
                if request_is_expired(request):
                    response = {
                        "request_id": request.get("request_id") or request_id_from_processing_path(processing_path),
                        "slot_id": self.slot_id,
                        "account_id": self.account_id,
                        "accepted": False,
                        "reason": "bridge_request_expired",
                        "payload": {},
                        "created_at": time.time(),
                    }
                else:
                    response = self._forward_to_ea(request)
                self._write_runner_response(request, response)
                self._refresh_snapshot_from_heartbeat()
            except Exception as exc:
                fallback = {"request_id": request_id_from_processing_path(processing_path)}
                self._write_runner_response(fallback, {"accepted": False, "reason": str(exc), "payload": {}})
                self.log.exception("[EA_BRIDGE] request failed slot_id=%s file=%s err=%s", self.slot_id, processing_path.name, exc)
            finally:
                remove_request_artifact(processing_path)
        return processed

    def run(self, stop_event: threading.Event) -> None:
        self.log.info("[EA_BRIDGE] file bridge start slot_id=%s account_id=%s bridge_id=%s", self.slot_id, self.account_id, self.bridge_id)
        last_snapshot_at = 0.0
        snapshot_interval = max(2.0, float(os.getenv("RUNNER_EA_BRIDGE_SNAPSHOT_SEC", "5") or 5))
        while not stop_event.is_set():
            if not self._owns_active_job():
                self.log.warning(
                    "[EA_BRIDGE] owner_lost stopping bridge slot_id=%s account_id=%s pid=%s",
                    self.slot_id,
                    self.account_id,
                    os.getpid(),
                )
                stop_event.set()
                break
            processed = self.process_once()
            now = time.time()
            if processed > 0 or now - last_snapshot_at >= snapshot_interval:
                try:
                    if self._refresh_snapshot_from_heartbeat():
                        last_snapshot_at = now
                except Exception as exc:
                    self.log.debug("[EA_BRIDGE] snapshot refresh failed slot_id=%s err=%s", self.slot_id, exc)
            if processed <= 0:
                stop_event.wait(0.1)
        self.log.info("[EA_BRIDGE] file bridge stop slot_id=%s account_id=%s bridge_id=%s", self.slot_id, self.account_id, self.bridge_id)


def start_ea_file_execution_bridge(
    env: RunnerEnv,
    *,
    slot_id: str,
    account_id: str,
    log,
    stop_event: threading.Event,
    slot_dir: str,
    terminal_path: str = "",
    deployment_id: str = "",
    runtime_owner_token: str = "",
    runtime_generation: object = None,
) -> tuple[EAFileExecutionBridge, threading.Thread]:
    bridge = EAFileExecutionBridge(
        env,
        slot_id=slot_id,
        account_id=account_id,
        log=log,
        slot_dir=slot_dir,
        terminal_path=terminal_path,
        deployment_id=deployment_id,
        runtime_owner_token=runtime_owner_token,
        runtime_generation=runtime_generation,
    )
    try:
        bridge._refresh_snapshot_from_heartbeat()
    except Exception as exc:
        log.debug("[EA_BRIDGE] initial snapshot skipped slot_id=%s err=%s", slot_id, exc)
    thread = threading.Thread(
        target=bridge.run,
        args=(stop_event,),
        name=f"ea_file_bridge_{normalize_slot_id(slot_id)}",
        daemon=True,
    )
    thread.start()
    return bridge, thread
