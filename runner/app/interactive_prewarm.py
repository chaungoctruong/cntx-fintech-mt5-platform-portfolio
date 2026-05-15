from __future__ import annotations

import argparse
import ctypes
import hashlib
import json
import os
import re
import subprocess
import sys
import time
from dataclasses import asdict, dataclass
from pathlib import Path

try:
    import psutil
except ImportError:
    psutil = None

APP = Path(__file__).resolve().parent
if str(APP) not in sys.path:
    sys.path.insert(0, str(APP))

try:
    from shared.config import RunnerEnv, ensure_required_env, load_env
    from runner_live_status import _current_process_session_id, _pid_session_id, _policy_target_session_id, _session_is_allowed
    from session_shards import current_report_suffix, current_shard_name, suffixed_path
    from worker.mt5_surgeon import kill_existing_terminal, prepare_files, sanitize_slot_for_warm_prewarm
except Exception:
    from runner.app.shared.config import RunnerEnv, ensure_required_env, load_env
    from runner.app.shared.mt5_credential_state import detect_dirty_mt5_credential_state
    from runner.app.runner_live_status import (
        _current_process_session_id,
        _pid_session_id,
        _policy_target_session_id,
        _session_is_allowed,
    )
    from runner.app.session_shards import current_report_suffix, current_shard_name, suffixed_path
    from runner.app.worker.mt5_surgeon import kill_existing_terminal, prepare_files, sanitize_slot_for_warm_prewarm


@dataclass
class SlotLaunchResult:
    slot_id: str
    terminal_path: str
    attempt_count: int = 0
    launched: bool = False
    initial_running: bool = False
    stable_running: bool = False
    running: bool = False
    launch_started_at: float = 0.0
    last_checked_at: float = 0.0
    initial_pid: int | None = None
    stable_pid: int | None = None
    pid: int | None = None
    error: str = ""
    closed_blocking_ui_count: int = 0
    blocking_ui_title: str = ""


_BLOCKING_UI_TITLE_MARKERS = (
    "open an account",
    "find your company",
    "list of companies",
    "login to trade account",
    "authorization",
)

_NETTING_ACCOUNT_TITLE_MARKERS = (
    " - netting -",
    " - netting",
    "netting -",
    " - nesting -",
    " - nesting",
    "nesting -",
)


@dataclass(frozen=True)
class WarmSlotCredentials:
    login: int
    password: str
    server: str
    source_path: str


def _default_slots_root(env: RunnerEnv) -> Path:
    base = str(getattr(env, "mt5_instances_dir", "") or "").strip()
    if base:
        return Path(base).resolve()
    return (APP.parents[1] / "engineer" / "slots").resolve()


def _slot_names(max_slots: int) -> list[str]:
    return [f"slot_{i:02d}" for i in range(1, max_slots + 1)]


def _normalize_slot_name(raw: str) -> str:
    text = str(raw or "").strip().lower()
    if not text:
        return ""
    digits = ""
    if text.startswith(("slot_", "slot-")):
        digits = text[5:]
    elif text.startswith("slot"):
        digits = text[4:]
    else:
        digits = text
    digits = "".join(ch for ch in digits if ch.isdigit())
    if not digits:
        return ""
    try:
        return f"slot_{int(digits):02d}"
    except Exception:
        return ""


def _selected_slot_names(max_slots: int, slots: int, slot_ids: str = "") -> list[str]:
    if str(slot_ids or "").strip():
        selected: list[str] = []
        seen: set[str] = set()
        for raw in str(slot_ids).replace(";", ",").split(","):
            slot_name = _normalize_slot_name(raw)
            if not slot_name:
                continue
            try:
                slot_no = int(slot_name.rsplit("_", 1)[-1])
            except Exception:
                continue
            if slot_no < 1 or slot_no > int(max_slots):
                continue
            if slot_name in seen:
                continue
            seen.add(slot_name)
            selected.append(slot_name)
        return selected
    return _slot_names(int(slots))


def _read_ini_text(path: Path) -> str:
    if not path.is_file():
        return ""
    for encoding in ("utf-16le", "utf-8"):
        try:
            return path.read_text(encoding=encoding, errors="ignore")
        except Exception:
            continue
    return ""


def _ini_value(text: str, section: str, key: str) -> str:
    current = ""
    wanted_section = section.strip().lower()
    wanted_key = key.strip().lower()
    for raw in str(text or "").splitlines():
        line = raw.strip().lstrip("\ufeff")
        if not line or line.startswith((";", "#")):
            continue
        if line.startswith("[") and line.endswith("]"):
            current = line[1:-1].strip().lower()
            continue
        if current != wanted_section or "=" not in line:
            continue
        k, value = line.split("=", 1)
        if k.strip().lower() == wanted_key:
            return value.strip()
    return ""


def _env_flag(name: str, default: bool = False) -> bool:
    raw = os.getenv(name)
    if raw is None or not str(raw).strip():
        return default
    return str(raw).strip().lower() in ("1", "true", "yes", "on")


def _template_server_hint(templates_root: Path | None) -> str:
    if not templates_root or not templates_root.is_dir():
        return ""
    for cfg_dir_name in ("config", "Config"):
        cfg_dir = templates_root / cfg_dir_name
        for filename in ("config.ini", "common.ini"):
            value = _ini_value(_read_ini_text(cfg_dir / filename), "Common", "Server")
            if value:
                return value
    return ""


# LOGIN OWNERSHIP NOTE:
# Duplicate MT5 account blocking belongs to the Linux control-plane account registry.
# Do not add or change that product login policy in this prewarm helper unless explicitly approved.
# This function only resolves warm seed/demo credentials so idle MT5 slots do not open broker onboarding dialogs.
def _template_demo_login_profile(templates_root: Path | None) -> dict[str, str]:
    if not _env_flag("MT5_WARM_SEED_ACCOUNT_ENABLED", True):
        return {}
    if not _env_flag("MT5_DEMO_TEMPLATE_LOGIN_MODE", True):
        return {}
    env_login = str(os.getenv("MT5_WARM_SEED_LOGIN") or "").strip()
    env_password = str(os.getenv("MT5_WARM_SEED_PASSWORD") or "").strip()
    env_server = str(os.getenv("MT5_WARM_SEED_SERVER") or os.getenv("MT5_WARM_SERVER") or "").strip()
    if env_login and env_password and env_server:
        return {"login": env_login, "password": env_password, "server": env_server}
    if not templates_root or not templates_root.is_dir():
        return {}
    for cfg_dir_name in ("config", "Config"):
        text = _read_ini_text(templates_root / cfg_dir_name / "config.ini")
        login = _ini_value(text, "Common", "Login")
        password = _ini_value(text, "Common", "Password")
        server = _ini_value(text, "Common", "Server")
        if login and password and server:
            return {"login": login, "password": password, "server": server}
    return {}


def _find_running_pid(terminal_path: Path) -> int | None:
    if psutil is None:
        return None
    target = str(terminal_path.resolve()).lower()
    target_session_id = _policy_target_session_id([terminal_path.parent.parent])
    for proc in psutil.process_iter(attrs=["pid", "exe"]):
        try:
            exe = str(proc.info.get("exe") or "").lower()
            pid = int(proc.info.get("pid") or 0)
            if exe == target and _session_is_allowed(_pid_session_id(pid), target_session_id):
                return pid
        except (psutil.NoSuchProcess, psutil.AccessDenied, KeyError, TypeError, ValueError):
            continue
    return None


def _slot_skipupdate_token(slot_dir: Path) -> str:
    normalized = str(slot_dir.resolve()).lower().replace("\\", "/")
    return hashlib.sha256(f"spider-windows-mt5-skipupdate:{normalized}".encode("utf-8")).hexdigest().upper()


def _blocking_window_handles_for_pid(pid: int) -> list[tuple[int, str]]:
    if os.name != "nt" or int(pid or 0) <= 0:
        return []
    try:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        EnumWindows = user32.EnumWindows
        EnumWindowsProc = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
        GetWindowTextLengthW = user32.GetWindowTextLengthW
        GetWindowTextW = user32.GetWindowTextW
        GetWindowThreadProcessId = user32.GetWindowThreadProcessId
        handles: list[tuple[int, str]] = []

        @EnumWindowsProc
        def _callback(hwnd, _lparam):
            target_pid = ctypes.c_ulong()
            GetWindowThreadProcessId(hwnd, ctypes.byref(target_pid))
            if int(target_pid.value or 0) != int(pid):
                return True
            length = int(GetWindowTextLengthW(hwnd) or 0)
            if length <= 0:
                return True
            buffer = ctypes.create_unicode_buffer(length + 1)
            GetWindowTextW(hwnd, buffer, length + 1)
            title = str(buffer.value or "").strip()
            lowered = title.lower()
            if title and any(marker in lowered for marker in _BLOCKING_UI_TITLE_MARKERS):
                handles.append((int(hwnd), title))
            return True

        EnumWindows(_callback, None)
        return handles
    except Exception:
        return []


def _window_titles_for_pid(pid: int) -> list[str]:
    if os.name != "nt" or int(pid or 0) <= 0:
        return []
    try:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        EnumWindows = user32.EnumWindows
        EnumWindowsProc = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
        GetWindowTextLengthW = user32.GetWindowTextLengthW
        GetWindowTextW = user32.GetWindowTextW
        GetWindowThreadProcessId = user32.GetWindowThreadProcessId
        titles: list[str] = []

        @EnumWindowsProc
        def _callback(hwnd, _lparam):
            target_pid = ctypes.c_ulong()
            GetWindowThreadProcessId(hwnd, ctypes.byref(target_pid))
            if int(target_pid.value or 0) != int(pid):
                return True
            length = int(GetWindowTextLengthW(hwnd) or 0)
            if length <= 0:
                return True
            buffer = ctypes.create_unicode_buffer(length + 1)
            GetWindowTextW(hwnd, buffer, length + 1)
            title = str(buffer.value or "").strip()
            if title and title not in titles:
                titles.append(title)
            return True

        EnumWindows(_callback, None)
        return titles
    except Exception:
        return []


def _netting_account_title_for_pid(pid: int) -> str:
    if not _env_flag("MT5_WARM_REJECT_NETTING_ACCOUNT", True):
        return ""
    for title in _window_titles_for_pid(pid):
        lowered = title.strip().lower()
        if any(marker in lowered for marker in _NETTING_ACCOUNT_TITLE_MARKERS):
            return title
    return ""


def _close_blocking_ui_for_pid(pid: int) -> tuple[int, str]:
    handles = _blocking_window_handles_for_pid(pid)
    if not handles:
        return 0, ""
    try:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        post_message = user32.PostMessageW
        wm_close = 0x0010
        first_title = handles[0][1]
        closed = 0
        for hwnd, _title in handles:
            if post_message(ctypes.c_void_p(hwnd), wm_close, 0, 0):
                closed += 1
        return closed, first_title
    except Exception:
        return 0, handles[0][1]


def _close_blocking_ui_for_pid_until_clear(
    pid: int,
    *,
    attempts: int = 5,
    wait_sec: float = 0.4,
) -> tuple[int, str, bool]:
    if int(pid or 0) <= 0:
        return 0, "", False

    total_closed = 0
    first_title = ""
    max_attempts = max(1, int(attempts or 1))
    pause = max(0.0, float(wait_sec or 0.0))
    for attempt in range(max_attempts):
        handles = _blocking_window_handles_for_pid(pid)
        if not handles:
            return total_closed, first_title, False
        if not first_title:
            first_title = str(handles[0][1] or "")

        closed_count, blocking_title = _close_blocking_ui_for_pid(pid)
        total_closed += max(0, int(closed_count or 0))
        if blocking_title and not first_title:
            first_title = blocking_title

        if pause and attempt < max_attempts - 1:
            time.sleep(pause)

    return total_closed, first_title, bool(_blocking_window_handles_for_pid(pid))


def _launch_terminal(slot_dir: Path) -> None:
    terminal = slot_dir / "terminal64.exe"
    credential_state = detect_dirty_mt5_credential_state(slot_dir / "config" / "config.ini")
    if credential_state.is_dirty:
        raise RuntimeError(f"mt5_dirty_credential_state:{credential_state.status}:{credential_state.reason}")
    cmd = [
        str(terminal),
        f"/skipupdate:{_slot_skipupdate_token(slot_dir)}",
        "/portable",
        "/nobanner",
    ]
    if use_start_config:
        cmd.insert(2, r"/config:config\config.ini")
    subprocess.Popen(
        cmd,
        cwd=str(slot_dir),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        startupinfo=_minimized_startupinfo(),
    )


def _read_ini_text(path: Path) -> str:
    try:
        raw = path.read_bytes()
    except OSError:
        return ""
    for encoding in ("utf-16le", "utf-8-sig", "utf-8"):
        try:
            text = raw.decode(encoding)
        except UnicodeDecodeError:
            continue
        if "[Common]" in text or re.search(r"(?im)^\s*(Login|Password|Server)\s*=", text):
            return text
    return ""


def _ini_value(text: str, key: str) -> str:
    match = re.search(rf"(?im)^\s*{re.escape(key)}\s*=\s*(.*?)\s*$", text)
    return str(match.group(1)).strip() if match else ""


def _existing_warm_credentials(slot_dir: Path) -> WarmSlotCredentials | None:
    for config_dir_name in ("config", "Config"):
        config_path = slot_dir / config_dir_name / "config.ini"
        text = _read_ini_text(config_path)
        if not text:
            continue
        try:
            login = int(_ini_value(text, "Login") or 0)
        except ValueError:
            login = 0
        password = _ini_value(text, "Password")
        server = _ini_value(text, "Server")
        if login > 0 and password and server:
            return WarmSlotCredentials(
                login=login,
                password=password,
                server=server,
                source_path=str(config_path),
            )
    return None


def _allow_legacy_slot_warm_credentials(env: RunnerEnv | None) -> bool:
    raw = str(
        getattr(env, "allow_preserve_slot_warm_credentials", "")
        or os.getenv("RUNNER_ALLOW_PRESERVE_SLOT_WARM_CREDENTIALS", "")
        or ""
    ).strip().lower()
    return raw in {"1", "true", "yes", "on"}


_TEMPLATE_RUNTIME_SENTINELS = (
    Path("MQL5") / "Experts" / "Examples" / "Moving Average.ex5",
    Path("MQL5") / "Indicators" / "Examples" / "MACD.ex5",
)


def _slot_has_core_runtime(slot_dir: Path, templates_root: Path | None = None) -> bool:
    terminal = slot_dir / "terminal64.exe"
    if not terminal.is_file():
        return False
    has_config = False
    for name in ("config", "Config"):
        cfg_dir = slot_dir / name
        if not cfg_dir.is_dir():
            continue
        if (cfg_dir / "servers.dat").is_file():
            has_config = True
            break
        if (cfg_dir / "common.ini").is_file() and (cfg_dir / "terminal.ini").is_file():
            has_config = True
            break
    if not has_config:
        return False
    if not templates_root or not templates_root.is_dir():
        return True
    for relative in _TEMPLATE_RUNTIME_SENTINELS:
        template_path = templates_root / relative
        if template_path.exists() and not (slot_dir / relative).exists():
            return False
    return True


def _prepare_and_launch_slot(
    slot_dir: Path,
    templates_root: Path | None,
    env: RunnerEnv | None = None,
    *,
    stagger_sec: float,
    settle_sec: float,
    stable_sec: float,
    max_attempts: int,
) -> SlotLaunchResult:
    slot_id = slot_dir.name
    terminal = slot_dir / "terminal64.exe"
    result = SlotLaunchResult(slot_id=slot_id, terminal_path=str(terminal))
    force_template_sync = False

    if not terminal.is_file() and not templates_root:
        result.error = "missing_terminal"
        return result

    allow_preserved_credentials = _allow_legacy_slot_warm_credentials(env)
    preserved_credentials = _existing_warm_credentials(slot_dir) if not parking_allowed else None
    if preserved_credentials is not None and not allow_preserved_credentials:
        result.error = "preserved_slot_credentials_disabled"
        result.parking_state = "blocked_preserved_slot_credentials"
        return result
    if preserved_credentials is not None:
        result.parking_state = "preserved_slot_login"
        result.parking_login = str(preserved_credentials.login)
        result.parking_server = preserved_credentials.server
    path_only_idle_warm = env is not None and not parking_allowed and preserved_credentials is None
    if path_only_idle_warm:
        # Product warm slots are manually bootstrapped idle terminals. Recovery
        # must not inject parking credentials or rewrite account state; START_BOT
        # will later log in with backend-hydrated runtime credentials.
        if not templates_root and not _slot_has_core_runtime(slot_dir, None):
            result.error = "idle_warm_core_runtime_missing"
            result.parking_state = "blocked_missing_core_runtime"
            return result
        result.parking_state = "path_only_idle_warm"

    for attempt in range(1, max_attempts + 1):
        result.attempt_count = attempt
        try:
            result.launch_started_at = time.time()
            kill_existing_terminal(slot_dir)
            full_template_sync = force_template_sync or not _slot_has_core_runtime(slot_dir, templates_root)
            demo_profile = _template_demo_login_profile(templates_root)
            server_hint = str(
                os.getenv("MT5_WARM_SERVER")
                or (getattr(env, "mt5_warm_server", "") if env is not None else "")
                or demo_profile.get("server")
                or _template_server_hint(templates_root)
                or ""
            ).strip()
            sanitize_slot_for_warm_prewarm(
                str(terminal.resolve()),
                server=server_hint,
                templates_root=str(templates_root) if full_template_sync and templates_root else None,
            )
            if demo_profile:
                # Warm seed login only. This is not the user-account duplicate check; Linux owns that decision.
                old_experts = os.environ.get("CONFIG_INI_EXPERTS_ENABLE")
                os.environ["CONFIG_INI_EXPERTS_ENABLE"] = "1"
                try:
                    prepare_files(
                        slot_dir=str(slot_dir),
                        login=int(demo_profile["login"]),
                        password=demo_profile["password"],
                        server=server_hint,
                        templates_root=None,
                        warm_mode=False,
                        kill_first=False,
                        warm_idle_template_mode=False,
                    )
                finally:
                    if old_experts is None:
                        os.environ.pop("CONFIG_INI_EXPERTS_ENABLE", None)
                    else:
                        os.environ["CONFIG_INI_EXPERTS_ENABLE"] = old_experts
            else:
                prepare_files(
                    slot_dir=str(slot_dir),
                    login=None,
                    password=None,
                    server=server_hint,
                    templates_root=None,
                    warm_mode=True,
                    kill_first=False,
                    warm_idle_template_mode=False,
                )
            _launch_terminal(slot_dir)
            result.launched = True
        except Exception as exc:
            result.error = f"{type(exc).__name__}:{exc}"
            time.sleep(stagger_sec)
            continue

        time.sleep(settle_sec)
        result.last_checked_at = time.time()
        pid = _find_running_pid(terminal)
        if pid:
            result.initial_running = True
            result.initial_pid = pid
            closed_count, blocking_title, still_blocked = _close_blocking_ui_for_pid_until_clear(pid)
            if closed_count:
                result.closed_blocking_ui_count += closed_count
                result.blocking_ui_title = blocking_title
            if still_blocked:
                result.error = "blocking_ui_still_open"
                force_template_sync = True
                kill_existing_terminal(slot_dir)
                time.sleep(stagger_sec)
                continue
            netting_title = _netting_account_title_for_pid(pid)
            if netting_title:
                result.error = "warm_seed_account_netting"
                result.blocking_ui_title = netting_title
                kill_existing_terminal(slot_dir)
                time.sleep(stagger_sec)
                continue
            if float(stable_sec) > 0.0:
                time.sleep(float(stable_sec))
                result.last_checked_at = time.time()
                stable_pid = _find_running_pid(terminal)
                if stable_pid:
                    closed_count, blocking_title, still_blocked = _close_blocking_ui_for_pid_until_clear(stable_pid)
                    if closed_count:
                        result.closed_blocking_ui_count += closed_count
                        result.blocking_ui_title = blocking_title
                    if still_blocked:
                        result.error = "blocking_ui_still_open"
                        force_template_sync = True
                        kill_existing_terminal(slot_dir)
                        time.sleep(stagger_sec)
                        continue
                    netting_title = _netting_account_title_for_pid(stable_pid)
                    if netting_title:
                        result.error = "warm_seed_account_netting"
                        result.blocking_ui_title = netting_title
                        kill_existing_terminal(slot_dir)
                        time.sleep(stagger_sec)
                        continue
                    result.stable_running = True
                    result.running = True
                    result.stable_pid = stable_pid
                    result.pid = stable_pid
                    result.error = ""
                    break
                result.error = "terminal_exited_before_stable_window"
            else:
                clear_slot_mql5_runtime_surface(slot_dir)
                result.stable_running = True
                result.running = True
                result.stable_pid = pid
                result.pid = pid
                result.error = ""
                break

        if not result.error:
            result.error = "terminal_exited_after_launch"
        if templates_root and result.error in {"terminal_exited_after_launch", "terminal_exited_before_stable_window"}:
            force_template_sync = True
        time.sleep(stagger_sec)

    return result


def _write_report(report_path: Path, payload: dict) -> None:
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def main() -> int:
    load_env()
    ensure_required_env()
    env = RunnerEnv()
    slots_root = _default_slots_root(env)
    current_session_id = _current_process_session_id()
    target_session_id = _policy_target_session_id([slots_root])
    if current_session_id is None or int(current_session_id) <= 0:
        raise SystemExit("interactive_prewarm_requires_interactive_session")
    if target_session_id is not None and int(current_session_id) != int(target_session_id):
        raise SystemExit(
            f"interactive_prewarm_session_mismatch current={current_session_id} target={target_session_id}"
        )

    parser = argparse.ArgumentParser(description="Interactive prewarm launcher for runner MT5 slots.")
    parser.add_argument("--slots", type=int, default=int(env.max_slots), help="Number of slots to prepare and launch.")
    parser.add_argument("--slot-ids", default="", help="Comma-separated explicit slot ids, e.g. slot_01,slot_03,5")
    parser.add_argument("--shard-name", default="", help="Optional shard name for product multi-session partitioning.")
    parser.add_argument("--report-suffix", default="", help="Optional suffix for per-shard report files.")
    parser.add_argument("--stagger-sec", type=float, default=2.0, help="Pause between slot attempts.")
    parser.add_argument("--settle-sec", type=float, default=5.0, help="Wait after launch before checking liveness.")
    parser.add_argument(
        "--stable-sec",
        type=float,
        default=0.0,
        help="Extra stability window after initial liveness before a slot is considered healthy.",
    )
    parser.add_argument("--final-settle-sec", type=float, default=10.0, help="Wait after the full batch, then re-check which slots are still alive.")
    parser.add_argument("--attempts", type=int, default=2, help="Launch attempts per slot.")
    args = parser.parse_args()

    templates_root_raw = str(getattr(env, "templates_root", "") or "").strip()
    templates_root = Path(templates_root_raw).resolve() if templates_root_raw else None
    report_path = suffixed_path(
        (APP.parents[1] / "logs" / "interactive_prewarm_report.json").resolve(),
        str(args.report_suffix or ""),
    )

    effective_slot_ids = str(args.slot_ids or ",".join(list(getattr(env, "session_shard_slot_ids", []) or [])))
    selected_slots = _selected_slot_names(int(env.max_slots), int(args.slots), effective_slot_ids)
    payload: dict[str, object] = {
        "shard_name": current_shard_name(str(args.shard_name or "")),
        "report_suffix": current_report_suffix(str(args.report_suffix or "")),
        "slots_root": str(slots_root),
        "templates_root": str(templates_root) if templates_root else "",
        "requested_slots": len(selected_slots),
        "requested_slot_ids": list(selected_slots),
        "stagger_sec": float(args.stagger_sec),
        "settle_sec": float(args.settle_sec),
        "stable_sec": float(args.stable_sec),
        "final_settle_sec": float(args.final_settle_sec),
        "attempts_per_slot": int(args.attempts),
        "started_at": time.time(),
        "results": [],
    }

    print(f"Interactive prewarm start root={slots_root}")
    if templates_root:
        print(f"Templates root={templates_root}")

    results: list[SlotLaunchResult] = []
    for slot_name in selected_slots:
        slot_dir = slots_root / slot_name
        if not slot_dir.is_dir() and not templates_root:
            result = SlotLaunchResult(
                slot_id=slot_name,
                terminal_path=str(slot_dir / "terminal64.exe"),
                error="missing_slot_dir",
            )
            results.append(result)
            print(f"[skip] {slot_name} missing_slot_dir")
            continue

        result = _prepare_and_launch_slot(
            slot_dir,
            templates_root,
            env,
            stagger_sec=float(args.stagger_sec),
            settle_sec=float(args.settle_sec),
            stable_sec=max(0.0, float(args.stable_sec)),
            max_attempts=max(1, int(args.attempts)),
        )
        results.append(result)
        if result.running and result.pid:
            print(
                f"[ok] {result.slot_id} pid={result.pid} attempts={result.attempt_count} stable={result.stable_running}"
            )
        else:
            print(f"[fail] {result.slot_id} attempts={result.attempt_count} error={result.error}")
        time.sleep(float(args.stagger_sec))

    print("")
    print(f"Final settle wait={float(args.final_settle_sec)}s")
    time.sleep(float(args.final_settle_sec))
    for item in results:
        terminal_path = Path(item.terminal_path)
        pid = _find_running_pid(terminal_path)
        item.running = pid is not None
        item.pid = pid
        item.last_checked_at = time.time()
        if not item.running and not item.error:
            item.error = "terminal_exited_after_global_settle"

    payload["finished_at"] = time.time()
    payload["results"] = [asdict(item) for item in results]
    payload["running_count"] = sum(1 for item in results if item.running)
    payload["failed_count"] = sum(1 for item in results if not item.running)
    _write_report(report_path, payload)

    print("")
    print(f"Running count={payload['running_count']} failed_count={payload['failed_count']}")
    print(f"Report={report_path}")
    return 0 if int(payload["failed_count"]) == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
