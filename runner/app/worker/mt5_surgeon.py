from __future__ import annotations

import logging
import hashlib
import os
import re
import shutil
import stat
import subprocess
import time
from pathlib import Path

try:
    import psutil
except ImportError:
    psutil = None

log = logging.getLogger("Surgeon")


import threading
from typing import Callable


_TEMPLATE_BINARY_SKIP_OVERWRITE = {
    "terminal64.exe",
    "metaeditor64.exe",
    "metatester64.exe",
    "terminal.ico",
}
_TEMPLATE_COPY_EXCLUDE_NAMES = frozenset({"accounts.dat", "terminal.lic"})
_TEMPLATE_RUNTIME_RESET_DIRS = ("config", "Config", "MQL5", "Profiles", "Sounds")

_STALE_SLOT_RUNTIME_SUFFIXES = frozenset({".tmp", ".lock", ".lck", ".pid", ".ipc", ".bak"})
_STALE_SLOT_RUNTIME_NAMES = frozenset({"origin.dat", "origin.txt", "news.dat"})
_VOLATILE_MT5_CONFIG_NAMES = frozenset({"accounts.dat", "agents.dat", "settings.ini", "dnsperf.dat", "hotkeys.ini"})
_VOLATILE_MT5_RUNTIME_DIRS = (
    Path("bases"),
    Path("Tester"),
)


def _chart_max_bars() -> int:
    try:
        return max(100, int(os.getenv("MT5_CHART_MAX_BARS", "1000") or 1000))
    except (TypeError, ValueError):
        return 1000


def _warm_chart_max_bars() -> int:
    default_val = min(_chart_max_bars(), 500)
    try:
        return max(100, int(os.getenv("MT5_WARM_CHART_MAX_BARS", str(default_val)) or default_val))
    except (TypeError, ValueError):
        return default_val


def _observation_ui_enabled(*, warm_mode: bool) -> bool:
    env_name = "MT5_WARM_OBSERVATION_UI_ENABLED" if warm_mode else "MT5_ACTIVE_OBSERVATION_UI_ENABLED"
    default = False if warm_mode else True
    return _env_flag(env_name, default)


def _chart_history_enabled(*, warm_mode: bool) -> bool:
    return _observation_ui_enabled(warm_mode=warm_mode)


def _chart_data_enabled(*, warm_mode: bool) -> bool:
    return _observation_ui_enabled(warm_mode=warm_mode)


def _market_watch_visible(*, warm_mode: bool) -> bool:
    return _observation_ui_enabled(warm_mode=warm_mode)


def _startup_window_size(*, warm_mode: bool) -> tuple[int, int]:
    observe = _observation_ui_enabled(warm_mode=warm_mode)
    if warm_mode:
        return (800, 520) if observe else (480, 320)
    return (960, 640) if observe else (480, 320)


def _prepare_files_runtime_log(
    runtime_log: logging.Logger | None,
    phase: str,
    profile_id: str,
    slot_id: str,
    *,
    step: str = "",
    result: str = "ok",
    elapsed_ms: int | None = None,
    reason: str = "",
) -> None:
    if runtime_log is None:
        return
    parts = [
        "[RUNTIME]",
        f"phase={phase}",
        f"result={result}",
        f"profile_id={profile_id or '-'}",
        f"slot_id={slot_id or '-'}",
        f"pid={os.getpid()}",
    ]
    if step:
        parts.append(f"step={step}")
    if elapsed_ms is not None:
        parts.append(f"elapsed_ms={elapsed_ms}")
    if reason:
        parts.append(f"reason={reason}")
    runtime_log.info(" ".join(parts))


def _prepare_files_timed_block(
    runtime_log: logging.Logger | None,
    profile_id: str,
    slot_id: str,
    begin_phase: str,
    end_phase: str,
    timeout_sec: float,
    fn: Callable[[], None],
    *,
    step: str = "",
) -> None:
    t0 = time.monotonic()
    _prepare_files_runtime_log(runtime_log, begin_phase, profile_id, slot_id, step=step)
    if timeout_sec <= 0:
        try:
            fn()
        except BaseException as e:
            _prepare_files_runtime_log(
                runtime_log,
                end_phase,
                profile_id,
                slot_id,
                step=step,
                result="fail",
                elapsed_ms=int((time.monotonic() - t0) * 1000),
                reason="%s:%s" % (type(e).__name__, e),
            )
            raise
        _prepare_files_runtime_log(
            runtime_log,
            end_phase,
            profile_id,
            slot_id,
            step=step,
            elapsed_ms=int((time.monotonic() - t0) * 1000),
        )
        return

    err: list[BaseException | None] = [None]

    def _run() -> None:
        try:
            fn()
        except BaseException as e:
            err[0] = e

    th = threading.Thread(target=_run, daemon=True)
    th.start()
    th.join(timeout=timeout_sec)
    elapsed = int((time.monotonic() - t0) * 1000)
    if th.is_alive():
        _prepare_files_runtime_log(
            runtime_log,
            end_phase,
            profile_id,
            slot_id,
            step=step,
            result="fail",
            elapsed_ms=elapsed,
            reason="timeout",
        )
        raise TimeoutError("%s exceeded %.1fs" % (begin_phase, timeout_sec))
    if err[0] is not None:
        _prepare_files_runtime_log(
            runtime_log,
            end_phase,
            profile_id,
            slot_id,
            step=step,
            result="fail",
            elapsed_ms=elapsed,
            reason=type(err[0]).__name__,
        )
        raise err[0]
    _prepare_files_runtime_log(
        runtime_log, end_phase, profile_id, slot_id, step=step, elapsed_ms=elapsed
    )


def _slot_dir(terminal_path: str) -> Path:
    return Path(terminal_path).resolve().parent if terminal_path else Path()


def _slot_environment_id(slot_dir: str | Path) -> str:
    """Return a stable per-slot MT5 Environment id.

    MT5 portable clones must not share the template Environment value. Reusing
    it across slots can make the terminal IPC pipe ambiguous and block
    MetaTrader5.initialize() before login.
    """
    try:
        normalized = str(Path(slot_dir).resolve()).lower().replace("\\", "/")
    except Exception:
        normalized = str(slot_dir or "").lower().replace("\\", "/")
    seed = f"spider-windows-mt5-slot:{normalized}".encode("utf-8", errors="ignore")
    return hashlib.sha384(seed).hexdigest().upper()


def _config_dir(terminal_path: str) -> Path:
    return _slot_dir(terminal_path) / "config"


def kill_terminal_in_slot(terminal_path: str) -> None:
    from runner.app.shared.terminal_process import kill_exact_terminal_path

    kill_exact_terminal_path(terminal_path)


def _path_is_within(root: Path, target: Path) -> bool:
    try:
        target.relative_to(root)
        return True
    except Exception:
        return False


_SLOT_RELATED_PROCESS_NAMES = {"terminal64.exe", "metaeditor64.exe", "msedgewebview2.exe"}


def _process_belongs_to_slot(proc, root: Path) -> bool:
    try:
        exe = str(proc.info.get("exe") or "").strip()
        if exe and _path_is_within(root, Path(exe).resolve()):
            return True
    except Exception:
        pass

    try:
        name = str(proc.info.get("name") or "").strip().lower()
        if name not in _SLOT_RELATED_PROCESS_NAMES:
            return False
        cmdline = " ".join(str(part) for part in (proc.info.get("cmdline") or []))
        return str(root).lower() in cmdline.lower()
    except Exception:
        return False


def kill_slot_processes(slot_dir: str | Path) -> list[int]:
    root = Path(slot_dir).resolve() if slot_dir else Path()
    if not root.is_dir() or not psutil:
        return []

    killed: list[int] = []
    for proc in psutil.process_iter(attrs=["pid", "exe", "name", "cmdline"]):
        try:
            if not _process_belongs_to_slot(proc, root):
                continue
            proc.terminate()
            try:
                proc.wait(timeout=3)
            except psutil.TimeoutExpired:
                proc.kill()
            killed.append(int(proc.info.get("pid") or 0))
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            pid = int(proc.info.get("pid") or 0)
            if pid <= 0:
                continue
            try:
                subprocess.run(
                    ["taskkill", "/F", "/T", "/PID", str(pid)],
                    capture_output=True,
                    timeout=3,
                )
                killed.append(pid)
            except Exception:
                continue
        except Exception:
            continue
    return [pid for pid in killed if pid > 0]


def _slot_process_ids(slot_dir: str | Path) -> list[int]:
    root = Path(slot_dir).resolve() if slot_dir else Path()
    if not root.is_dir() or not psutil:
        return []

    pids: list[int] = []
    for proc in psutil.process_iter(attrs=["pid", "exe", "name", "cmdline"]):
        try:
            if not _process_belongs_to_slot(proc, root):
                continue
            pid = int(proc.info.get("pid") or 0)
            if pid > 0:
                pids.append(pid)
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
        except Exception:
            continue
    return pids


def wait_for_slot_processes_stopped(slot_dir: str | Path, *, timeout_sec: float = 6.0, poll_sec: float = 0.2) -> bool:
    root = Path(slot_dir).resolve() if slot_dir else Path()
    if not root.is_dir():
        return True
    if not psutil:
        time.sleep(max(0.0, min(timeout_sec, 1.0)))
        return True

    deadline = time.monotonic() + max(0.5, float(timeout_sec))
    while time.monotonic() < deadline:
        if not _slot_process_ids(root):
            return True
        time.sleep(max(0.05, float(poll_sec)))
    return not _slot_process_ids(root)


def cleanup_stale_mt5_ipc_artifacts(slot_dir: str | Path) -> list[str]:
    root = Path(slot_dir) if slot_dir else Path()
    if not root.is_dir():
        return []

    removed: list[str] = []
    for path in root.rglob("*"):
        try:
            if not path.is_file():
                continue
            lower_name = path.name.lower()
            if lower_name not in _STALE_SLOT_RUNTIME_NAMES and path.suffix.lower() not in _STALE_SLOT_RUNTIME_SUFFIXES:
                continue
            path.unlink()
            removed.append(str(path))
        except OSError as exc:
            log.debug("Could not remove stale MT5 artifact %s: %s", path, exc)
        except Exception:
            continue
    return removed


def _clear_directory_contents(root: Path) -> list[str]:
    if not root.is_dir():
        return []

    removed: list[str] = []
    for item in list(root.iterdir()):
        try:
            _clear_readonly_path(item)
            if item.is_dir():
                shutil.rmtree(item, ignore_errors=True)
            else:
                item.unlink()
            removed.append(str(item))
        except OSError as exc:
            log.debug("Could not remove runtime state %s: %s", item, exc)
        except Exception:
            continue
    return removed


def cleanup_mt5_runtime_state(slot_dir: str | Path) -> list[str]:
    root = Path(slot_dir) if slot_dir else Path()
    if not root.is_dir():
        return []

    removed: list[str] = []
    _clear_slot_terminal_ini_readonly(root)

    for name in ("config", "Config"):
        cfg_dir = root / name
        if not cfg_dir.is_dir():
            continue
        for file_name in _VOLATILE_MT5_CONFIG_NAMES:
            path = cfg_dir / file_name
            try:
                if not path.exists():
                    continue
                _clear_readonly_path(path)
                if path.is_dir():
                    shutil.rmtree(path, ignore_errors=True)
                else:
                    path.unlink()
                removed.append(str(path))
            except OSError as exc:
                log.debug("Could not remove MT5 config cache %s: %s", path, exc)
            except Exception:
                continue

    for relative in _VOLATILE_MT5_RUNTIME_DIRS:
        removed.extend(_clear_directory_contents(root / relative))

    return removed


def _configured_slot_roots(slot_dir: Path) -> list[Path]:
    roots: list[Path] = []
    for env_name in ("RUNNER_SLOTS_ROOT", "MT5_INSTANCES_DIR"):
        raw = str(os.getenv(env_name) or "").strip()
        if not raw:
            continue
        try:
            candidate = Path(raw).expanduser().resolve()
        except Exception:
            continue
        if candidate not in roots:
            roots.append(candidate)

    # Fallback for local tools/tests that construct RunnerEnv later than this
    # module import: only accept the repo's conventional engineer/slots layout.
    try:
        if slot_dir.name.lower().replace("-", "_").startswith("slot_") and slot_dir.parent.name.lower() == "slots":
            fallback = slot_dir.parent.resolve()
            if fallback not in roots:
                roots.append(fallback)
    except Exception:
        pass
    return roots


def _slot_dir_is_allowed(slot_dir: Path) -> bool:
    return any(_path_is_within(root, slot_dir) for root in _configured_slot_roots(slot_dir))


def purge_appdata_hashes_for_slot(slot_dir: str | Path) -> list[str]:
    root = Path(slot_dir).resolve() if slot_dir else Path()
    if not root.is_dir():
        return []

    slot_text = str(root).replace("/", "\\").casefold()
    if not _slot_dir_is_allowed(root):
        log.warning("Refusing AppData MT5 hash purge outside configured runner slots: %s", root)
        return []

    appdata = os.getenv("APPDATA")
    if not appdata:
        return []

    terminal_root = Path(appdata) / "MetaQuotes" / "Terminal"
    if not terminal_root.is_dir():
        return []

    removed: list[str] = []
    for child in terminal_root.iterdir():
        if not child.is_dir():
            continue
        origin = child / "origin.txt"
        if not origin.is_file():
            continue
        try:
            raw = origin.read_bytes()
        except OSError as exc:
            log.debug("Could not read MT5 AppData origin %s: %s", origin, exc)
            continue

        origin_text = ""
        encodings = (
            ("utf-16le", "utf-16", "utf-8-sig", "utf-8")
            if b"\x00" in raw[:256]
            else ("utf-8-sig", "utf-8", "utf-16le", "utf-16")
        )
        for encoding in encodings:
            try:
                decoded = raw.decode(encoding, errors="ignore")
                if decoded.count("\x00") > max(1, len(decoded) // 10):
                    continue
                origin_text = decoded
                break
            except Exception:
                continue
        origin_text = origin_text.replace("\x00", "").strip().replace("/", "\\").casefold()
        if slot_text not in origin_text:
            continue

        try:
            _clear_readonly_path(child)
            shutil.rmtree(child, ignore_errors=True)
            removed.append(str(child))
        except OSError as exc:
            log.debug("Could not purge MT5 AppData hash %s: %s", child, exc)
        except Exception:
            continue
    return removed


def _read_ini_text(path: Path) -> str:
    if not path.is_file():
        return ""
    try:
        raw = path.read_bytes()
    except OSError:
        return ""
    for encoding in ("utf-16le", "utf-8-sig", "utf-8"):
        try:
            return raw.decode(encoding, errors="ignore")
        except Exception:
            continue
    return ""


def _ini_value(text: str, section: str, key: str) -> str:
    current = ""
    wanted_section = section.strip().lower()
    wanted_key = key.strip().lower()
    for raw_line in str(text or "").splitlines():
        line = raw_line.strip()
        if not line or line.startswith(";") or line.startswith("#"):
            continue
        if line.startswith("[") and "]" in line:
            current = line[1:line.index("]")].strip().lower()
            continue
        if current != wanted_section or "=" not in line:
            continue
        name, _, value = line.partition("=")
        if name.strip().lower() == wanted_key:
            return value.strip()
    return ""


def _write_utf16_ini(path: Path, lines: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    _clear_readonly_path(path)
    tmp = path.with_suffix(path.suffix + ".tmp")
    content = "\r\n".join(lines).rstrip() + "\r\n"
    with open(tmp, "w", encoding="utf-16le", newline="") as f:
        f.write(content)
    os.replace(tmp, path)


def _verification_scan_server(server: str) -> str:
    value = str(server or "").strip()
    return re.sub(r"\d+$", "", value) if value else ""


def _env_flag(name: str, default: bool = False) -> bool:
    raw = os.getenv(name)
    if raw is None or not str(raw).strip():
        return default
    return str(raw).strip().lower() in ("1", "true", "yes", "on")


def _experts_enabled_for_mode(*, warm_mode: bool = False) -> bool:
    # Keep MT5 Algo/AutoTrading enabled for every runner profile. Python API bots
    # still own trading decisions; this only prevents MT5 from blocking execution.
    return True


def _warm_minimal_ui_enabled() -> bool:
    return _env_flag("MT5_WARM_MINIMAL_UI_ENABLED", False)


def _account_wizard_enabled() -> bool:
    return _env_flag("MT5_ACCOUNT_WIZARD_ENABLED", False)


def _build_minimal_startup_profile(
    *,
    environment: str,
    server_hint: str,
    scan_server: str,
    chart_max_bars: int,
    chart_history_enabled: bool,
    chart_data_enabled: bool,
    experts_enabled: bool,
    market_watch_visible: bool,
    window_right: int,
    window_bottom: int,
    preserve_environment: bool = True,
    include_metaquotes_bootstrap: bool = True,
) -> tuple[list[str], list[str]]:
    experts_enabled = True
    common_lines = ["[Common]"]
    if preserve_environment and environment:
        common_lines.append(f"Environment={environment}")
    common_lines.extend(
        [
            "Login=0",
            f"Server={server_hint}",
            "ProxyEnable=0",
            "ProxyType=0",
            "ProxyAddress=",
            "ProxyAuth=",
            "CertInstall=0",
            "CertConfirm=0",
            "AutoConnect=0",
            "EnableOpenCL=0",
            "NewsEnable=0",
            "SoundEnable=0",
            "NotificationsEnable=0",
            f"Services={4294967295 if include_metaquotes_bootstrap else 0}",
            "NewsLanguages=",
            f"Campaign={'download' if include_metaquotes_bootstrap else ''}",
            f"Source={'www.metatrader5.com' if include_metaquotes_bootstrap else ''}",
            "",
            "[Charts]",
            "ProfileLast=Default",
            f"MaxBars={chart_max_bars}",
            f"ChartHistory={1 if chart_history_enabled else 0}",
            f"ChartData={1 if chart_data_enabled else 0}",
            "PrintColor=0",
            "SaveDeleted=0",
            "TradeHistory=0",
            "TradeLevels=0",
            "TradeLevelsDrag=0",
            "PreloadCharts=0",
            "AutoScroll=0",
        ]
    )

    if experts_enabled:
        experts_lines = [
            "[Experts]",
            "Enabled=1",
            "AllowLiveTrading=1",
            "AllowDllImport=1",
            "AllowConfirms=0",
            "ExpertsEnable=1",
        ]
        start_experts = "Experts=1"
    else:
        experts_lines = [
            "[Experts]",
            "Enabled=0",
            "AllowLiveTrading=0",
            "AllowDllImport=0",
            "AllowConfirms=0",
            "ExpertsEnable=0",
        ]
        start_experts = "Experts=0"

    terminal_lines = [
        "[Common]",
        "NewsEnable=0",
        "SoundEnable=0",
        "NotificationsEnable=0",
        "EnableOpenCL=0",
        "CertInstall=1",
        "",
        "[Start]",
        start_experts,
        "Onboarding=0",
        "Template=0",
        "",
        "[Charts]",
        f"MaxBars={chart_max_bars}",
        f"ChartHistory={1 if chart_history_enabled else 0}",
        f"ChartData={1 if chart_data_enabled else 0}",
        "AutoScroll=0",
        "PreloadCharts=0",
        "PrintColor=0",
        "TradeHistory=0",
        "TradeLevels=0",
        "TradeLevelsDrag=0",
        "",
        *experts_lines,
        "",
        "[Window]",
        "Fullscreen=0",
        "Type=3",
        "Left=0",
        "Top=0",
        f"Right={max(320, int(window_right))}",
        f"Bottom={max(240, int(window_bottom))}",
        "",
        "[TipsWindow]",
        "Onboarding=0",
        "",
        "[Tester]",
        "Visualization=0",
        "Cloud=0",
        "ExpertsEnable=0",
        "",
        "[Navigator]",
        "SelectedName=MetaTrader 5",
        "",
        "[Settings]",
        f"LastScanServer={scan_server}",
        "ToolboxTab=-1",
        "NavigatorTab=-1",
        f"MarketWatchTab={0 if market_watch_visible else -1}",
        "TesterTab=-1",
        "",
        "[PopupPrices]",
        "Visible=0",
        "",
        "[ChartsBarState]",
        "Visible=0",
    ]
    if _account_wizard_enabled():
        terminal_lines.insert(terminal_lines.index("Onboarding=0"), "NextPage=7")
        terminal_lines.insert(terminal_lines.index("ToolboxTab=-1"), "LastPage=7")
    return common_lines, terminal_lines


def _reset_slot_startup_profile(
    terminal_path: str,
    *,
    server: str = "",
    templates_root: str | Path | None = None,
    experts_enabled: bool,
    window_right: int,
    window_bottom: int,
    preserve_environment: bool = True,
    include_metaquotes_bootstrap: bool = True,
) -> list[str]:
    slot_dir = _slot_dir(terminal_path)
    if not slot_dir.is_dir():
        return []

    template_config = Path(templates_root).resolve() / "config" if templates_root else Path()
    cfg_dirs = [slot_dir / "config", slot_dir / "Config"]
    touched: list[str] = []
    seen: set[str] = set()

    for cfg_dir in cfg_dirs:
        try:
            resolved_key = str(cfg_dir.resolve()).lower()
        except Exception:
            resolved_key = str(cfg_dir).lower()
        if resolved_key in seen:
            continue
        seen.add(resolved_key)
        if not cfg_dir.exists() and cfg_dir.name != "config":
            continue

        common_path = cfg_dir / "common.ini"
        terminal_ini_path = cfg_dir / "terminal.ini"
        template_common_text = _read_ini_text(template_config / "common.ini") if template_config else ""
        template_config_text = _read_ini_text(template_config / "config.ini") if template_config else ""
        current_common_text = _read_ini_text(common_path)
        environment = _slot_environment_id(slot_dir)
        server_hint = (
            str(server or "").strip()
            or _ini_value(current_common_text, "Common", "Server")
            or _ini_value(template_common_text, "Common", "Server")
            or _ini_value(template_config_text, "Common", "Server")
        )
        common_lines, terminal_lines = _build_minimal_startup_profile(
            environment=environment,
            server_hint=server_hint,
            scan_server=_verification_scan_server(server_hint),
            chart_max_bars=min(_chart_max_bars(), 1000),
            chart_history_enabled=False,
            chart_data_enabled=False,
            experts_enabled=experts_enabled,
            market_watch_visible=False,
            window_right=window_right,
            window_bottom=window_bottom,
            preserve_environment=preserve_environment,
            include_metaquotes_bootstrap=include_metaquotes_bootstrap,
        )
        try:
            _write_utf16_ini(common_path, common_lines)
            _write_utf16_ini(terminal_ini_path, terminal_lines)
            touched.extend([str(common_path), str(terminal_ini_path)])
        except OSError as exc:
            log.debug("Could not reset startup profile %s: %s", cfg_dir, exc)
        except Exception:
            continue

    return touched


def _write_active_login_common_profile(
    terminal_path: str,
    *,
    login: int | str | None,
    password: str | None,
    server: str | None,
) -> list[str]:
    """Seed active runtime common.ini so MT5 does not stop at first-run login UI."""
    slot_dir = _slot_dir(terminal_path)
    if not slot_dir.is_dir():
        return []

    try:
        login_value = int(login) if str(login or "").strip() else 0
    except (TypeError, ValueError):
        login_value = 0
    password_value = str(password or "").strip()
    server_value = str(server or "").strip()
    if login_value <= 0 or not password_value or not server_value:
        return []

    lines = [
        "[Common]",
        f"Login={login_value}",
        f"Password={password_value}",
        f"Server={server_value}",
        "AutoConnect=1",
        "ProxyEnable=0",
        "ProxyType=0",
        "CertInstall=1",
        "CertConfirm=0",
        "NewsEnable=0",
        "SoundEnable=0",
        "NotificationsEnable=0",
        "EnableOpenCL=0",
        "Services=0",
        "Campaign=",
        "Source=",
        "",
        "[Experts]",
        "Enabled=1",
        "ExpertsEnable=1",
        "AllowLiveTrading=1",
        "AllowDllImport=1",
        "AllowConfirms=0",
    ]

    touched: list[str] = []
    seen: set[str] = set()
    for cfg_dir in (slot_dir / "config", slot_dir / "Config"):
        try:
            resolved_key = str(cfg_dir.resolve()).lower()
        except Exception:
            resolved_key = str(cfg_dir).lower()
        if resolved_key in seen:
            continue
        seen.add(resolved_key)
        try:
            cfg_dir.mkdir(parents=True, exist_ok=True)
            common_path = cfg_dir / "common.ini"
            _write_utf16_ini(common_path, lines)
            touched.append(str(common_path))
        except OSError as exc:
            log.debug("Could not seed active login common profile %s: %s", cfg_dir, exc)
        except Exception:
            continue
    return touched


def reset_verification_startup_profile(
    terminal_path: str,
    *,
    server: str = "",
    templates_root: str | Path | None = None,
) -> list[str]:
    """Replace mutated portable UI state with a minimal verification boot profile."""
    return _reset_slot_startup_profile(
        terminal_path,
        server=server,
        templates_root=templates_root,
        experts_enabled=True,
        window_right=800,
        window_bottom=600,
        preserve_environment=True,
        include_metaquotes_bootstrap=False,
    )


def reset_warm_startup_profile(
    terminal_path: str,
    *,
    server: str = "",
    templates_root: str | Path | None = None,
) -> list[str]:
    """Normalize warm/prewarmed MT5 slots into a lighter, low-UI portable profile."""
    slot_dir = _slot_dir(terminal_path)
    if not slot_dir.is_dir():
        return []

    template_config = Path(templates_root).resolve() / "config" if templates_root else Path()
    cfg_dirs = [slot_dir / "config", slot_dir / "Config"]
    touched: list[str] = []
    seen: set[str] = set()

    for cfg_dir in cfg_dirs:
        try:
            resolved_key = str(cfg_dir.resolve()).lower()
        except Exception:
            resolved_key = str(cfg_dir).lower()
        if resolved_key in seen:
            continue
        seen.add(resolved_key)
        if not cfg_dir.exists() and cfg_dir.name != "config":
            continue

        common_path = cfg_dir / "common.ini"
        terminal_ini_path = cfg_dir / "terminal.ini"
        template_common_text = _read_ini_text(template_config / "common.ini") if template_config else ""
        template_config_text = _read_ini_text(template_config / "config.ini") if template_config else ""
        current_common_text = _read_ini_text(common_path)
        environment = _slot_environment_id(slot_dir)
        server_hint = (
            str(server or os.getenv("MT5_WARM_SERVER") or "").strip()
            or _ini_value(current_common_text, "Common", "Server")
            or _ini_value(template_common_text, "Common", "Server")
            or _ini_value(template_config_text, "Common", "Server")
        )
        common_lines, terminal_lines = _build_minimal_startup_profile(
            environment=environment,
            server_hint=server_hint,
            scan_server=_verification_scan_server(server_hint),
            chart_max_bars=min(_warm_chart_max_bars(), 1000),
            chart_history_enabled=_chart_history_enabled(warm_mode=True),
            chart_data_enabled=_chart_data_enabled(warm_mode=True),
            experts_enabled=_experts_enabled_for_mode(warm_mode=True),
            market_watch_visible=_market_watch_visible(warm_mode=True),
            window_right=_startup_window_size(warm_mode=True)[0],
            window_bottom=_startup_window_size(warm_mode=True)[1],
            preserve_environment=True,
            include_metaquotes_bootstrap=False,
        )
        try:
            _write_utf16_ini(common_path, common_lines)
            _write_utf16_ini(terminal_ini_path, terminal_lines)
            touched.extend([str(common_path), str(terminal_ini_path)])
        except OSError as exc:
            log.debug("Could not reset warm startup profile %s: %s", cfg_dir, exc)
        except Exception:
            continue

    return touched


def reset_active_startup_profile(
    terminal_path: str,
    *,
    server: str = "",
    templates_root: str | Path | None = None,
) -> list[str]:
    """Normalize active portable startup state without MetaQuotes bootstrap/update noise."""
    slot_dir = _slot_dir(terminal_path)
    if not slot_dir.is_dir():
        return []

    template_config = Path(templates_root).resolve() / "config" if templates_root else Path()
    cfg_dirs = [slot_dir / "config", slot_dir / "Config"]
    touched: list[str] = []
    seen: set[str] = set()

    for cfg_dir in cfg_dirs:
        try:
            resolved_key = str(cfg_dir.resolve()).lower()
        except Exception:
            resolved_key = str(cfg_dir).lower()
        if resolved_key in seen:
            continue
        seen.add(resolved_key)
        if not cfg_dir.exists() and cfg_dir.name != "config":
            continue

        common_path = cfg_dir / "common.ini"
        terminal_ini_path = cfg_dir / "terminal.ini"
        template_common_text = _read_ini_text(template_config / "common.ini") if template_config else ""
        template_config_text = _read_ini_text(template_config / "config.ini") if template_config else ""
        current_common_text = _read_ini_text(common_path)
        environment = _slot_environment_id(slot_dir)
        server_hint = (
            str(server or "").strip()
            or _ini_value(current_common_text, "Common", "Server")
            or _ini_value(template_common_text, "Common", "Server")
            or _ini_value(template_config_text, "Common", "Server")
        )
        common_lines, terminal_lines = _build_minimal_startup_profile(
            environment=environment,
            server_hint=server_hint,
            scan_server=_verification_scan_server(server_hint),
            chart_max_bars=min(_chart_max_bars(), 1000),
            chart_history_enabled=_chart_history_enabled(warm_mode=False),
            chart_data_enabled=_chart_data_enabled(warm_mode=False),
            experts_enabled=_experts_enabled_for_mode(warm_mode=False),
            market_watch_visible=_market_watch_visible(warm_mode=False),
            window_right=_startup_window_size(warm_mode=False)[0],
            window_bottom=_startup_window_size(warm_mode=False)[1],
            preserve_environment=True,
            include_metaquotes_bootstrap=False,
        )
        try:
            _write_utf16_ini(common_path, common_lines)
            _write_utf16_ini(terminal_ini_path, terminal_lines)
            touched.extend([str(common_path), str(terminal_ini_path)])
        except OSError as exc:
            log.debug("Could not reset active startup profile %s: %s", cfg_dir, exc)
        except Exception:
            continue

    return touched


def kill_existing_terminal(slot_dir: str | Path) -> None:
    sp = Path(slot_dir).resolve() if slot_dir else Path()
    if sp.is_dir():
        kill_slot_processes(sp)
        kill_terminal_in_slot(str(sp / "terminal64.exe"))
        if not wait_for_slot_processes_stopped(sp):
            log.debug("Slot processes still active after kill_existing_terminal slot_dir=%s", sp)
        cleanup_stale_mt5_ipc_artifacts(sp)


def _clear_readonly_path(p: Path) -> None:
    try:
        os.chmod(p, stat.S_IWRITE)
    except OSError:
        if os.name == "nt":
            try:
                import ctypes
                ctypes.windll.kernel32.SetFileAttributesW(str(p), 0x80)
            except Exception:
                pass


def _clear_slot_terminal_ini_readonly(slot_dir: Path) -> None:
    sp = Path(slot_dir).resolve()
    if not sp.is_dir():
        return
    for root, dirs, files in os.walk(sp, topdown=False):
        for name in files:
            _clear_readonly_path(Path(root) / name)
        for name in dirs:
            _clear_readonly_path(Path(root) / name)
    _clear_readonly_path(sp)


def _copy_template_tree(templates_root: Path, slot_dir: Path) -> None:
    src_root = Path(templates_root).resolve()
    dst_root = Path(slot_dir).resolve()
    for src_path in src_root.rglob("*"):
        relative = src_path.relative_to(src_root)
        if relative.parts and relative.parts[0].lower() == "logs":
            continue
        if src_path.is_file() and src_path.name.lower() in _TEMPLATE_COPY_EXCLUDE_NAMES:
            continue
        dst_path = dst_root / relative
        if src_path.is_dir():
            dst_path.mkdir(parents=True, exist_ok=True)
            continue
        dst_path.parent.mkdir(parents=True, exist_ok=True)
        _clear_readonly_path(dst_path)
        skip_overwrite = src_path.name.lower() in _TEMPLATE_BINARY_SKIP_OVERWRITE and dst_path.exists()
        if skip_overwrite:
            continue
        try:
            shutil.copy2(src_path, dst_path)
        except OSError as e:
            if src_path.name.lower() in _TEMPLATE_BINARY_SKIP_OVERWRITE and dst_path.exists():
                log.debug("Skip locked template binary %s -> %s: %s", src_path, dst_path, e)
                continue
            raise


def _sync_templates(slot_dir: Path, templates_root: Path, *, hard_reset: bool = False) -> None:
    if not templates_root or not templates_root.exists():
        log.warning("Templates root không tồn tại hoặc bị bỏ qua: %s", templates_root)
        return

    slot_dir = Path(slot_dir).resolve()
    _clear_slot_terminal_ini_readonly(slot_dir)
    if hard_reset:
        _clear_directory_contents(slot_dir)

    for name in ("config", "Config"):
        ini_path = slot_dir / name / "terminal.ini"
        if ini_path.exists():
            try:
                ini_path.unlink()
            except OSError:
                pass

    for attempt in range(2):
        try:
            _copy_template_tree(templates_root, slot_dir)
            log.debug("Đã đồng bộ Template từ %s sang %s", templates_root, slot_dir)
            break
        except OSError as e:
            if getattr(e, "errno", None) == 13 and attempt == 0:
                for name in ("config", "Config"):
                    cfg = slot_dir / name
                    if cfg.is_dir():
                        try:
                            shutil.rmtree(cfg)
                        except OSError:
                            pass
                _clear_slot_terminal_ini_readonly(slot_dir)
                continue
            log.error("Lỗi khi đồng bộ Template sang slot %s: %s", slot_dir.name, e)
            break
        except Exception as e:
            log.error("Lỗi khi đồng bộ Template sang slot %s: %s", slot_dir.name, e)
            break


def _cleanup_bases_dat(slot_dir: Path) -> None:
    bases = Path(slot_dir).resolve() / "bases"
    if not bases.is_dir():
        return
    for name in ("origin.dat", "news.dat"):
        f = bases / name
        try:
            if f.is_file():
                f.unlink()
                log.debug("Removed %s", f)
        except OSError as e:
            log.debug("Could not remove %s: %s", f, e)


_MQL5_RUNTIME_SOURCE_PATTERNS = ("*.mq4", "*.mq5", "*.mqh", "*.mqproj", "*.set", "*.ex4", "*.ex5")


def _clear_slot_mql5_defaults(slot_dir: Path) -> None:
    base = Path(slot_dir).resolve()
    root = base / "MQL5"
    if not root.is_dir():
        return

    for subdir in ("Experts", "Indicators", "Scripts", "Services"):
        d = root / subdir
        if not d.is_dir():
            continue
        try:
            shutil.rmtree(d, ignore_errors=True)
            log.debug("Removed MQL5 runtime dir %s", d)
        except OSError as e:
            log.debug("Could not remove %s: %s", d, e)

    for pattern in _MQL5_RUNTIME_SOURCE_PATTERNS:
        for item in root.rglob(pattern):
            if not item.is_file():
                continue
            try:
                item.unlink()
                log.debug("Removed MQL5 runtime file %s", item)
            except OSError as e:
                log.debug("Could not remove %s: %s", item, e)

    for expert_dir in root.rglob("Expert"):
        if not expert_dir.is_dir():
            continue
        try:
            shutil.rmtree(expert_dir, ignore_errors=True)
            log.debug("Removed MQL5 Expert dir %s", expert_dir)
        except OSError as e:
            log.debug("Could not remove %s: %s", expert_dir, e)

    for item in base.rglob("experts.dat"):
        if not item.is_file():
            continue
        try:
            item.unlink()
            log.debug("Removed %s", item)
        except OSError as e:
            log.debug("Could not remove %s: %s", item, e)

    for item in base.rglob("expert.wav"):
        if not item.is_file():
            continue
        try:
            item.unlink()
            log.debug("Removed %s", item)
        except OSError as e:
            log.debug("Could not remove %s: %s", item, e)


def clear_slot_mql5_runtime_surface(slot_dir_or_terminal_path: str | Path) -> None:
    path = Path(slot_dir_or_terminal_path).resolve()
    slot_dir = path.parent if path.name.lower() == "terminal64.exe" else path
    _clear_slot_mql5_defaults(slot_dir)


def _trim_chart_profile_tree(charts_root: Path) -> None:
    root = Path(charts_root).resolve()
    if not root.is_dir():
        return
    for entry in list(root.iterdir()):
        try:
            if not entry.is_dir():
                entry.unlink()
                continue
            if entry.name.lower() != "default":
                shutil.rmtree(entry, ignore_errors=True)
                continue
            for child in list(entry.iterdir()):
                # No-chart MT5 profile: Python API bots do not need chart windows.
                # Keeping order.wnd empty prevents old template chart panes from reopening.
                if child.is_file() and child.name.lower() != "order.wnd":
                    child.unlink()
            order_path = entry / "order.wnd"
            order_path.write_text("", encoding="utf-16le")
        except OSError as e:
            log.debug("Could not trim chart profile %s: %s", entry, e)


def _clear_slot_mql5_verification_noise(slot_dir: Path) -> None:
    _clear_slot_mql5_defaults(slot_dir)


def sanitize_slot_for_verification(
    terminal_path: str,
    *,
    server: str = "",
    templates_root: str | Path | None = None,
) -> None:
    slot_dir = _slot_dir(terminal_path)
    if not slot_dir.is_dir():
        return
    _clear_slot_terminal_ini_readonly(slot_dir)
    cleanup_mt5_runtime_state(slot_dir)
    reset_verification_startup_profile(terminal_path, server=server, templates_root=templates_root)
    cleanup_stale_mt5_ipc_artifacts(slot_dir)
    _clear_slot_mql5_verification_noise(slot_dir)
    _trim_chart_profile_tree(slot_dir / "Profiles" / "Charts")
    _trim_chart_profile_tree(slot_dir / "MQL5" / "Profiles" / "Charts")
    patch_terminal_ini(terminal_path)
    set_experts_disabled_for_detach(terminal_path)


def prepare_terminal_log_verification_slot(
    terminal_path: str,
    *,
    login: int | str | None = None,
    password: str | None = None,
    server: str | None = None,
    templates_root: str | Path | None = None,
) -> list[str]:
    """Prepare an existing portable slot for log-based MT5 login verification.

    This path intentionally avoids a full template resync. Verification still
    clears volatile MT5 network/session caches because stale bases/settings can
    delay Exness authorization beyond the UI timeout.
    """
    slot_dir = _slot_dir(terminal_path)
    if not slot_dir.is_dir():
        return []

    terminal = slot_dir / "terminal64.exe"
    if not terminal.is_file() and templates_root:
        _sync_templates(slot_dir, Path(templates_root).resolve())

    touched: list[str] = []
    _clear_slot_terminal_ini_readonly(slot_dir)
    touched.extend(cleanup_mt5_runtime_state(slot_dir))
    cleanup_stale_mt5_ipc_artifacts(slot_dir)
    touched.extend(reset_verification_startup_profile(terminal_path, server=str(server or ""), templates_root=templates_root))
    touched.append(
        write_config_ini(
            terminal_path=terminal_path,
            login=login,
            password=password,
            server=server,
            warm_mode=False,
        )
    )
    touched.extend(
        write_common_login_ini(
            terminal_path,
            login=login,
            password=password,
            server=server,
            autoconnect=True,
            experts_enabled=False,
        )
    )
    set_experts_disabled_for_detach(terminal_path)
    return touched


def sanitize_slot_for_warm_prewarm(
    terminal_path: str,
    *,
    server: str = "",
    templates_root: str | Path | None = None,
) -> None:
    slot_dir = _slot_dir(terminal_path)
    if not slot_dir.is_dir():
        return
    _clear_slot_terminal_ini_readonly(slot_dir)
    cleanup_mt5_runtime_state(slot_dir)
    cleanup_stale_mt5_ipc_artifacts(slot_dir)
    if templates_root:
        _sync_templates(slot_dir, Path(templates_root).resolve(), hard_reset=True)
    _clear_slot_mql5_defaults(slot_dir)
    reset_warm_startup_profile(terminal_path, server=server, templates_root=templates_root)
    _trim_chart_profile_tree(slot_dir / "Profiles" / "Charts")
    _trim_chart_profile_tree(slot_dir / "MQL5" / "Profiles" / "Charts")


def write_config_ini(
    terminal_path: str,
    login: int | None = None,
    password: str | None = None,
    server: str | None = None,
    traded_symbols: list[str] | None = None,
    warm_mode: bool = False,
    warm_server: str | None = None,
    warm_idle_template_mode: bool | None = None,
) -> str:
    config_dir = _config_dir(terminal_path)
    config_dir.mkdir(parents=True, exist_ok=True)
    path = config_dir / "config.ini"
    warm_server_val = str((warm_server or os.getenv("MT5_WARM_SERVER") or server or "")).strip()

    if warm_mode:
        login_val = 0
        pass_val = ""
        server_val = warm_server_val
        autoconnect_val = 0
    else:
        login_val = int(login) if login is not None and int(login) > 0 else 0
        pass_val = str(password).strip() if password else ""
        server_val = str(server).strip() if server else ""
        autoconnect_val = 1

    _exp = _experts_enabled_for_mode(warm_mode=warm_mode)
    chart_history_enabled = _chart_history_enabled(warm_mode=warm_mode)
    chart_data_enabled = _chart_data_enabled(warm_mode=warm_mode)
    if _exp:
        _experts = [
            "[Experts]",
            "AllowLiveTrading=1",
            "AllowDllImport=1",
            "AllowConfirms=0",
            "ExpertsEnable=1",
            "Enabled=1",
        ]
    else:
        _experts = [
            "[Experts]",
            "AllowLiveTrading=0",
            "AllowDllImport=0",
            "AllowConfirms=0",
            "ExpertsEnable=0",
            "Enabled=0",
        ]

    chart_max_bars = _warm_chart_max_bars() if warm_mode else _chart_max_bars()

    lines = [
        "[Common]",
        f"Environment={_slot_environment_id(_slot_dir(terminal_path))}",
        f"Login={login_val}",
        f"Password={pass_val}",
        f"Server={server_val}",
        f"AutoConnect={autoconnect_val}",
        "ProxyEnable=0",
        "ProxyType=0",
        "CertInstall=1",
        "CertConfirm=0",
        "NewsEnable=0",
        "SoundEnable=0",
        "NotificationsEnable=0",
        "EnableOpenCL=0",
        "Services=0",
        "Campaign=",
        "Source=",
        "NewsLanguages=",
        "",
        "[Charts]",
        f"MaxBars={chart_max_bars}",
        f"ChartHistory={1 if chart_history_enabled else 0}",
        f"ChartData={1 if chart_data_enabled else 0}",
        "AutoScroll=0",
        "PreloadCharts=0",
        "",
        *_experts,
    ]

    if traded_symbols:
        lines.extend(["", "[Symbols]", f"Keep={','.join(traded_symbols)}"])

    content = "\r\n".join(lines) + "\r\n"
    tmp = path.with_suffix(".tmp")

    try:
        with open(tmp, "w", encoding="utf-16le", newline="") as f:
            f.write(content)
        os.replace(tmp, path)
    except Exception:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass
        raise

    return str(path)


def write_common_login_ini(
    terminal_path: str,
    *,
    login: int | str | None = None,
    password: str | None = None,
    server: str | None = None,
    autoconnect: bool = True,
    experts_enabled: bool = False,
) -> list[str]:
    """Write account startup hints into common.ini without logging secrets."""
    slot_dir = _slot_dir(terminal_path)
    if not slot_dir:
        return []
    experts_enabled = True
    try:
        login_value = int(login) if login is not None and str(login).strip() and int(login) > 0 else 0
    except (TypeError, ValueError):
        login_value = 0
    password_value = str(password or "").strip()
    server_value = str(server or "").strip()
    chart_max_bars = _chart_max_bars()
    chart_history_value = "1" if _chart_history_enabled(warm_mode=False) else "0"
    chart_data_value = "1" if _chart_data_enabled(warm_mode=False) else "0"
    market_watch_value = "0" if _market_watch_visible(warm_mode=False) else "-1"
    window_right, window_bottom = _startup_window_size(warm_mode=False)
    lines = [
        "[Common]",
        f"Environment={_slot_environment_id(slot_dir)}",
        f"Login={login_value}",
        f"Password={password_value}",
        f"Server={server_value}",
        f"AutoConnect={1 if autoconnect and login_value > 0 and server_value else 0}",
        "ProxyEnable=0",
        "ProxyType=0",
        "ProxyAddress=",
        "ProxyAuth=",
        "CertInstall=1",
        "CertConfirm=0",
        "EnableOpenCL=0",
        "NewsEnable=0",
        "SoundEnable=0",
        "NotificationsEnable=0",
        "Services=0",
        "Campaign=",
        "Source=",
        "NewsLanguages=",
        "",
        "[Charts]",
        "ProfileLast=Default",
        f"MaxBars={chart_max_bars}",
        f"ChartHistory={chart_history_value}",
        f"ChartData={chart_data_value}",
        "PrintColor=0",
        "SaveDeleted=0",
        "TradeHistory=0",
        "TradeLevels=0",
        "TradeLevelsDrag=0",
        "PreloadCharts=0",
        "AutoScroll=0",
        "",
        "[Experts]",
        f"Enabled={1 if experts_enabled else 0}",
        f"ExpertsEnable={1 if experts_enabled else 0}",
        f"AllowLiveTrading={1 if experts_enabled else 0}",
        f"AllowDllImport={1 if experts_enabled else 0}",
        "AllowConfirms=0",
        "",
        "[Settings]",
        "Navigator=0",
        # When observation UI is disabled, keep Market Watch closed; Python bots use MT5 API symbol_select.
        f"MarketWatchTab={market_watch_value}",
        "Toolbox=0",
        "",
        "[Window]",
        f"Right={window_right}",
        f"Bottom={window_bottom}",
    ]
    touched: list[str] = []
    seen: set[str] = set()
    for cfg_dir in (slot_dir / "config", slot_dir / "Config"):
        try:
            key = str(cfg_dir.resolve()).lower()
        except Exception:
            key = str(cfg_dir).lower()
        if key in seen:
            continue
        seen.add(key)
        if not cfg_dir.exists() and cfg_dir.name != "config":
            continue
        cfg_dir.mkdir(parents=True, exist_ok=True)
        path = cfg_dir / "common.ini"
        _write_utf16_ini(path, lines)
        touched.append(str(path))
    return touched


def patch_terminal_ini(terminal_path: str, *, warm_mode: bool = False) -> None:
    slot_dir = _slot_dir(terminal_path)
    patched = False
    experts_on = _experts_enabled_for_mode(warm_mode=warm_mode)
    chart_max_bars = _warm_chart_max_bars() if warm_mode else _chart_max_bars()
    chart_history_value = "1" if _chart_history_enabled(warm_mode=warm_mode) else "0"
    chart_data_value = "1" if _chart_data_enabled(warm_mode=warm_mode) else "0"
    market_watch_value = "0" if _market_watch_visible(warm_mode=warm_mode) else "-1"
    charts_bar_visible_value = "1" if _market_watch_visible(warm_mode=warm_mode) else "0"
    window_right, window_bottom = _startup_window_size(warm_mode=warm_mode)
    account_wizard_on = _account_wizard_enabled()

    for name in ("config", "Config"):
        ini_path = slot_dir / name / "terminal.ini"
        if not ini_path.exists():
            continue

        try:
            os.chmod(ini_path, stat.S_IREAD | stat.S_IWRITE)
        except OSError:
            pass

        try:
            raw = ini_path.read_bytes()
            try:
                text = raw.decode("utf-16le", errors="ignore")
            except Exception:
                text = raw.decode("utf-8", errors="ignore")
        except Exception:
            try:
                text = ini_path.read_text(encoding="utf-8", errors="ignore")
            except Exception:
                continue

        text = (text or "").rstrip() + "\r\n"
        if not account_wizard_on:
            text = re.sub(r"(?im)^NextPage\s*=\s*\d+\s*$", "", text)
            text = re.sub(r"(?im)^LastPage\s*=\s*\d+\s*$", "", text)

        # experts_on set at start of patch_terminal_ini — must match write_config.ini (Python API bots).
        if experts_on:
            if "[Experts]" not in text:
                text += "\r\n[Experts]\r\nEnabled=1\r\nAllowLiveTrading=1\r\nExpertsEnable=1\r\nAllowDllImport=1\r\n"
            else:
                text = re.sub(r"(?im)^Enabled\s*=\s*\d+\s*$", "Enabled=1", text)
                text = re.sub(r"(?im)^AllowLiveTrading\s*=\s*\d+\s*$", "AllowLiveTrading=1", text)
                text = re.sub(r"(?im)^ExpertsEnable\s*=\s*\d+\s*$", "ExpertsEnable=1", text)
                text = re.sub(r"(?im)^AllowDllImport\s*=\s*\d+\s*$", "AllowDllImport=1", text)
                if not re.search(r"(?im)^Enabled\s*=", text):
                    text += "Enabled=1\r\n"
                if not re.search(r"(?im)^AllowLiveTrading\s*=", text):
                    text += "AllowLiveTrading=1\r\n"
                if not re.search(r"(?im)^ExpertsEnable\s*=", text):
                    text += "ExpertsEnable=1\r\n"
                if not re.search(r"(?im)^AllowDllImport\s*=", text):
                    text += "AllowDllImport=1\r\n"
        else:
            if "[Experts]" not in text:
                text += "\r\n[Experts]\r\nEnabled=0\r\nAllowLiveTrading=0\r\nExpertsEnable=0\r\nAllowDllImport=0\r\n"
            else:
                text = re.sub(r"(?im)^Enabled\s*=\s*\d+\s*$", "Enabled=0", text)
                text = re.sub(r"(?im)^AllowLiveTrading\s*=\s*\d+\s*$", "AllowLiveTrading=0", text)
                text = re.sub(r"(?im)^AllowDllImport\s*=\s*\d+\s*$", "AllowDllImport=0", text)
                text = re.sub(r"(?im)^ExpertsEnable\s*=\s*\d+\s*$", "ExpertsEnable=0", text)
                if not re.search(r"(?im)^Enabled\s*=", text):
                    text += "Enabled=0\r\n"
                if not re.search(r"(?im)^ExpertsEnable\s*=", text):
                    text += "ExpertsEnable=0\r\n"
                if not re.search(r"(?im)^AllowLiveTrading\s*=", text):
                    text += "AllowLiveTrading=0\r\n"
                if not re.search(r"(?im)^AllowDllImport\s*=", text):
                    text += "AllowDllImport=0\r\n"

        if "[Graphics]" not in text:
            text += "\r\n[Graphics]\r\nOpenCL=0\r\n"
        else:
            text = re.sub(r"(?im)^OpenCL\s*=\s*\d+\s*$", "OpenCL=0", text)
            if not re.search(r"(?im)^OpenCL\s*=", text):
                text += "OpenCL=0\r\n"

        if "[Charts]" not in text:
            text += (
                f"\r\n[Charts]\r\nMaxBars={chart_max_bars}\r\nChartHistory={chart_history_value}\r\nChartData={chart_data_value}\r\n"
                "AutoScroll=0\r\nPreloadCharts=0\r\nTradeHistory=0\r\nTradeLevels=0\r\nTradeLevelsDrag=0\r\n"
            )
        else:
            text = re.sub(r"(?im)^MaxBars\s*=\s*\d+\s*$", f"MaxBars={chart_max_bars}", text)
            text = re.sub(r"(?im)^ChartHistory\s*=\s*\d+\s*$", f"ChartHistory={chart_history_value}", text)
            text = re.sub(r"(?im)^ChartData\s*=\s*\d+\s*$", f"ChartData={chart_data_value}", text)
            text = re.sub(r"(?im)^AutoScroll\s*=\s*\d+\s*$", "AutoScroll=0", text)
            text = re.sub(r"(?im)^PreloadCharts\s*=\s*\d+\s*$", "PreloadCharts=0", text)
            text = re.sub(r"(?im)^TradeHistory\s*=\s*\d+\s*$", "TradeHistory=0", text)
            text = re.sub(r"(?im)^TradeLevels\s*=\s*\d+\s*$", "TradeLevels=0", text)
            text = re.sub(r"(?im)^TradeLevelsDrag\s*=\s*\d+\s*$", "TradeLevelsDrag=0", text)
            if not re.search(r"(?im)^MaxBars\s*=", text):
                text += f"MaxBars={chart_max_bars}\r\n"
            if not re.search(r"(?im)^ChartHistory\s*=", text):
                text += f"ChartHistory={chart_history_value}\r\n"
            if not re.search(r"(?im)^ChartData\s*=", text):
                text += f"ChartData={chart_data_value}\r\n"
            if not re.search(r"(?im)^AutoScroll\s*=", text):
                text += "AutoScroll=0\r\n"
            if not re.search(r"(?im)^PreloadCharts\s*=", text):
                text += "PreloadCharts=0\r\n"
            if not re.search(r"(?im)^TradeHistory\s*=", text):
                text += "TradeHistory=0\r\n"
            if not re.search(r"(?im)^TradeLevels\s*=", text):
                text += "TradeLevels=0\r\n"
            if not re.search(r"(?im)^TradeLevelsDrag\s*=", text):
                text += "TradeLevelsDrag=0\r\n"

        if "[Common]" in text:
            text = re.sub(r"(?im)^SoundEnable\s*=\s*\d+\s*$", "SoundEnable=0", text)
            text = re.sub(r"(?im)^NewsEnable\s*=\s*\d+\s*$", "NewsEnable=0", text)
            text = re.sub(r"(?im)^NotificationsEnable\s*=\s*\d+\s*$", "NotificationsEnable=0", text)
            if not re.search(r"(?im)^SoundEnable\s*=", text):
                text += "SoundEnable=0\r\n"
            if not re.search(r"(?im)^NewsEnable\s*=", text):
                text += "NewsEnable=0\r\n"
            if not re.search(r"(?im)^NotificationsEnable\s*=", text):
                text += "NotificationsEnable=0\r\n"

        if "[Window]" not in text:
            text += (
                "\r\n[Window]\r\nFullscreen=0\r\nType=3\r\nLeft=0\r\nTop=0\r\n"
                f"Right={window_right}\r\nBottom={window_bottom}\r\n"
            )
        else:
            text = re.sub(r"(?im)^Right\s*=\s*\d+\s*$", f"Right={window_right}", text)
            text = re.sub(r"(?im)^Bottom\s*=\s*\d+\s*$", f"Bottom={window_bottom}", text)
            if not re.search(r"(?im)^Right\s*=", text):
                text += f"Right={window_right}\r\n"
            if not re.search(r"(?im)^Bottom\s*=", text):
                text += f"Bottom={window_bottom}\r\n"

        if "[Settings]" not in text:
            settings_lines = ["", "[Settings]"]
            if account_wizard_on:
                settings_lines.append("LastPage=7")
            settings_lines.extend(
                [
                    "ToolboxTab=-1",
                    "NavigatorTab=-1",
                    f"MarketWatchTab={market_watch_value}",
                    "TesterTab=-1",
                ]
            )
            text += "\r\n".join(settings_lines) + "\r\n"
        else:
            text = re.sub(r"(?im)^MarketWatchTab\s*=\s*-?\d+\s*$", f"MarketWatchTab={market_watch_value}", text)
            if not re.search(r"(?im)^MarketWatchTab\s*=", text):
                text += f"MarketWatchTab={market_watch_value}\r\n"

        if "[ChartsBarState]" not in text:
            text += f"\r\n[ChartsBarState]\r\nVisible={charts_bar_visible_value}\r\n"
        else:
            text = re.sub(
                r"(?is)(\[ChartsBarState\][^\[]*?Visible\s*=\s*)\d+",
                lambda match: f"{match.group(1)}{charts_bar_visible_value}",
                text,
                count=1,
            )

        if "[Tester]" not in text:
            text += "\r\n[Tester]\r\nCloud=0\r\n"
        else:
            text = re.sub(r"(?im)^Cloud\s*=\s*\d+\s*$", "Cloud=0", text)
            if not re.search(r"(?im)^Cloud\s*=", text):
                text += "Cloud=0\r\n"

        with open(ini_path, "w", encoding="utf-16le", newline="") as f:
            f.write(text)

        try:
            os.chmod(ini_path, stat.S_IREAD)
        except OSError:
            pass

        patched = True
        break

    if not patched:
        config_dir = _config_dir(terminal_path)
        config_dir.mkdir(parents=True, exist_ok=True)
        fallback = config_dir / "terminal.ini"

        try:
            os.chmod(fallback, stat.S_IREAD | stat.S_IWRITE)
        except OSError:
            pass

        with open(fallback, "w", encoding="utf-16le", newline="") as f:
            if experts_on:
                f.write("[Experts]\r\nEnabled=1\r\nAllowLiveTrading=1\r\nExpertsEnable=1\r\nAllowDllImport=1\r\n")
            else:
                f.write("[Experts]\r\nEnabled=0\r\nAllowLiveTrading=0\r\nExpertsEnable=0\r\nAllowDllImport=0\r\n")

        try:
            os.chmod(fallback, stat.S_IREAD)
        except OSError:
            pass


def set_experts_disabled_for_detach(terminal_path: str, runtime_log: logging.Logger | None = None) -> None:
    """Legacy hook name; runner policy keeps MT5 Algo/AutoTrading ON."""
    slot_dir = _slot_dir(terminal_path)
    for name in ("config", "Config"):
        ini_path = slot_dir / name / "terminal.ini"
        if not ini_path.exists():
            continue
        try:
            os.chmod(ini_path, stat.S_IREAD | stat.S_IWRITE)
        except OSError:
            pass
        try:
            raw = ini_path.read_bytes()
            text = raw.decode("utf-16le", errors="ignore")
        except Exception:
            try:
                text = ini_path.read_text(encoding="utf-8", errors="ignore")
            except Exception:
                continue
        text = (text or "").rstrip() + "\r\n"
        if "[Experts]" not in text:
            text += "\r\n[Experts]\r\nEnabled=1\r\nAllowLiveTrading=1\r\nExpertsEnable=1\r\nAllowDllImport=1\r\n"
        else:
            text = re.sub(r"(?im)^Enabled\s*=\s*\d+\s*$", "Enabled=1", text)
            text = re.sub(r"(?im)^AllowLiveTrading\s*=\s*\d+\s*$", "AllowLiveTrading=1", text)
            text = re.sub(r"(?im)^AllowDllImport\s*=\s*\d+\s*$", "AllowDllImport=1", text)
            text = re.sub(r"(?im)^ExpertsEnable\s*=\s*\d+\s*$", "ExpertsEnable=1", text)
            if not re.search(r"(?im)^Enabled\s*=", text):
                text += "Enabled=1\r\n"
            if not re.search(r"(?im)^ExpertsEnable\s*=", text):
                text += "ExpertsEnable=1\r\n"
            if not re.search(r"(?im)^AllowLiveTrading\s*=", text):
                text += "AllowLiveTrading=1\r\n"
            if not re.search(r"(?im)^AllowDllImport\s*=", text):
                text += "AllowDllImport=1\r\n"
        with open(ini_path, "w", encoding="utf-16le", newline="") as f:
            f.write(text)
        try:
            os.chmod(ini_path, stat.S_IREAD)
        except OSError:
            pass
        _prepare_files_runtime_log(runtime_log, "experts_enabled", "", "", step="terminal.ini")
        break
    cfg_path = _config_dir(terminal_path) / "config.ini"
    if cfg_path.exists():
        try:
            os.chmod(cfg_path, stat.S_IREAD | stat.S_IWRITE)
        except OSError:
            pass
        try:
            raw = cfg_path.read_bytes()
            t2 = raw.decode("utf-16le", errors="ignore")
        except Exception:
            try:
                t2 = cfg_path.read_text(encoding="utf-8", errors="ignore")
            except Exception:
                t2 = ""
        t2 = (t2 or "").rstrip() + "\r\n"
        if "[Experts]" not in t2:
            t2 += "\r\n[Experts]\r\nExpertsEnable=1\r\nEnabled=1\r\nAllowLiveTrading=1\r\nAllowDllImport=1\r\n"
        else:
            t2 = re.sub(r"(?im)^ExpertsEnable\s*=\s*\d+\s*$", "ExpertsEnable=1", t2)
            t2 = re.sub(r"(?im)^Enabled\s*=\s*\d+\s*$", "Enabled=1", t2)
            t2 = re.sub(r"(?im)^AllowLiveTrading\s*=\s*\d+\s*$", "AllowLiveTrading=1", t2)
            t2 = re.sub(r"(?im)^AllowDllImport\s*=\s*\d+\s*$", "AllowDllImport=1", t2)
            if not re.search(r"(?im)^ExpertsEnable\s*=", t2):
                t2 += "ExpertsEnable=1\r\n"
            if not re.search(r"(?im)^AllowLiveTrading\s*=", t2):
                t2 += "AllowLiveTrading=1\r\n"
            if not re.search(r"(?im)^AllowDllImport\s*=", t2):
                t2 += "AllowDllImport=1\r\n"
        tmp = cfg_path.with_suffix(".ini.tmp")
        with open(tmp, "w", encoding="utf-16le", newline="") as f:
            f.write(t2)
        os.replace(tmp, cfg_path)
        _prepare_files_runtime_log(runtime_log, "experts_enabled", "", "", step="config.ini")


def set_experts_enabled_for_runtime(terminal_path: str, runtime_log: logging.Logger | None = None) -> None:
    """Algo Trading ON: enable Experts/EAs in terminal.ini and config.ini (UTF-16LE)."""
    slot_dir = _slot_dir(terminal_path)
    for name in ("config", "Config"):
        ini_path = slot_dir / name / "terminal.ini"
        if not ini_path.exists():
            continue
        try:
            os.chmod(ini_path, stat.S_IREAD | stat.S_IWRITE)
        except OSError:
            pass
        try:
            raw = ini_path.read_bytes()
            text = raw.decode("utf-16le", errors="ignore")
        except Exception:
            try:
                text = ini_path.read_text(encoding="utf-8", errors="ignore")
            except Exception:
                continue
        text = (text or "").rstrip() + "\r\n"
        if "[Experts]" not in text:
            text += "\r\n[Experts]\r\nEnabled=1\r\nAllowLiveTrading=1\r\nExpertsEnable=1\r\nAllowDllImport=1\r\n"
        else:
            text = re.sub(r"(?im)^Enabled\s*=\s*\d+\s*$", "Enabled=1", text)
            text = re.sub(r"(?im)^AllowLiveTrading\s*=\s*\d+\s*$", "AllowLiveTrading=1", text)
            text = re.sub(r"(?im)^AllowDllImport\s*=\s*\d+\s*$", "AllowDllImport=1", text)
            text = re.sub(r"(?im)^ExpertsEnable\s*=\s*\d+\s*$", "ExpertsEnable=1", text)
            if not re.search(r"(?im)^Enabled\s*=", text):
                text += "Enabled=1\r\n"
            if not re.search(r"(?im)^AllowLiveTrading\s*=", text):
                text += "AllowLiveTrading=1\r\n"
            if not re.search(r"(?im)^ExpertsEnable\s*=", text):
                text += "ExpertsEnable=1\r\n"
            if not re.search(r"(?im)^AllowDllImport\s*=", text):
                text += "AllowDllImport=1\r\n"
        with open(ini_path, "w", encoding="utf-16le", newline="") as f:
            f.write(text)
        try:
            os.chmod(ini_path, stat.S_IREAD)
        except OSError:
            pass
        _prepare_files_runtime_log(runtime_log, "experts_enabled", "", "", step="terminal.ini")
        break

    cfg_path = _config_dir(terminal_path) / "config.ini"
    if cfg_path.exists():
        try:
            os.chmod(cfg_path, stat.S_IREAD | stat.S_IWRITE)
        except OSError:
            pass
        try:
            raw = cfg_path.read_bytes()
            t2 = raw.decode("utf-16le", errors="ignore")
        except Exception:
            try:
                t2 = cfg_path.read_text(encoding="utf-8", errors="ignore")
            except Exception:
                t2 = ""
        t2 = (t2 or "").rstrip() + "\r\n"
        if "[Experts]" not in t2:
            t2 += "\r\n[Experts]\r\nExpertsEnable=1\r\nEnabled=1\r\nAllowLiveTrading=1\r\nAllowDllImport=1\r\n"
        else:
            t2 = re.sub(r"(?im)^ExpertsEnable\s*=\s*\d+\s*$", "ExpertsEnable=1", t2)
            t2 = re.sub(r"(?im)^Enabled\s*=\s*\d+\s*$", "Enabled=1", t2)
            t2 = re.sub(r"(?im)^AllowLiveTrading\s*=\s*\d+\s*$", "AllowLiveTrading=1", t2)
            t2 = re.sub(r"(?im)^AllowDllImport\s*=\s*\d+\s*$", "AllowDllImport=1", t2)
            if not re.search(r"(?im)^ExpertsEnable\s*=", t2):
                t2 += "ExpertsEnable=1\r\n"
            if not re.search(r"(?im)^Enabled\s*=", t2):
                t2 += "Enabled=1\r\n"
            if not re.search(r"(?im)^AllowLiveTrading\s*=", t2):
                t2 += "AllowLiveTrading=1\r\n"
            if not re.search(r"(?im)^AllowDllImport\s*=", t2):
                t2 += "AllowDllImport=1\r\n"
        tmp = cfg_path.with_suffix(".ini.tmp")
        with open(tmp, "w", encoding="utf-16le", newline="") as f:
            f.write(t2)
        os.replace(tmp, cfg_path)
        _prepare_files_runtime_log(runtime_log, "experts_enabled", "", "", step="config.ini")


def prepare_files(
    slot_dir: str | Path,
    login: int | None = None,
    password: str | None = None,
    server: str | None = None,
    templates_root: str | Path | None = None,
    traded_symbols: list[str] | None = None,
    kill_first: bool = False,
    warm_mode: bool = False,
    runtime_log: logging.Logger | None = None,
    profile_id: str = "",
    slot_id: str = "",
    skip_bases_cleanup: bool = False,
    hot_swap_skip_terminal_patch: bool = False,
    hot_swap_skip_config_write: bool = False,
    hot_swap_diskless: bool = False,
    hard_reset_template: bool = False,
    warm_idle_template_mode: bool | None = None,
) -> None:
    step_to = float(os.getenv("PREPARE_FILES_STEP_TIMEOUT_SEC", "0") or 0)
    t_all = time.monotonic()
    _outer_exc: BaseException | None = None
    sp = Path(slot_dir).resolve() if slot_dir else Path()
    terminal_path = str(sp / "terminal64.exe")
    preserve_golden_profile = hard_reset_template and _env_flag(
        "MT5_RECOVERY_PRESERVE_GOLDEN_PROFILE",
        True,
    )

    try:
        _prepare_files_runtime_log(runtime_log, "prepare_files_enter", profile_id, slot_id)
        te0 = (sp / "terminal64.exe").is_file()
        _prepare_files_runtime_log(
            runtime_log,
            "check_terminal_path",
            profile_id,
            slot_id,
            step="slot=%s terminal64_exists=%s" % (sp.name, te0),
        )

        if kill_first:

            def _kill_and_wait() -> None:
                kill_existing_terminal(sp)
                wait_timeout = max(
                    1.0,
                    float(os.getenv("MT5_SLOT_PROCESS_STOP_TIMEOUT_SEC", "8") or 8.0),
                )
                stopped = wait_for_slot_processes_stopped(sp, timeout_sec=wait_timeout)
                if not stopped:
                    raise RuntimeError("slot_processes_still_running_before_clone: %s" % sp)

            _prepare_files_timed_block(
                runtime_log,
                profile_id,
                slot_id,
                "cleanup_begin",
                "cleanup_end",
                step_to,
                _kill_and_wait,
                step="kill_terminal",
            )

        if templates_root:
            tr = Path(templates_root).resolve()
            if not (tr / "terminal64.exe").exists():
                raise FileNotFoundError("TEMPLATES_ROOT thieu terminal64.exe: %s" % tr)
            if not (tr / "config" / "servers.dat").exists():
                raise RuntimeError("Missing servers.dat → MT5 wizard will break automation")

            def _copy_and_trim() -> None:
                if hard_reset_template:
                    purged_before = purge_appdata_hashes_for_slot(sp)
                    _prepare_files_runtime_log(
                        runtime_log,
                        "appdata_hash_purge_before_clone",
                        profile_id,
                        slot_id,
                        step="removed=%d" % len(purged_before),
                    )
                _sync_templates(sp, tr, hard_reset=hard_reset_template)
                if hard_reset_template:
                    cleanup_mt5_runtime_state(sp)
                    cleanup_stale_mt5_ipc_artifacts(sp)
                    purged = purge_appdata_hashes_for_slot(sp)
                    _prepare_files_runtime_log(
                        runtime_log,
                        "appdata_hash_purge_after_clone",
                        profile_id,
                        slot_id,
                        step="removed=%d" % len(purged),
                    )
                _clear_slot_mql5_defaults(sp)

            _prepare_files_timed_block(
                runtime_log,
                profile_id,
                slot_id,
                "copy_template_begin",
                "copy_template_end",
                step_to,
                _copy_and_trim,
            )
        elif not (sp / "terminal64.exe").exists():
            raise FileNotFoundError(
                "Slot thieu terminal64.exe (TEMPLATES_ROOT chua set hoac slot chua duoc prepare): %s" % sp
            )
        else:
            _clear_slot_mql5_defaults(sp)

        def _write_cfg_and_creds() -> None:
            _prepare_files_runtime_log(runtime_log, "write_credentials_begin", profile_id, slot_id)
            write_config_ini(
                terminal_path=terminal_path,
                login=login,
                password=password,
                server=server,
                traded_symbols=traded_symbols,
                warm_mode=warm_mode,
                warm_server=os.getenv("MT5_WARM_SERVER"),
                warm_idle_template_mode=warm_idle_template_mode,
            )
            _prepare_files_runtime_log(runtime_log, "write_credentials_end", profile_id, slot_id)

        if hot_swap_diskless:
            _prepare_files_runtime_log(
                runtime_log,
                "hot_swap_diskless_skipped",
                profile_id,
                slot_id,
                step="no_config_ini_no_terminal_ini",
            )
        elif hot_swap_skip_config_write:
            _prepare_files_runtime_log(
                runtime_log,
                "write_config_skipped",
                profile_id,
                slot_id,
                step="hot_swap_deferred_post_login",
            )
        else:
            _prepare_files_timed_block(
                runtime_log,
                profile_id,
                slot_id,
                "write_config_begin",
                "write_config_end",
                step_to,
                _write_cfg_and_creds,
            )

        if warm_mode and not hot_swap_diskless:

            def _reset_warm_profile() -> None:
                reset_warm_startup_profile(
                    terminal_path,
                    server=str(os.getenv("MT5_WARM_SERVER") or server or "").strip(),
                    templates_root=templates_root,
                )
                _trim_chart_profile_tree(sp / "Profiles" / "Charts")
                _trim_chart_profile_tree(sp / "MQL5" / "Profiles" / "Charts")

            _prepare_files_timed_block(
                runtime_log,
                profile_id,
                slot_id,
                "warm_profile_begin",
                "warm_profile_end",
                step_to,
                _reset_warm_profile,
                step="reset_warm_startup_profile",
            )
        elif (
            not warm_mode
            and not hot_swap_diskless
            and not hot_swap_skip_terminal_patch
            and not preserve_golden_profile
        ):

            def _reset_active_profile() -> None:
                reset_active_startup_profile(
                    terminal_path,
                    server=str(server or "").strip(),
                    templates_root=templates_root,
                )
                write_common_login_ini(
                    terminal_path,
                    login=login,
                    password=password,
                    server=server,
                    autoconnect=True,
                    experts_enabled=True,
                )
                _trim_chart_profile_tree(sp / "Profiles" / "Charts")
                _trim_chart_profile_tree(sp / "MQL5" / "Profiles" / "Charts")

            _prepare_files_timed_block(
                runtime_log,
                profile_id,
                slot_id,
                "active_profile_begin",
                "active_profile_end",
                step_to,
                _reset_active_profile,
                step="reset_active_startup_profile",
            )

        if (
            not warm_mode
            and not hot_swap_diskless
            and not hot_swap_skip_config_write
            and _env_flag("MT5_ACTIVE_COMMON_LOGIN_PROFILE", True)
        ):

            def _seed_active_common_login() -> None:
                touched = _write_active_login_common_profile(
                    terminal_path,
                    login=login,
                    password=password,
                    server=server,
                )
                _prepare_files_runtime_log(
                    runtime_log,
                    "active_common_login_profile",
                    profile_id,
                    slot_id,
                    step="files=%d" % len(touched),
                )

            _prepare_files_timed_block(
                runtime_log,
                profile_id,
                slot_id,
                "active_common_login_begin",
                "active_common_login_end",
                step_to,
                _seed_active_common_login,
                step="common.ini",
            )

        def _bases_and_patch() -> None:
            _cleanup_bases_dat(sp)
            patch_terminal_ini(terminal_path, warm_mode=warm_mode)

        def _patch_only() -> None:
            patch_terminal_ini(terminal_path, warm_mode=warm_mode)

        if not hot_swap_diskless:
            # Hot swap: avoid touching terminal.ini while MT5 holds it (UI wait cursor / hang).
            if preserve_golden_profile:
                _prepare_files_runtime_log(
                    runtime_log,
                    "cleanup_skipped",
                    profile_id,
                    slot_id,
                    step="recovery_preserve_golden_profile",
                )
            elif skip_bases_cleanup and hot_swap_skip_terminal_patch:
                _prepare_files_runtime_log(
                    runtime_log,
                    "cleanup_skipped",
                    profile_id,
                    slot_id,
                    step="hot_swap_config_only",
                )
            else:
                _cleanup_step = (
                    "patch_terminal_ini_only" if skip_bases_cleanup else "bases_patch_terminal_ini"
                )
                _cleanup_fn = _patch_only if skip_bases_cleanup else _bases_and_patch

                _prepare_files_timed_block(
                    runtime_log,
                    profile_id,
                    slot_id,
                    "cleanup_begin",
                    "cleanup_end",
                    step_to,
                    _cleanup_fn,
                    step=_cleanup_step,
                )
    except BaseException as e:
        _outer_exc = e
        raise
    finally:
        _reason = ""
        if _outer_exc is not None:
            _reason = "%s:%s" % (type(_outer_exc).__name__, _outer_exc)
        _prepare_files_runtime_log(
            runtime_log,
            "prepare_files_exit",
            profile_id,
            slot_id,
            result="fail" if _outer_exc else "ok",
            elapsed_ms=int((time.monotonic() - t_all) * 1000),
            reason=_reason,
        )
